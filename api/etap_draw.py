"""ETAP Draw Endpoints API Router — /api/v1/etap/draw/*

Safe automatic ETAP drawing via DataHub etapAPI REST (server-side Auto-Build).
Mirrors the SCADA dual-control gateway pattern (api/scada.py @ HEAD):

- POST /api/v1/etap/draw/propose        — Propose draw (Maker / Engineer)
- GET  /api/v1/etap/draw/pending        — List pending approvals for tenant
- POST /api/v1/etap/draw/{id}/resolve   — Approve/Reject & Execute (Checker / Admin)
- GET  /api/v1/etap/draw/{id}/status    — Check status and readback verification

Security & Compliance:
- Feature-flag gate OFF by default (stored flag, NOT the dev-bypass helper)
- Dual-control Maker-Checker enforcement (HTTP 403 MAKER_CHECKER_VIOLATION)
- Multi-tenant isolation (404 unknown / 403 CROSS_TENANT_FORBIDDEN)
- Idempotency & Verify-by-Readback (delegated to etap_integration.etap_rest)
- Append-only audit logging
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

UTC = timezone.utc

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.approvals import (
    APPROVAL_TTL_SECONDS,
    CROSS_TENANT_FORBIDDEN,
    PendingAction,
    _norm_tenant,
    _replay_idempotent,
    _store_idempotent,
    compute_args_hash,
    expire_stale_actions,
)
from api.database import get_db
from api.dependencies import get_api_key

# isort: split
from api.dependencies import (
    CurrentUser,
    get_current_user_from_header,
)
from api.dual_control import (
    APPROVAL_EVENT_APPROVED,
    APPROVAL_EVENT_MAKER_CHECKER_VIOLATION,
    APPROVAL_EVENT_PROPOSED,
    APPROVAL_EVENT_REJECTED,
    record_approval_event,
)
from etap_integration.etap_rest import (
    EtapDrawPlan,
    ETAPRestError,
    _tenant_allowed,
    get_rest_client_from_env,
)
from etap_integration.post_draw_verifier import (
    NetworkVerificationResult,
    dispatch_load_flow_verification,
)

logger = logging.getLogger("engineering_service.etap_draw")

router = APIRouter(
    prefix="/api/v1/etap/draw",
    tags=["etap-draw"],
    dependencies=[Depends(get_api_key)],
)

TOOL_NAME = "etap_draw"
RISK_CLASS = "high"
FLAG_KEY = "etap_rest_draw"


def _get_configured_approval_store():
    """Return configured ApprovalStore when REDIS_URL is set, otherwise None (DB-only fallback)."""
    import os

    from cad_bim.transport.pairing_manager import get_approval_store

    if os.getenv("REDIS_URL", "").strip():
        return get_approval_store()
    return None


async def _mirror_approval_create(
    action_id: str,
    tenant_id: str,
    project_id: str,
    requested_by: str,
    ttl_sec: int = APPROVAL_TTL_SECONDS,
) -> None:
    store = _get_configured_approval_store()
    if store is None:
        return
    try:
        await store.atomic_create(
            action_id,
            {
                "action_id": action_id,
                "tenant_id": tenant_id,
                "project_id": project_id,
                "requested_by_user_id": requested_by,
            },
            ttl_sec=ttl_sec,
        )
    finally:
        close_fn = getattr(store, "close", None)
        if callable(close_fn):
            await close_fn()


async def _consume_approval_if_configured(
    db: AsyncSession, action_id: str, consumer_id: str
) -> bool:
    """Atomically consume approval; returns False on concurrent replay.

    F-b87c446028: when no Redis ApprovalStore is configured (DB-only fallback)
    this previously returned True unconditionally, so one decision could drive
    the external draw twice. The fallback now performs an atomic conditional
    UPDATE (pending → executing) guarded by rowcount, mirroring the
    api/dual_control.py row-lock pattern.
    """
    store = _get_configured_approval_store()
    if store is not None:
        try:
            consumed = await store.atomic_consume(action_id, consumer_id=consumer_id)
            return consumed is not None
        finally:
            close_fn = getattr(store, "close", None)
            if callable(close_fn):
                await close_fn()

    # DB-only fallback: atomic conditional status transition (rowcount guard).
    upd = (
        update(PendingAction)
        .where(PendingAction.id == action_id, PendingAction.status == "pending")
        .values(status="executing")
    )
    res = await db.execute(upd)
    return res.rowcount == 1


async def _verify_project_tenant(
    db: AsyncSession, project_id: Optional[str], user: CurrentUser
) -> None:
    """F-c123d232ce: verify the target ETAP project belongs to the caller's tenant.

    When the referenced project exists as a platform Project row, its tenant_id
    MUST match the caller's tenant (403 CROSS_TENANT_FORBIDDEN otherwise). A
    project_id without a platform Project row is a new ETAP-side drawing target
    (no tenant owns it yet) — the external ETAP system is gated separately by
    the ETAP_REST_ALLOWLIST. Applied on BOTH the propose and resolve paths so a
    cross-tenant project can neither be proposed nor executed.
    """
    if not project_id or not str(project_id).strip():
        return
    from api.projects import Project

    result = await db.execute(select(Project).where(Project.id == str(project_id)))
    project = result.scalar_one_or_none()
    if project is None:
        return  # no platform-owned project with this id — nothing to isolate
    if _norm_tenant(project.tenant_id) != _norm_tenant(user.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": CROSS_TENANT_FORBIDDEN,
                "message": "This project belongs to another tenant.",
            },
        )



def is_draw_enabled() -> bool:
    """Stored-flag gate. Default deny in EVERY environment.

    Only the stored feature flag status is checked — no environment variable
    override. This ensures the high-risk ETAP draw path can only be enabled
    through the proper administrative flag management interface.
    """
    try:
        from api.feature_flags import is_strict_feature_enabled

        return is_strict_feature_enabled(FLAG_KEY, default=False, allow_env_override=False)
    except Exception:
        return False


def _require_draw_enabled() -> None:
    if not is_draw_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "FEATURE_DISABLED",
                "message": "Automatic ETAP drawing is disabled (flag etap_rest_draw OFF).",
            },
        )


# ---------------------------------------------------------------------------
# Pydantic Request Models
# ---------------------------------------------------------------------------


class EtapDrawProposeRequest(EtapDrawPlan):
    """Propose body: full draw plan (validated locally, no HTTP yet)."""


class EtapDrawResolveRequest(BaseModel):
    """Payload for admin decision on a pending draw."""

    model_config = ConfigDict(strict=False)

    decision: str = Field(..., pattern="^(approve|reject)$", description="'approve' or 'reject'")
    reason: Optional[str] = Field(default=None, max_length=1000, description="Reason for decision")


# ---------------------------------------------------------------------------
# Maker endpoint
# ---------------------------------------------------------------------------


@router.post(
    "/propose",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        400: {"description": "Bad request"},
        403: {
            "description": "Forbidden — insufficient role, tenant not allowlisted, or feature disabled"
        },
        422: {"description": "Validation error — invalid draw plan"},
    },
)
async def propose_draw(
    plan: EtapDrawProposeRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Propose an automatic ETAP drawing (Maker action)."""
    _require_draw_enabled()
    endpoint = "POST /api/v1/etap/draw/propose"
    replay = await _replay_idempotent(db, idempotency_key, endpoint, user.tenant_id)
    if replay is not None:
        return replay

    # 1. RBAC: engineer or admin only
    if user.role not in ("engineer", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_PERMISSIONS",
                "message": f"User with role '{user.role}' cannot propose ETAP drawings. Engineer or Admin role required.",
            },
        )

    # 2. Tenant allowlist (fail-closed)
    if not _tenant_allowed(user.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "TENANT_NOT_ALLOWLISTED",
                "message": "This tenant is not allowlisted for automatic ETAP drawing.",
            },
        )

    # 2b. F-c123d232ce: the target ETAP project must belong to the maker's
    # tenant (cross-tenant project_id must be rejected at proposal time).
    await _verify_project_tenant(db, plan.project_id, user)

    # 3. Create PendingAction record (plan already validated by pydantic)
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=APPROVAL_TTL_SECONDS)
    plan_dict = plan.model_dump()

    action = PendingAction(
        tenant_id=user.tenant_id,
        session_id=f"etap_draw_{plan.project_id}",
        tool=TOOL_NAME,
        args_hash=compute_args_hash(plan_dict),
        risk_class=RISK_CLASS,
        status="pending",
        expires_at=expires_at,
        created_at=now,
        requested_by_user_id=user.user_id,
        requested_by_role=user.role,
        args=plan_dict,
    )
    db.add(action)
    await db.flush()

    record_approval_event(
        APPROVAL_EVENT_PROPOSED,
        action.id,
        user.user_id,
        {
            "project_id": plan.project_id,
            "elements": len(plan.items),
            "reason": plan.reason,
        },
    )

    response_data = {
        "success": True,
        "action_id": action.id,
        "status": "pending_approval",
        "project_id": plan.project_id,
        "elements": len(plan.items),
        "expires_at": expires_at.isoformat(),
        "message": "ETAP drawing proposed and held for dual-control approval by an independent admin.",
    }

    await _store_idempotent(db, idempotency_key, endpoint, user.tenant_id, response_data)
    await db.commit()
    await _mirror_approval_create(action.id, user.tenant_id, plan.project_id, user.user_id)

    logger.info(
        "ETAP draw proposed: action_id=%s project=%s by user=%s",
        action.id,
        plan.project_id,
        user.user_id,
    )
    return response_data


@router.get(
    "/pending",
    responses={
        403: {"description": "Forbidden — insufficient role or feature disabled"},
    },
)
async def list_pending_draws(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
):
    """List pending ETAP draw actions scoped strictly to current tenant."""
    _require_draw_enabled()
    await expire_stale_actions(db)

    result = await db.execute(
        select(PendingAction).where(
            PendingAction.tool == TOOL_NAME,
            PendingAction.status == "pending",
            func.coalesce(PendingAction.tenant_id, "") == _norm_tenant(user.tenant_id),
        )
    )
    pending = result.scalars().all()

    items = []
    for a in pending:
        args = a.args or {}
        items.append(
            {
                "action_id": a.id,
                "session_id": a.session_id,
                "project_id": args.get("project_id"),
                "elements": len(args.get("items") or []),
                "reason": args.get("reason"),
                "requested_by_user_id": a.requested_by_user_id,
                "requested_by_role": a.requested_by_role,
                "created_at": a.created_at.isoformat() if a.created_at else None,
                "expires_at": a.expires_at.isoformat() if a.expires_at else None,
            }
        )

    return {"success": True, "total": len(items), "data": items}


async def _load_authorized_draw_action(
    db: AsyncSession,
    action_id: str,
    user: CurrentUser,
    decision: str,
) -> PendingAction:
    """Validate admin RBAC, load pending draw action, enforce tenant isolation and anti-self-approval."""
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ADMIN_ROLE_REQUIRED",
                "message": "Only users with the 'admin' role can approve or reject ETAP drawings.",
            },
        )

    await expire_stale_actions(db)
    # F-b87c446028: row lock serialises concurrent resolves — a blocked reader
    # re-reads the latest committed row after the first resolver commits.
    result = await db.execute(
        select(PendingAction).where(PendingAction.id == action_id).with_for_update()
    )
    action = result.scalar_one_or_none()
    if action is None or action.tool != TOOL_NAME:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Draw action not found")

    if _norm_tenant(action.tenant_id) != _norm_tenant(user.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": CROSS_TENANT_FORBIDDEN,
                "message": "This draw action belongs to another tenant.",
            },
        )

    if action.status != "pending":
        return action

    if decision == "approve" and user.user_id == action.requested_by_user_id:
        record_approval_event(
            APPROVAL_EVENT_MAKER_CHECKER_VIOLATION,
            action.id,
            user.user_id,
            {
                "project_id": (action.args or {}).get("project_id"),
                "attempted_decision": decision,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "MAKER_CHECKER_VIOLATION",
                "message": "Self-approval is forbidden. A different authorized admin must approve this draw.",
            },
        )
    return action


async def _verify_full_network_draw(
    db: AsyncSession,
    action: PendingAction,
    user: CurrentUser,
    plans_count: int,
    executed_count: int,
) -> dict[str, Any]:
    """Run post-draw Load Flow verification and assemble full_network draw outcome payload."""
    from api.projects import Project

    project_id = str((action.args or {}).get("project_id") or "")
    proj_res = await db.execute(select(Project).where(Project.id == project_id))
    proj = proj_res.scalar_one_or_none()
    baseline_model = (proj.system_config or {}) if proj else {}

    if not proj or not proj.system_config:
        verification_result = NetworkVerificationResult(
            passed=False,
            status="baseline_missing",
            reason=f"Project '{project_id}' baseline topology missing or empty in project database.",
            details={"project_id": project_id},
        )
    else:
        verification_result = await dispatch_load_flow_verification(
            project_path=project_id,
            baseline_model=baseline_model,
        )

    curr = dict(action.args or {})
    curr["verification"] = verification_result.model_dump()
    curr["drawing_completed"] = True
    curr["verification_passed"] = bool(verification_result.passed)

    if verification_result.passed:
        action.status = "completed"
        action_success = True
    else:
        action.status = "failed"
        action_success = False
        curr["error"] = {
            "code": f"VERIFICATION_{verification_result.status.upper()}",
            "message": verification_result.reason or f"Verification status: {verification_result.status}",
            "status": verification_result.status,
            "verification_status": verification_result.status,
        }
        record_approval_event(
            "VERIFICATION_FAILED",
            action.id,
            user.user_id,
            {
                "status": verification_result.status,
                "reason": verification_result.reason,
            },
        )

    action.args = curr
    response_data: dict[str, Any] = {
        "success": action_success,
        "action_id": action.id,
        "status": action.status,
        "plan_kind": "full_network",
        "project_id": project_id,
        "total_chunks": plans_count,
        "executed_chunks": executed_count,
        "drawing_completed": True,
        "verification_passed": bool(verification_result.passed),
        "verification": verification_result.model_dump(),
    }
    if not action_success:
        response_data["error"] = curr["error"]
    return response_data


async def _execute_full_network_draw(
    db: AsyncSession,
    action: PendingAction,
    user: CurrentUser,
    idempotency_key: Optional[str],
    resolve_endpoint: str,
) -> dict[str, Any]:
    """Execute multi-chunk atomic full_network ETAP draw and persist idempotent response."""
    raw_chunks = (action.args or {}).get("chunks") or []
    if not raw_chunks:
        action.status = "failed"
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "INVALID_PLAN", "message": "No chunks found in full_network plan"},
        )

    try:
        plans = [EtapDrawPlan(**c) for c in raw_chunks]
    except Exception as exc:
        action.status = "failed"
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "INVALID_PLAN", "message": f"Stored chunk plan is invalid: {exc}"},
        )

    client = get_rest_client_from_env()

    async def _on_chunk(chunk_idx: int, res: Any, created_ids: list[str]) -> None:
        curr = dict(action.args or {})
        curr["completed_chunks"] = chunk_idx + 1
        curr["total_chunks"] = len(plans)
        curr["created_element_ids"] = created_ids
        action.args = curr

    try:
        from etap_integration.draw_plan_builder import execute_draw_plans_atomic

        executed = await execute_draw_plans_atomic(
            client,
            plans,
            on_chunk_completed=_on_chunk,
        )
    except ETAPRestError as exc:
        action.status = "failed"
        curr = dict(action.args or {})
        curr["error"] = {"code": exc.code, "message": exc.message, "details": exc.details}
        action.args = curr
        record_approval_event(
            "EXECUTION_FAILED",
            action.id,
            user.user_id,
            {"error": exc.code, "message": exc.message},
        )
        await db.commit()
        code = 503 if exc.code in ("MISSING_CONFIG", "UNAVAILABLE", "AUTH_FAILED") else 502
        raise HTTPException(
            status_code=code,
            detail={"code": exc.code, "message": exc.message, "details": exc.details},
        )

    response_data = await _verify_full_network_draw(db, action, user, len(plans), len(executed))
    await _store_idempotent(
        db, idempotency_key, resolve_endpoint, user.tenant_id, response_data
    )
    await db.commit()
    project_id = response_data["project_id"]
    if response_data["success"]:
        logger.info(
            "ETAP full network draw completed and verified: action_id=%s project=%s",
            action.id,
            project_id,
        )
    else:
        v = response_data["verification"]
        logger.warning(
            "ETAP full network draw executed but verification failed: action_id=%s project=%s status=%s reason=%s",
            action.id,
            project_id,
            v.get("status"),
            v.get("reason"),
        )
    return response_data


async def _execute_single_draw(
    db: AsyncSession,
    action: PendingAction,
    user: CurrentUser,
    idempotency_key: Optional[str],
    resolve_endpoint: str,
) -> dict[str, Any]:
    """Execute single-plan ETAP draw and persist readback verification outcome."""
    try:
        plan = EtapDrawPlan(**(action.args or {}))
    except Exception as exc:
        action.status = "failed"
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "INVALID_PLAN", "message": f"Stored draw plan is invalid: {exc}"},
        )

    try:
        client = get_rest_client_from_env()
        draw_res = await client.apply_draw(plan)
    except ETAPRestError as exc:
        action.status = "failed"
        await db.commit()
        code = 503 if exc.code in ("MISSING_CONFIG", "UNAVAILABLE", "AUTH_FAILED") else 502
        raise HTTPException(
            status_code=code,
            detail={"code": exc.code, "message": exc.message, "details": exc.details},
        )

    action.status = "completed" if draw_res.readback_verified else "failed"
    action_success = bool(draw_res.readback_verified)
    curr = dict(action.args or {})
    curr["drawing_completed"] = True
    curr["verification_passed"] = action_success
    if not action_success:
        curr["error"] = {
            "code": "VERIFICATION_READBACK_FAILED",
            "message": "Readback verification failed: elements created but could not be verified by readback",
            "status": "readback_failed",
            "verification_status": "readback_failed",
        }
        record_approval_event(
            "VERIFICATION_FAILED",
            action.id,
            user.user_id,
            {"status": "readback_failed", "drawing_id": draw_res.drawing_id},
        )
    action.args = curr

    response_data: dict[str, Any] = {
        "success": action_success,
        "action_id": action.id,
        "status": action.status,
        "drawing_completed": True,
        "verification_passed": action_success,
        "result": draw_res.model_dump(),
    }
    if not action_success:
        response_data["error"] = curr["error"]

    await _store_idempotent(db, idempotency_key, resolve_endpoint, user.tenant_id, response_data)
    await db.commit()

    logger.info("ETAP draw completed: action_id=%s drawing=%s", action.id, draw_res.drawing_id)
    return response_data


@router.post(
    "/{action_id}/resolve",
    responses={
        400: {"description": "Bad request"},
        403: {
            "description": "Forbidden — insufficient role, cross-tenant, or maker-checker violation"
        },
        404: {"description": "Draw action not found"},
    },
)
async def resolve_draw(
    action_id: str,
    body: EtapDrawResolveRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Approve or reject a pending ETAP drawing (Checker action)."""
    _require_draw_enabled()
    resolve_endpoint = f"POST /api/v1/etap/draw/{action_id}/resolve"
    replay = await _replay_idempotent(db, idempotency_key, resolve_endpoint, user.tenant_id)
    if replay is not None:
        return replay

    action = await _load_authorized_draw_action(db, action_id, user, body.decision)
    if action.status != "pending":
        return {
            "success": False,
            "error": {
                "code": "ALREADY_RESOLVED",
                "status": action.status,
                "message": f"Action is already '{action.status}'",
            },
        }

    if not await _consume_approval_if_configured(db, action.id, consumer_id=user.user_id):
        return {
            "success": False,
            "error": {
                "code": "ALREADY_RESOLVED",
                "status": "consumed",
                "message": "Action was already consumed by another worker.",
            },
        }

    action.decided_by_user_id = user.user_id
    action.decided_by_role = user.role
    action.resolved_at = datetime.now(UTC)

    if body.decision == "reject":
        action.status = "rejected"
        record_approval_event(
            APPROVAL_EVENT_REJECTED,
            action.id,
            user.user_id,
            {"reason": body.reason or "Rejected by administrator"},
        )
        await db.commit()
        return {
            "success": True,
            "action_id": action.id,
            "status": "rejected",
            "message": "Draw was rejected.",
        }

    if not _tenant_allowed(user.tenant_id):
        action.status = "failed"
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "TENANT_NOT_ALLOWLISTED",
                "message": "Tenant allowlist revoked before execution.",
            },
        )

    # F-c123d232ce (resolve path): re-verify the stored project still belongs
    # to this tenant before driving the external draw.
    await _verify_project_tenant(db, (action.args or {}).get("project_id"), user)

    action.status = "executing"
    record_approval_event(
        APPROVAL_EVENT_APPROVED,
        action.id,
        user.user_id,
        {"reason": body.reason or "Approved by administrator"},
    )
    await db.flush()

    if (action.args or {}).get("plan_kind") == "full_network":
        return await _execute_full_network_draw(db, action, user, idempotency_key, resolve_endpoint)
    return await _execute_single_draw(db, action, user, idempotency_key, resolve_endpoint)


@router.get(
    "/{action_id}/status",
    responses={
        403: {"description": "Forbidden — cross-tenant access"},
        404: {"description": "Draw action not found"},
    },
)
async def get_draw_status(
    action_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
):
    """Check status and readback verification of a draw action."""
    _require_draw_enabled()
    result = await db.execute(select(PendingAction).where(PendingAction.id == action_id))
    action = result.scalar_one_or_none()
    if action is None or action.tool != TOOL_NAME:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Draw action not found")
    if _norm_tenant(action.tenant_id) != _norm_tenant(user.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": CROSS_TENANT_FORBIDDEN,
                "message": "This draw action belongs to another tenant.",
            },
        )
    return {
        "success": True,
        "action_id": action.id,
        "status": action.status,
        "project_id": (action.args or {}).get("project_id"),
        "requested_by_user_id": action.requested_by_user_id,
        "decided_by_user_id": action.decided_by_user_id,
        "resolved_at": action.resolved_at.isoformat() if action.resolved_at else None,
    }


# ---------------------------------------------------------------------------
# Phase 3: Full-Network Draw from Project Topology (Dual-Control)
# ---------------------------------------------------------------------------

FLAG_FULL_NETWORK = "etap_draw_full_network"


def is_full_network_draw_enabled() -> bool:
    """Stored-flag gate. Default deny in EVERY environment.

    Only the stored feature flag status is checked — no environment variable
    override. This ensures the high-risk ETAP draw path can only be enabled
    through the proper administrative flag management interface.
    """
    try:
        from api.feature_flags import is_strict_feature_enabled

        return is_strict_feature_enabled(
            FLAG_FULL_NETWORK, default=False, allow_env_override=False
        )
    except Exception:
        return False


def _require_full_network_draw_enabled() -> None:
    if not is_full_network_draw_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "FEATURE_DISABLED",
                "message": "Full network ETAP drawing is disabled (flag etap_draw_full_network OFF).",
            },
        )


class EtapDrawFromProjectRequest(BaseModel):
    """Request model for proposing a full network draw from stored project topology."""

    model_config = ConfigDict(strict=False, extra="forbid")

    # X-98e6febe9a: restrict project_id to the safe-id charset so the value
    # can never alter the URL structure when interpolated into ETAP REST paths.
    project_id: str = Field(..., min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]{1,128}$")
    reason: str = Field(..., min_length=5, max_length=1000)
    max_items_per_chunk: int = Field(default=50, ge=1, le=50)


def _extract_network_from_project_config(
    system_config: dict[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Extracts normalized network elements from project.system_config.

    Returns:
        (network_dict, problems_list)
        where problems_list tracks incomplete, unmapped, or missing items.
    """
    problems: list[dict[str, Any]] = []
    if not isinstance(system_config, dict):
        return {"buses": []}, [{"error": "system_config_not_dict"}]

    # 1. Zenon network export format
    if "zenon_network" in system_config:
        from integrations.zenon_network_export.reader import parse_zenon_export

        raw_zn = system_config["zenon_network"]
        res = parse_zenon_export(raw_zn)
        if not res.is_valid:
            problems.append({"error": "zenon_parse_failed", "details": res.errors})
            return {"buses": []}, problems

        for inc in res.incomplete:
            problems.append(inc)
        for warn in res.warnings:
            problems.append({"warning": warn})

        network = {
            "buses": [b.model_dump() for b in res.contract.buses],
            "transformers": [xf.model_dump() for xf in res.contract.transformers],
            "lines": [l.model_dump() for l in res.contract.lines],
            "cables": [c.model_dump() for c in res.contract.cables],
            "breakers": [brk.model_dump() for brk in res.contract.breakers],
            "switches": [sw.model_dump() for sw in res.contract.switches],
            "loads": [ld.model_dump() for ld in res.contract.loads],
            "generators": [g.model_dump() for g in res.contract.generators],
            "motors": [m.model_dump() for m in res.contract.motors],
            "relays": [r.model_dump() for r in res.contract.relays],
            "capacitors": [cp.model_dump() for cp in res.contract.capacitors],
            "reactors": [rc.model_dump() for rc in res.contract.reactors],
        }
        return network, problems

    # 2. Direct objects / components dict
    if "objects" in system_config and isinstance(system_config["objects"], dict):
        return system_config["objects"], problems
    if "buses" in system_config and isinstance(system_config["buses"], list):
        return system_config, problems

    # 3. ADMS assets format (adms_assets or assets)
    raw_assets = system_config.get("adms_assets") or system_config.get("assets")
    if isinstance(raw_assets, list) and len(raw_assets) > 0:
        parsed: dict[str, list[dict[str, Any]]] = {
            "buses": [],
            "transformers": [],
            "lines": [],
            "cables": [],
            "breakers": [],
            "switches": [],
            "loads": [],
            "generators": [],
        }
        for item in raw_assets:
            if not isinstance(item, dict):
                continue
            atype = str(item.get("asset_type", "")).upper()
            aid = str(item.get("asset_id") or "")
            meta = dict(item.get("metadata") or {})
            name = str(meta.get("name") or aid)

            if atype in ("BUSBAR", "SUBSTATION", "BUS"):
                raw_kv = (
                    meta.get("nominal_voltage_kv")
                    if meta.get("nominal_voltage_kv") is not None
                    else meta.get("voltage_kv")
                )
                if raw_kv is None:
                    problems.append(
                        {
                            "element": aid,
                            "missing": "nominal_voltage_kv",
                            "reason": "missing_voltage",
                        }
                    )
                    continue
                try:
                    kv = float(raw_kv)
                except (ValueError, TypeError):
                    problems.append(
                        {"element": aid, "invalid": "nominal_voltage_kv", "value": raw_kv}
                    )
                    continue
                parsed["buses"].append({"id": aid, "name": name, "base_kv": kv})
            elif atype == "TRANSFORMER":
                fb = meta.get("from_bus")
                tb = meta.get("to_bus")
                if not fb or not tb:
                    problems.append(
                        {"element": aid, "missing": "terminals", "from_bus": fb, "to_bus": tb}
                    )
                entry: dict[str, Any] = {
                    "id": aid,
                    "name": name,
                    "from_bus": fb,
                    "to_bus": tb,
                }
                if meta.get("rating_mva") is not None:
                    try:
                        entry["rating_mva"] = float(meta["rating_mva"])
                    except (ValueError, TypeError):
                        pass
                parsed["transformers"].append(entry)
            elif atype == "LINE":
                fb = meta.get("from_bus")
                tb = meta.get("to_bus")
                if not fb or not tb:
                    problems.append(
                        {"element": aid, "missing": "terminals", "from_bus": fb, "to_bus": tb}
                    )
                entry = {
                    "id": aid,
                    "name": name,
                    "from_bus": fb,
                    "to_bus": tb,
                }
                for f in ("r_pu", "x_pu", "rating_mva"):
                    if meta.get(f) is not None:
                        try:
                            entry[f] = float(meta[f])
                        except (ValueError, TypeError):
                            pass
                parsed["lines"].append(entry)
            elif atype == "CABLE":
                fb = meta.get("from_bus")
                tb = meta.get("to_bus")
                if not fb or not tb:
                    problems.append(
                        {"element": aid, "missing": "terminals", "from_bus": fb, "to_bus": tb}
                    )
                parsed["cables"].append(
                    {
                        "id": aid,
                        "name": name,
                        "from_bus": fb,
                        "to_bus": tb,
                    }
                )
            elif atype == "BREAKER":
                fb = meta.get("from_bus")
                tb = meta.get("to_bus")
                if not fb or not tb:
                    problems.append(
                        {"element": aid, "missing": "terminals", "from_bus": fb, "to_bus": tb}
                    )
                parsed["breakers"].append(
                    {
                        "id": aid,
                        "name": name,
                        "from_bus": fb,
                        "to_bus": tb,
                    }
                )
            elif atype in ("DISCONNECTOR", "SWITCH"):
                fb = meta.get("from_bus")
                tb = meta.get("to_bus")
                if not fb or not tb:
                    problems.append(
                        {"element": aid, "missing": "terminals", "from_bus": fb, "to_bus": tb}
                    )
                parsed["switches"].append(
                    {
                        "id": aid,
                        "name": name,
                        "from_bus": fb,
                        "to_bus": tb,
                    }
                )
            elif atype == "LOAD":
                bus = meta.get("bus") or meta.get("from_bus")
                if not bus:
                    problems.append({"element": aid, "missing": "bus"})
                entry = {
                    "id": aid,
                    "name": name,
                    "bus": bus,
                }
                if meta.get("active_power_mw") is not None:
                    try:
                        entry["p_mw"] = float(meta["active_power_mw"])
                    except (ValueError, TypeError):
                        pass
                if meta.get("reactive_power_mvar") is not None:
                    try:
                        entry["q_mvar"] = float(meta["reactive_power_mvar"])
                    except (ValueError, TypeError):
                        pass
                parsed["loads"].append(entry)
            elif atype == "GENERATOR":
                bus = meta.get("bus") or meta.get("from_bus")
                if not bus:
                    problems.append({"element": aid, "missing": "bus"})
                parsed["generators"].append(
                    {
                        "id": aid,
                        "name": name,
                        "bus": bus,
                    }
                )
        return parsed, problems

    return {"buses": []}, problems


@router.post(
    "/from-project",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        400: {"description": "Bad request"},
        403: {
            "description": "Forbidden — insufficient role, tenant not allowlisted, or feature disabled"
        },
        404: {"description": "Project not found"},
        422: {"description": "Validation error — invalid network topology or empty plan"},
    },
)
async def propose_draw_from_project(
    body: EtapDrawFromProjectRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Propose an automatic full network ETAP drawing from stored project topology (Maker action)."""
    _require_draw_enabled()
    _require_full_network_draw_enabled()

    endpoint = "POST /api/v1/etap/draw/from-project"
    replay = await _replay_idempotent(db, idempotency_key, endpoint, user.tenant_id)
    if replay is not None:
        return replay

    # 1. RBAC: engineer or admin only
    if user.role not in ("engineer", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_PERMISSIONS",
                "message": f"User with role '{user.role}' cannot propose ETAP drawings. Engineer or Admin role required.",
            },
        )

    # 2. Tenant allowlist (fail-closed)
    if not _tenant_allowed(user.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "TENANT_NOT_ALLOWLISTED",
                "message": "This tenant is not allowlisted for automatic ETAP drawing.",
            },
        )

    # 3. Query Project from database
    from api.projects import Project

    result = await db.execute(select(Project).where(Project.id == body.project_id))
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found",
        )

    if _norm_tenant(project.tenant_id) != _norm_tenant(user.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": CROSS_TENANT_FORBIDDEN,
                "message": "This project belongs to another tenant.",
            },
        )

    # 4. Extract network data from project system_config
    network_data, problems = _extract_network_from_project_config(project.system_config or {})
    if any(p.get("error") == "zenon_parse_failed" for p in problems):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "ZENON_PARSE_FAILED",
                "message": "Zenon network export failed parsing or validation.",
                "details": [p for p in problems if p.get("error") == "zenon_parse_failed"],
            },
        )

    if not network_data.get("buses"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "NO_NETWORK_DATA",
                "message": "Project system_config does not contain valid network topology (assets or zenon_network).",
                "problems": problems,
            },
        )

    # 5. Build draw plan chunks
    from etap_integration.draw_plan_builder import build_draw_plan

    try:
        plans = build_draw_plan(
            network_data,
            project_id=body.project_id,
            max_items=body.max_items_per_chunk,
        )
    except ETAPRestError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": exc.code, "message": exc.message, "details": exc.details},
        )

    if not plans:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "EMPTY_PLAN", "message": "No drawable items generated."},
        )

    # 6. Create single parent PendingAction with plan_kind="full_network"
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=APPROVAL_TTL_SECONDS)
    total_elements = sum(len(p.items) for p in plans)

    parent_args = {
        "plan_kind": "full_network",
        "project_id": body.project_id,
        "reason": body.reason,
        "total_chunks": len(plans),
        "total_elements": total_elements,
        "chunks": [p.model_dump() for p in plans],
    }

    action = PendingAction(
        tenant_id=user.tenant_id,
        session_id=f"etap_draw_{body.project_id}",
        tool=TOOL_NAME,
        args_hash=compute_args_hash(parent_args),
        risk_class=RISK_CLASS,
        status="pending",
        expires_at=expires_at,
        created_at=now,
        requested_by_user_id=user.user_id,
        requested_by_role=user.role,
        args=parent_args,
    )
    db.add(action)
    await db.flush()

    record_approval_event(
        APPROVAL_EVENT_PROPOSED,
        action.id,
        user.user_id,
        {
            "project_id": body.project_id,
            "plan_kind": "full_network",
            "total_chunks": len(plans),
            "elements": total_elements,
            "reason": body.reason,
        },
    )

    response_data = {
        "success": True,
        "project_id": body.project_id,
        "action_id": action.id,
        "action_ids": [action.id],
        "total_chunks": len(plans),
        "total_elements": total_elements,
        "status": "pending_approval",
        "expires_at": expires_at.isoformat(),
        "message": f"Proposed full network draw with {len(plans)} chunk(s) held for dual-control approval.",
    }

    await _store_idempotent(db, idempotency_key, endpoint, user.tenant_id, response_data)
    await db.commit()
    await _mirror_approval_create(action.id, user.tenant_id, body.project_id, user.user_id)

    return response_data
