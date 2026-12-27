"""
Shared CUA Kill-Switch Handlers & Lightweight Router (Parity across api.routes & hf-space).

Provides single-source global and session-scoped CUA kill-switch handlers plus a
lightweight FastAPI router so both the full Engineering Service API (``api.routes``)
and the HF Spaces entrypoint (``hf-space/app.py``) expose identical kill-switch
behavior without duplicating ownership/persistence logic.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

logger = logging.getLogger(__name__)

from api.dependencies import (
    CurrentUser,
    _validate_jwt_access_token,
    require_role,
)
from api.environment import auth_disabled_allowed
from api.kill_switch_store import persist_kill_switch_state_async
from api.session_ownership import DISALLOWED_ROLES, OwnershipDenied, verify_ownership

UTC = timezone.utc  # noqa: UP017

router = APIRouter(tags=["CUA", "Admin"])


_READ_ALLOWED_ROLES = frozenset({"admin", "operator", "safety_officer", "service_principal"})


def authorize_kill_switch_read(request: Request) -> None:
    """Enforce RBAC before reading kill-switch state (F-fb43ac921e).

    The kill-switch status routes previously authenticated any principal
    (any-role JWT or the service API key) without a role check, letting
    viewer/guest/analyst accounts read emergency-stop state, the operator's
    free-text reason, and other users' session kill states for arbitrary
    session IDs. This gate mirrors the sibling JWT status route
    (``require_role("admin", "operator")``) while still allowing the platform
    service principal (API-key callers) used by ops tooling.
    """
    user_role = str(getattr(request.state, "user_role", "") or "").strip()
    if user_role in DISALLOWED_ROLES or user_role not in _READ_ALLOWED_ROLES:
        raise HTTPException(
            status_code=403,
            detail="Insufficient role permissions to read kill-switch status",
        )


def read_kill_switch_status_payload(session_id: str | None = None) -> dict[str, Any]:
    """Read global or session-scoped CUA kill-switch state cleanly (global always overrides)."""
    import agents.life_safety as life_safety

    global_active = life_safety.is_kill_switch_active()
    activated_at = None
    reason = None
    scope = "global"
    resolved_session_id = session_id.strip() if isinstance(session_id, str) and session_id.strip() else None

    if global_active:
        try:
            data = json.loads(life_safety.KILL_SWITCH_PATH.read_text())
            activated_at = data.get("activated_at")
            reason = data.get("reason")
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(
                "Failed to read CUA global kill-switch metadata from %s: %s",
                life_safety.KILL_SWITCH_PATH,
                exc,
            )
        return {
            "active": True,
            "scope": "global",
            "session_id": resolved_session_id,
            "activated_at": activated_at,
            "reason": reason,
        }

    if resolved_session_id is not None:
        session_active = life_safety.is_session_killed(resolved_session_id)
        if session_active:
            info = life_safety.get_session_kill_switch_info(resolved_session_id) or {}
            activated_at = info.get("activated_at")
            reason = info.get("reason")
        return {
            "active": session_active,
            "scope": "session",
            "session_id": resolved_session_id,
            "activated_at": activated_at,
            "reason": reason,
        }

    return {
        "active": False,
        "scope": scope,
        "session_id": None,
        "activated_at": activated_at,
        "reason": reason,
    }


def authorize_kill_switch_mutation(
    request: Request,
    *,
    scope: str,
    session_id: str | None,
) -> tuple[str, str, str]:
    """Enforce RBAC + session ownership before mutating kill-switch state."""
    user_id = str(getattr(request.state, "user_id", "") or "").strip()
    user_role = str(getattr(request.state, "user_role", "") or "").strip()
    tenant_id = str(getattr(request.state, "tenant_id", "") or "").strip()

    if user_role in DISALLOWED_ROLES or user_role in ("analyst",):
        raise HTTPException(
            status_code=403,
            detail="Insufficient role permissions for kill-switch control",
        )

    if scope == "global":
        if user_role not in ("admin", "safety_officer", "service_principal"):
            raise HTTPException(
                status_code=403,
                detail="Global kill-switch requires admin or safety_officer role",
            )
        return user_id, user_role, tenant_id

    if scope == "session":
        if not session_id or not session_id.strip():
            raise HTTPException(
                status_code=400,
                detail="session_id is required when scope='session'",
            )
        is_admin = user_role in ("admin", "safety_officer", "service_principal")
        if user_role not in (
            "admin",
            "safety_officer",
            "operator",
            "engineer",
            "lead_engineer",
            "senior_engineer",
            "service_principal",
        ):
            raise HTTPException(
                status_code=403,
                detail="Insufficient role permissions for session kill-switch",
            )
        try:
            verify_ownership(
                session_id.strip(),
                user_id=user_id,
                is_admin=is_admin,
                tenant_id=tenant_id,
            )
        except OwnershipDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return user_id, user_role, tenant_id

    raise HTTPException(
        status_code=400,
        detail="Invalid scope: expected 'global' or 'session'",
    )


async def _parse_json_dict(request: Request) -> dict[str, Any]:
    raw_body = await request.body()
    if not raw_body or not raw_body.strip():
        return {}
    try:
        body = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        logger.warning("Malformed JSON payload for CUA kill-switch request: %s", exc)
        raise HTTPException(status_code=400, detail="Malformed JSON request body") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected JSON object payload")
    return body


async def handle_kill_switch_activate(request: Request) -> dict[str, Any]:
    """Shared handler to activate global or session-scoped CUA kill switch."""
    import agents.life_safety as life_safety

    body = await _parse_json_dict(request)
    reason = body.get("reason", "manual_from_dashboard")
    scope = str(body.get("scope") or "global").strip().lower()
    raw_sid = body.get("session_id")
    session_id = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None

    user_id, _, tenant_id = authorize_kill_switch_mutation(
        request, scope=scope, session_id=session_id
    )

    if scope == "session":
        assert session_id is not None
        payload = life_safety.activate_session_kill_switch(
            session_id=session_id,
            reason=reason,
            owner_id=user_id,
            tenant_id=tenant_id,
            persist_durable=False,
        )
        activated_at = payload.get("activated_at", datetime.now(UTC).isoformat())
        await persist_kill_switch_state_async(
            scope="session",
            active=True,
            session_id=session_id,
            reason=reason,
            owner_id=user_id,
            tenant_id=tenant_id,
            target_path=str(life_safety._session_kill_switch_path(session_id)),
            activated_at=activated_at,
        )
        return {
            "active": True,
            "scope": "session",
            "session_id": session_id,
            "reason": reason,
            "activated_at": activated_at,
        }

    activated_at = datetime.now(UTC).isoformat()
    life_safety.activate_kill_switch(reason=reason, persist_durable=False)
    await persist_kill_switch_state_async(
        scope="global",
        active=True,
        reason=reason,
        owner_id=user_id,
        tenant_id=tenant_id,
        target_path=str(life_safety.KILL_SWITCH_PATH),
        activated_at=activated_at,
    )
    return {
        "active": True,
        "scope": "global",
        "session_id": None,
        "reason": reason,
        "activated_at": activated_at,
    }


async def handle_kill_switch_deactivate(request: Request) -> dict[str, Any]:
    """Shared handler to deactivate global or session-scoped CUA kill switch."""
    import agents.life_safety as life_safety

    body = await _parse_json_dict(request)
    scope = str(body.get("scope") or "global").strip().lower()
    raw_sid = body.get("session_id")
    session_id = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None

    authorize_kill_switch_mutation(request, scope=scope, session_id=session_id)

    if scope == "session":
        assert session_id is not None
        was_active = life_safety.deactivate_session_kill_switch(session_id, persist_durable=False)
        await persist_kill_switch_state_async(
            scope="session",
            active=False,
            session_id=session_id,
            reason=None,
            target_path=str(life_safety._session_kill_switch_path(session_id)),
        )
        return {
            "active": life_safety.is_session_killed(session_id),
            "was_active": was_active,
            "scope": "session",
            "session_id": session_id,
        }

    was_active = life_safety.deactivate_kill_switch(persist_durable=False)
    await persist_kill_switch_state_async(
        scope="global",
        active=False,
        reason=None,
        target_path=str(life_safety.KILL_SWITCH_PATH),
    )
    return {
        "active": life_safety.is_kill_switch_active(),
        "was_active": was_active,
        "scope": "global",
        "session_id": None,
    }


async def _populate_caller_identity(request: Request) -> None:
    """Authenticate Bearer JWT or platform API key and populate caller identity on request.state."""
    auth_header = (
        request.headers.get("authorization", "") or request.headers.get("Authorization", "")
    ).strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        payload = await _validate_jwt_access_token(token, require_sub=False)
        request.state.user_id = payload.get("sub") or payload.get("user_id") or ""
        request.state.tenant_id = payload.get("tenant_id") or ""
        request.state.user_role = payload.get("role") or ""
        return

    expected_key = (
        os.environ.get("ENGINEERING_SERVICE_API_KEY", "")
        or os.environ.get("HF_API_KEY", "")
    )
    provided = request.headers.get("x-api-key") or ""
    if expected_key and hmac.compare_digest(provided, expected_key):
        request.state.user_id = (
            request.headers.get("x-user-id")
            or request.headers.get("x-caller-id")
            or "service_principal:api_caller"
        )
        request.state.tenant_id = request.headers.get("x-tenant-id") or "service_tenant_async"
        request.state.user_role = "service_principal"
        return

    if auth_disabled_allowed():
        request.state.user_id = request.headers.get("x-user-id") or "dev_caller"
        request.state.tenant_id = request.headers.get("x-tenant-id") or "dev_tenant"
        request.state.user_role = request.headers.get("x-user-role") or "admin"
        return

    raise HTTPException(status_code=401, detail="Authentication required for kill-switch control")


@router.get("/admin/cua/kill-switch")
@router.get("/api/v1/admin/cua/kill-switch", include_in_schema=False)
async def router_cua_kill_switch_status(
    request: Request,
    _: None = Depends(_populate_caller_identity),  # noqa: B008
) -> dict[str, Any]:
    """Return global or session-scoped CUA kill-switch status (role-gated)."""
    # F-fb43ac921e: legacy status routes must enforce the same role gate as
    # the sibling JWT status route instead of accepting any authenticated
    # principal.
    authorize_kill_switch_read(request)
    return read_kill_switch_status_payload(session_id=request.query_params.get("session_id"))


@router.get("/api/v1/admin/cua/kill-switch/status")
async def router_cua_kill_switch_jwt_status(
    session_id: str | None = None,
    user: CurrentUser = Depends(require_role("admin", "operator")),  # noqa: B008
) -> dict[str, Any]:
    """Return the current CUA kill-switch status for JWT-authenticated UI users."""
    payload = read_kill_switch_status_payload(session_id=session_id)
    payload["auth_mode"] = "jwt"
    payload["role"] = user.role
    return payload


@router.post("/admin/cua/kill-switch/activate")
@router.post("/api/v1/admin/cua/kill-switch/activate", include_in_schema=False)
async def router_cua_kill_switch_activate(
    request: Request,
    _: None = Depends(_populate_caller_identity),  # noqa: B008
) -> dict[str, Any]:
    """Activate global or session-scoped CUA kill switch."""
    return await handle_kill_switch_activate(request)


@router.post("/admin/cua/kill-switch/deactivate")
@router.post("/api/v1/admin/cua/kill-switch/deactivate", include_in_schema=False)
async def router_cua_kill_switch_deactivate(
    request: Request,
    _: None = Depends(_populate_caller_identity),  # noqa: B008
) -> dict[str, Any]:
    """Deactivate global or session-scoped CUA kill switch."""
    return await handle_kill_switch_deactivate(request)
