"""SCADA Endpoints API Router — /api/v1/scada/*

Modular home for SCADA data and safe real-time control operations.
Provides:
- GET  /api/v1/scada/live                   — Real-time telemetry snapshot
- GET  /api/v1/scada/devices                — Substation bays and device states
- POST /api/v1/scada/control/propose        — Propose control action (Maker / Engineer)
- GET  /api/v1/scada/control/pending        — List pending approvals for tenant
- POST /api/v1/scada/control/{id}/resolve   — Approve/Reject & Execute (Checker / Admin)
- GET  /api/v1/scada/control/{id}/status    — Check status and readback verification

Security & Compliance:
- Dual-control Maker-Checker enforcement (HTTP 403 MAKER_CHECKER_VIOLATION)
- Engineering Interlock validation (HTTP 422 InterlockViolation)
- Multi-tenant isolation (HTTP 403/404 CROSS_TENANT_FORBIDDEN)
- Idempotency & Verify-by-Readback
- Append-only audit logging
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

UTC = timezone.utc

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api._messages import ISO_8601_UTC_FMT, MSG_INTERNAL_ERROR
from api.approvals import (
    APPROVAL_TTL_SECONDS,
    PendingAction,
    _norm_tenant,
    _replay_idempotent,
    _store_idempotent,
    compute_args_hash,
    expire_stale_actions,
    validate_server_control_action,
)
from api.database import get_db

# isort: split
from api.dependencies import (
    CurrentUser,
    get_api_key,
    get_current_user_from_header,
)
from api.dual_control import (
    APPROVAL_EVENT_APPROVED,
    APPROVAL_EVENT_MAKER_CHECKER_VIOLATION,
    APPROVAL_EVENT_PROPOSED,
    APPROVAL_EVENT_REJECTED,
    record_approval_event,
)
from api.projects import Project
from scada.control_executor import _SIMULATED_DEVICES, scada_executor
from scada.interlock_engine import InterlockViolation, SCADAInterlockEngine
from scada.models import (
    CommandStatus,
    ControlActionType,
    ControlCommandRequest,
)

logger = logging.getLogger("engineering_service.scada")

MSG_CONTROL_ACTION_NOT_FOUND = "Control action not found"

router = APIRouter(
    prefix="/api/v1/scada",
    tags=["SCADA"],
    dependencies=[Depends(get_api_key)],
)

_interlock_engine = SCADAInterlockEngine()


def _utc_now_iso() -> str:
    """Return the current UTC time as an ISO-8601 'Z' timestamp."""
    return time.strftime(ISO_8601_UTC_FMT, time.gmtime())


# ---------------------------------------------------------------------------
# Pydantic Request Models
# ---------------------------------------------------------------------------


class SCADAResolveRequest(BaseModel):
    """Payload for admin decision on pending SCADA control action."""

    model_config = ConfigDict(strict=False)

    decision: str = Field(..., pattern="^(approve|reject)$", description="'approve' or 'reject'")
    reason: Optional[str] = Field(default=None, max_length=1000, description="Reason for decision")
    validation_results: Optional[Dict[str, Any]] = Field(default=None)
    program_suggestion: Optional[Dict[str, Any]] = Field(default=None)
    confirm_token: Optional[str] = Field(
        default=None,
        description="content-bound confirmation digest (binds decision to exact action args)",
    )
    override_reason: Optional[str] = Field(default=None, max_length=1000)


# ---------------------------------------------------------------------------
# Telemetry Endpoints
# ---------------------------------------------------------------------------


def _get_wired_scada_db():
    try:
        from scada_protocols.wiring import get_wired_manager

        mgr = get_wired_manager()
        if mgr is not None and mgr.is_started():
            return mgr.bridge.has_scada_db() and mgr.bridge._resolve_scada_db()
    except Exception:
        pass
    return None


async def _check_bridge_connection() -> bool:
    """Perform real connectivity check to SCADA bridge (wired DB or HTTP endpoint)."""
    # 1. Check local wired manager DB
    db = _get_wired_scada_db()
    if db is not None and getattr(db, "measurements", None):
        return True

    # 2. Check remote IEC 61850 / OPC-UA bridge HTTP health endpoint if configured
    bridge_url = os.getenv("SCADA_BRIDGE_URL", os.getenv("IEC61850_BRIDGE_URL"))
    if bridge_url:
        try:
            import httpx

            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(f"{bridge_url.rstrip('/')}/health")
                return resp.status_code == 200
        except Exception as err:
            logger.warning("SCADA remote bridge connection check failed: %s", err)
            return False

    return False


_SCADA_UNIT_MAP = {
    "VOLTAGE_MAGNITUDE": "kV",
    "CURRENT_MAGNITUDE": "A",
    "ACTIVE_POWER": "MW",
    "REACTIVE_POWER": "MVar",
    "FREQUENCY": "Hz",
    "BREAKER_STATUS": "state",
    "TAP_POSITION": "step",
}

_SIM_POINT_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("current_A", "I", "A"),
    ("voltage_kV", "V", "kV"),
    ("voltage_setpoint", "V_SP", "pu"),
)


def _collect_prod_telemetry_points() -> list[dict[str, Any]]:
    """Collect SCADA measurement points from the wired OT database."""
    db = _get_wired_scada_db()
    if db is None or not db.measurements:
        return []
    points: list[dict[str, Any]] = []
    for m in db.measurements.values():
        mtype_name = (
            m.measurement_type.name
            if hasattr(m.measurement_type, "name")
            else str(m.measurement_type)
        )
        q_name = m.quality.name if hasattr(m.quality, "name") else str(m.quality)
        points.append(
            {
                "tag": f"{m.element_id}.{mtype_name}",
                "value": float(m.value),
                "unit": _SCADA_UNIT_MAP.get(mtype_name, "unit"),
                "quality": q_name,
                "source_timestamp": getattr(m, "source_timestamp", m.timestamp),
            }
        )
    return points


def _collect_sim_telemetry_points() -> list[dict[str, Any]]:
    """Collect synthetic SCADA telemetry points from simulated devices."""
    points: list[dict[str, Any]] = []
    for dev_id, dev in _SIMULATED_DEVICES.items():
        quality = dev.get("quality", "GOOD")
        if "status" in dev:
            points.append(
                {
                    "tag": f"{dev_id}.STATUS",
                    "value": 1.0 if dev["status"] == "CLOSED" else 0.0,
                    "unit": "state",
                    "quality": quality,
                }
            )
        for field, suffix, unit in _SIM_POINT_FIELDS:
            if field in dev:
                points.append(
                    {
                        "tag": f"{dev_id}.{suffix}",
                        "value": float(dev[field]),
                        "unit": unit,
                        "quality": quality,
                    }
                )

    if not any(p["tag"] == "BUS1.V" for p in points):
        points.insert(0, {"tag": "BUS1.V", "value": 1.02, "unit": "pu", "quality": "GOOD"})
        points.insert(1, {"tag": "BUS1.F", "value": 50.0, "unit": "Hz", "quality": "GOOD"})
    return points


@router.get(
    "/live",
    responses={
        500: {"description": "Internal server error — telemetry fetch failed"},
    },
)
async def scada_live(request: Request):
    """Return a snapshot of the latest SCADA telemetry.

    Preserves 100% backward compatibility with existing consumers.
    Reports ``is_simulated=false`` only when running in production mode.
    """
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        from api.feature_flags import is_feature_enabled

        if is_feature_enabled("production_hardening", default=True) and not await _check_bridge_connection():
            logger.error(
                "SCADA telemetry failed: bridge not connected in production_hardening mode",
                extra={"trace_id": trace_id},
            )
            return JSONResponse(
                status_code=503,
                content={
                    "success": False,
                    "error": "SCADA bridge not configured",
                    "trace_id": trace_id,
                },
            )

        is_prod = os.getenv("SCADA_MODE", "simulation").lower() == "production"
        points = _collect_prod_telemetry_points() if is_prod else _collect_sim_telemetry_points()

        return {
            "success": True,
            "is_simulated": not is_prod,
            "data": {
                "timestamp": _utc_now_iso(),
                "source": "production_ot" if is_prod else "synthetic",
                "points": points,
            },
        }
    except Exception as exc:
        logger.exception("scada_live_failed error=%s", exc, extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.get(
    "/devices",
    responses={
        403: {"description": "Forbidden — insufficient permissions"},
    },
)
async def scada_devices(
    user: CurrentUser = Depends(get_current_user_from_header),
):
    """List substation bays and physical devices with their current operational states."""
    is_prod = os.getenv("SCADA_MODE", "simulation").lower() == "production"
    devices = []
    if is_prod:
        db = _get_wired_scada_db()
        if db is not None and db.switch_devices:
            for dev_id, sw in db.switch_devices.items():
                devices.append(
                    {
                        "device_id": dev_id,
                        "status": sw.status.name if hasattr(sw.status, "name") else str(sw.status),
                        "quality": "GOOD",
                        "control_mode": "REMOTE",
                        "voltage_kV": db.get_latest_voltage(sw.from_element)
                        or db.get_latest_voltage(sw.to_element),
                        "current_A": None,
                        "tap_position": None,
                        "timestamp": datetime.now(UTC).isoformat(),
                    }
                )
    else:
        for dev_id, dev_data in _SIMULATED_DEVICES.items():
            devices.append(
                {
                    "device_id": dev_id,
                    "status": dev_data.get("status", "NORMAL"),
                    "quality": dev_data.get("quality", "GOOD"),
                    "control_mode": dev_data.get("control_mode", "REMOTE"),
                    "voltage_kV": dev_data.get("voltage_kV"),
                    "current_A": dev_data.get("current_A"),
                    "tap_position": dev_data.get("tap_position"),
                    "timestamp": dev_data.get("timestamp"),
                }
            )

    return {
        "success": True,
        "tenant_id": user.tenant_id,
        "data": devices,
    }


# ---------------------------------------------------------------------------
# Control & Interlock Endpoints (Dual-Control Protected)
# ---------------------------------------------------------------------------


async def _load_project_network_and_coordination(
    db: AsyncSession,
    command: ControlCommandRequest,
    tenant_id: Optional[str],
) -> tuple[Any, Any]:
    """Load network topology and bay protection settings for SCADA interlocks."""
    proj = None
    if command.project_id:
        proj_res = await db.execute(select(Project).where(Project.id == command.project_id))
        proj = proj_res.scalar_one_or_none()
        # F-857bc7ae25: tenant isolation — never evaluate interlocks against
        # another tenant's network/protection model. A project is usable when
        # it belongs to the caller's tenant or is a platform (NULL-tenant)
        # project, mirroring the fallback branch below and the resolve-time
        # CROSS_TENANT_FORBIDDEN check.
        if proj is not None and proj.tenant_id not in (tenant_id, None):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "CROSS_TENANT_FORBIDDEN",
                    "message": "The requested project belongs to another tenant.",
                },
            )
    else:
        for tenant_filter in (Project.tenant_id == tenant_id, Project.tenant_id.is_(None)):
            proj_res = await db.execute(
                select(Project)
                .where(tenant_filter, Project.status == "active")
                .order_by(Project.updated_at.desc())
            )
            proj = proj_res.scalars().first()
            if proj:
                break

    if not proj or not proj.system_config:
        return None, None

    network_data = proj.system_config
    prot_settings = network_data.get("protection_settings", {}) or network_data.get(
        "coordination", {}
    )
    coordination_data = (
        prot_settings.get(command.bay_id or command.device_id) or prot_settings.get("default")
    )
    return network_data, coordination_data


def _enforce_propose_interlocks(
    command: ControlCommandRequest,
    telemetry: dict[str, Any],
    network_data: Any,
    coordination_data: Any,
) -> None:
    """Enforce active network model requirement and engineering interlocks."""
    if command.action_type in (ControlActionType.BREAKER_OPEN, ControlActionType.BREAKER_CLOSE):
        if not network_data or "branches" not in network_data:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "MISSING_NETWORK_MODEL",
                    "message": "Breaker switching requires an active network model with branches for What-If contingency analysis.",
                },
            )

    try:
        _interlock_engine.pre_flight_check(
            command=command,
            telemetry=telemetry,
            network_data=network_data,
            coordination_data=coordination_data,
        )
    except InterlockViolation as violation:
        logger.warning(
            "SCADA control proposal blocked by interlock: device=%s code=%s msg=%s",
            command.device_id,
            violation.code,
            violation.message,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": violation.code,
                "message": violation.message,
                "details": violation.details,
            },
        )


@router.post(
    "/control/propose",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        400: {"description": "Bad request"},
        403: {"description": "Forbidden — insufficient role or feature disabled"},
        422: {"description": "Validation error — interlock violation or missing network model"},
    },
)
async def propose_control_action(
    command: ControlCommandRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Propose a SCADA control operation (Maker action).

    Enforces:
    - Role authorization (engineer or admin required; operators/viewers are rejected)
    - Pre-flight Engineering Interlock checks (load flow overload & protection coordination)
    - Storing in database-backed ``PendingAction`` table with 300s TTL
    - Idempotency replay guard
    """
    endpoint = "POST /api/v1/scada/control/propose"
    replay = await _replay_idempotent(db, idempotency_key, endpoint, user.tenant_id)
    if replay is not None:
        return replay

    # 1. RBAC: Only engineer or admin can propose control commands
    if user.role not in ("engineer", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_PERMISSIONS",
                "message": f"User with role '{user.role}' cannot propose control commands. Engineer or Admin role required.",
            },
        )

    # 2. Pre-flight Engineering Interlock validation
    telemetry = {command.device_id: scada_executor.get_device_telemetry(command.device_id)}
    network_data, coordination_data = await _load_project_network_and_coordination(
        db, command, user.tenant_id
    )
    _enforce_propose_interlocks(command, telemetry, network_data, coordination_data)

    # 3. Create PendingAction record
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=APPROVAL_TTL_SECONDS)
    cmd_dict = command.model_dump()

    action = PendingAction(
        tenant_id=user.tenant_id,
        session_id=f"bay_{command.device_id}",
        tool="scada_control",
        args_hash=compute_args_hash(cmd_dict),
        risk_class="critical",
        status="pending",
        expires_at=expires_at,
        created_at=now,
        requested_by_user_id=user.user_id,
        requested_by_role=user.role,
        args=cmd_dict,
    )
    db.add(action)
    await db.flush()

    record_approval_event(
        APPROVAL_EVENT_PROPOSED,
        action.id,
        user.user_id,
        {
            "device_id": command.device_id,
            "action_type": command.action_type.value,
            "target_value": command.target_value,
            "reason": command.reason,
        },
    )

    response_data = {
        "success": True,
        "action_id": action.id,
        "status": "pending_approval",
        "device_id": command.device_id,
        "action_type": command.action_type.value,
        "expires_at": expires_at.isoformat(),
        "message": "Control command proposed and held for dual-control approval by an independent admin.",
    }

    await _store_idempotent(db, idempotency_key, endpoint, user.tenant_id, response_data)
    await db.commit()

    logger.info("SCADA command proposed: action_id=%s", action.id)
    return response_data


@router.get(
    "/control/pending",
    responses={
        403: {"description": "Forbidden — insufficient role"},
    },
)
async def list_pending_control_actions(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
):
    """List pending SCADA control actions scoped strictly to current tenant."""
    # F-b76d51acfa: RBAC — engineer or admin required (documented 403),
    # mirroring the role gate on propose_control_action.
    if user.role not in ("engineer", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "INSUFFICIENT_PERMISSIONS",
                "message": f"User with role '{user.role}' cannot list pending control actions. Engineer or Admin role required.",
            },
        )

    await expire_stale_actions(db)

    result = await db.execute(
        select(PendingAction).where(
            PendingAction.tool == "scada_control",
            PendingAction.status == "pending",
            func.coalesce(PendingAction.tenant_id, "") == _norm_tenant(user.tenant_id),
        )
    )
    pending = result.scalars().all()

    items = []
    for a in pending:
        items.append(
            {
                "action_id": a.id,
                "session_id": a.session_id,
                "device_id": (a.args or {}).get("device_id"),
                "action_type": (a.args or {}).get("action_type"),
                "target_value": (a.args or {}).get("target_value"),
                "reason": (a.args or {}).get("reason"),
                "requested_by_user_id": a.requested_by_user_id,
                "requested_by_role": a.requested_by_role,
                "created_at": a.created_at.isoformat() if a.created_at else None,
                "expires_at": a.expires_at.isoformat() if a.expires_at else None,
            }
        )

    return {
        "success": True,
        "total": len(items),
        "data": items,
    }


@router.post(
    "/control/{action_id}/resolve",
    responses={
        400: {"description": "Bad request"},
        403: {
            "description": "Forbidden — insufficient role, cross-tenant, or maker-checker violation"
        },
        404: {"description": "Control action not found"},
    },
)
async def resolve_control_action(
    action_id: str,
    body: SCADAResolveRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Approve or reject a pending SCADA control action (Checker action).

    Enforces:
    - Admin role requirement
    - Anti-self-approval (MAKER_CHECKER_VIOLATION HTTP 403)
    - Multi-tenant scoping
    - Live protocol execution with verify-by-readback
    - Full immutable audit record
    """
    resolve_endpoint = f"POST /api/v1/scada/control/{action_id}/resolve"
    replay = await _replay_idempotent(db, idempotency_key, resolve_endpoint, user.tenant_id)
    if replay is not None:
        return replay

    # 1. RBAC: Only admin can approve/reject, unless licensed engineer in validated self-confirmation lane
    is_self_confirm_payload = body.confirm_token is not None
    if user.role != "admin" and not (user.role == "engineer" and is_self_confirm_payload):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ADMIN_ROLE_REQUIRED",
                "message": "Only users with the 'admin' role can approve or reject SCADA control actions.",
            },
        )

    await expire_stale_actions(db)

    result = await db.execute(
        select(PendingAction).where(PendingAction.id == action_id).with_for_update()
    )
    action = result.scalar_one_or_none()
    if action is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=MSG_CONTROL_ACTION_NOT_FOUND
        )

    # 2. Tenant isolation
    if _norm_tenant(action.tenant_id) != _norm_tenant(user.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "CROSS_TENANT_FORBIDDEN",
                "message": "This control action belongs to another tenant.",
            },
        )

    # 3. Action status check
    if action.status != "pending":
        return {
            "success": False,
            "error": {
                "code": "ALREADY_RESOLVED",
                "status": action.status,
                "message": f"Action is already '{action.status}'",
            },
        }

    # 4. Anti-Self-Approval (Maker-Checker violation) with Validated Self-Confirmation exception
    is_self_approved = False
    if body.decision == "approve" and user.user_id == action.requested_by_user_id:
        token_matches = is_self_confirm_payload and (body.confirm_token == action.args_hash)
        if token_matches:
            # Server-side validation MUST be authoritative
            valid, server_validation, err_code = validate_server_control_action(action)
            if not valid:
                record_approval_event(
                    APPROVAL_EVENT_MAKER_CHECKER_VIOLATION,
                    action.id,
                    user.user_id,
                    {
                        "device_id": (action.args or {}).get("device_id"),
                        "attempted_decision": body.decision,
                        "rejection_reason": server_validation.get("reason"),
                        "error_code": err_code,
                    },
                )
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail={
                        "code": "MAKER_CHECKER_VIOLATION",
                        "message": (
                            f"Server validation failed for self-confirmation: "
                            f"{server_validation.get('reason', 'Verification failed')}. "
                            f"A different authorized admin must approve this critical control action."
                        ),
                    },
                )

            is_self_approved = True
            action.validation_snapshot = {
                "server_validation": server_validation,
                "validation_results": server_validation,
                "client_supplied_results": body.validation_results,
                "program_suggestion": body.program_suggestion,
                "confirm_token": body.confirm_token,
                "override_reason": body.override_reason,
                "self_approved": True,
            }
        else:
            record_approval_event(
                APPROVAL_EVENT_MAKER_CHECKER_VIOLATION,
                action.id,
                user.user_id,
                {
                    "device_id": (action.args or {}).get("device_id"),
                    "attempted_decision": body.decision,
                },
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "MAKER_CHECKER_VIOLATION",
                    "message": "Self-approval is forbidden. A different authorized admin must approve this critical control action.",
                },
            )

    now = datetime.now(UTC)
    action.decided_by_user_id = user.user_id
    action.decided_by_role = user.role
    action.resolved_at = now

    # F-33d962a923: atomically claim the pending action (pending -> rejected
    # or pending -> executing) with a conditional UPDATE + rowcount check so
    # concurrent resolves cannot double-execute a physical control command or
    # execute against a rejection — mirroring the row-lock pattern of
    # api/dual_control.py. Combined with the SELECT ... FOR UPDATE above,
    # a racing resolve re-reads the committed status and aborts here.
    _claim_status = "rejected" if body.decision == "reject" else "executing"
    _claim = await db.execute(
        update(PendingAction)
        .where(PendingAction.id == action.id, PendingAction.status == "pending")
        .values(
            status=_claim_status,
            decided_by_user_id=user.user_id,
            decided_by_role=user.role,
            resolved_at=now,
        )
    )
    if _claim.rowcount == 0:
        # Lost the race — the action was resolved by a concurrent request.
        return {
            "success": False,
            "error": {
                "code": "ALREADY_RESOLVED",
                "status": action.status,
                "message": f"Action is already '{action.status}'",
            },
        }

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
            "message": "Control action was rejected.",
        }

    # 5. Approved -> Dispatch execution & verify by readback
    action.status = "executing"
    record_approval_event(
        APPROVAL_EVENT_APPROVED,
        action.id,
        user.user_id,
        {
            "reason": body.reason or "Approved by administrator",
            "self_approved": is_self_approved,
            "validation_snapshot": action.validation_snapshot,
        },
    )
    await db.flush()

    cmd_req = ControlCommandRequest(**(action.args or {}))
    exec_res = await scada_executor.execute_command(cmd_req, action_id=action.id)

    if exec_res.status == CommandStatus.COMPLETED:
        action.status = "completed"
    else:
        action.status = "failed"

    response_data = {
        "success": exec_res.readback_verified,
        "action_id": action.id,
        "status": action.status,
        "result": exec_res.model_dump(),
    }

    await _store_idempotent(db, idempotency_key, resolve_endpoint, user.tenant_id, response_data)
    await db.commit()

    return response_data


@router.get(
    "/control/{action_id}/status",
    responses={
        404: {"description": "Control action not found"},
    },
)
async def get_control_action_status(
    action_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user_from_header),
):
    """Retrieve detailed status of a proposed/executed control action."""
    result = await db.execute(select(PendingAction).where(PendingAction.id == action_id))
    action = result.scalar_one_or_none()
    if action is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=MSG_CONTROL_ACTION_NOT_FOUND
        )

    if _norm_tenant(action.tenant_id) != _norm_tenant(user.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=MSG_CONTROL_ACTION_NOT_FOUND
        )

    return {
        "success": True,
        "data": {
            "action_id": action.id,
            "status": action.status,
            "device_id": (action.args or {}).get("device_id"),
            "action_type": (action.args or {}).get("action_type"),
            "target_value": (action.args or {}).get("target_value"),
            "requested_by_user_id": action.requested_by_user_id,
            "decided_by_user_id": action.decided_by_user_id,
            "created_at": action.created_at.isoformat() if action.created_at else None,
            "resolved_at": action.resolved_at.isoformat() if action.resolved_at else None,
        },
    }
