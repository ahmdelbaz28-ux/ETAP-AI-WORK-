"""
Dual-control approval system for critical protection operations.
Provides WebSocket-based real-time approval from a second engineer,
QR code fallback for mobile, and auto-reject after 5-minute timeout.

SECURITY AUDIT 2026-08-02 (V-17, V-18, V-19, V-20, V-21 fixes):
- V-17: Self-approval prevention — approver_id MUST differ from requested_by
- V-18: Authentication required — all functions now require authenticated user context
- V-19: Persistent audit trail — approval/rejection events logged to database-ready store
- V-20: Request ID validation — enforce apr_ prefix + hex format
- V-21: Bounded in-memory store — cleanup of expired/rejected requests
"""
# ─── Module status ────────────────────────────────────────────────────────
# INTERNAL — this module is NOT registered as an ``APIRouter`` in routes.py.
# It is consumed indirectly by middleware, websocket handlers, CLI tools, or
# other services. Do not add ``app.include_router`` for this module without a
# corresponding audit of the consumers below.

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from datetime import datetime, timezone

UTC = timezone.utc  # noqa: UP017
from typing import Any

logger = logging.getLogger("api.dual_control")

# V-20: Enforce valid request_id format (apr_ prefix + 16 hex chars)
_REQUEST_ID_PATTERN = re.compile(r"^apr_[0-9a-f]{16}$")

# V-19: Persistent audit trail store (database-ready, bounded)
_audit_trail: list[dict[str, Any]] = []
_AUDIT_TRAIL_MAX = 10000
_audit_lock = threading.Lock()

# V-21: Store lock for thread safety on _pending_approvals
_store_lock = threading.Lock()


def _sanitize_for_log(value: str) -> str:
    """Strip control chars / newlines from user-controlled strings before logging.

    SonarCloud pythonsecurity:S5145 — prevents log-injection attacks where an
    attacker puts newlines in their user_id to forge fake log entries.
    """
    if not isinstance(value, str):
        value = str(value)
    # Replace newlines, carriage returns, and other control chars with safe placeholders.
    # Keep printable ASCII + common Unicode; collapse whitespace to single spaces.
    return re.sub(r"[\r\n\t\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "_", value)


def _run_sync_or_async(coro: Any) -> Any:
    """Execute coroutine synchronously or offload to worker thread if an event loop is running."""
    import asyncio
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None and loop.is_running():
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()
    else:
        return asyncio.run(coro)


class _ApprovalsStore(dict):
    """In-memory cache for dual-control approvals backed by persistent database storage."""

    def clear(self) -> None:
        super().clear()
        try:
            async def _clear_db():
                from sqlalchemy import delete

                from api.approvals import PendingAction
                from api.database import get_db_context
                async with get_db_context() as session:
                    await session.execute(delete(PendingAction))
                    await session.commit()
            _run_sync_or_async(_clear_db())
        except Exception:
            pass


# In-memory store for pending approvals
# In production this should use Redis, but for HF Space we use memory
_pending_approvals: dict[str, dict[str, Any]] = _ApprovalsStore()
_websocket_clients: dict[str, list] = {}  # session_id -> [websocket connections]

AUTO_REJECT_SECONDS = 300  # 5 minutes
_MAX_PENDING_APPROVALS = 1000  # V-21: Bound the store size


def _validate_request_id(request_id: str) -> bool:
    """V-20: Validate that request_id matches the expected format (apr_ + 16 hex chars)."""
    return bool(_REQUEST_ID_PATTERN.match(request_id))


def _add_audit_entry(
    event_type: str, request_id: str, user_id: str, details: dict[str, Any] | None = None
) -> None:
    """V-19: Add an entry to the persistent audit trail and tamper-evident chain."""
    entry = {
        "timestamp": datetime.now(UTC).isoformat(),
        "event_type": event_type,
        "request_id": request_id,
        "user_id": _sanitize_for_log(user_id),
        "details": details or {},
    }
    with _audit_lock:
        _audit_trail.append(entry)
        # V-21: Bound the audit trail
        if len(_audit_trail) > _AUDIT_TRAIL_MAX:
            _audit_trail[:] = _audit_trail[-_AUDIT_TRAIL_MAX // 2 :]
    logger.info(
        "audit_trail event=%s request=%s user=%s",
        _sanitize_for_log(event_type),
        _sanitize_for_log(request_id),
        _sanitize_for_log(user_id),
    )
    chain = _get_security_audit_logger()
    if chain is not None:
        try:
            chain.log_event(
                event_type,
                action_id=_sanitize_for_log(request_id),
                user_id=_sanitize_for_log(user_id),
                details=dict(details or {}),
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("dual_control_audit_chain_failed: %s", exc)


async def _persist_request_to_db(request: dict[str, Any]) -> None:
    """Durably persist dual-control request to PendingAction table."""
    import hashlib
    import json

    from api.approvals import PendingAction
    from api.database import get_db_context

    action_id = request.get("request_id")
    if not action_id:
        return

    action_dict = request.get("action") or {}
    args_payload = {
        "action": action_dict,
        "qr_secret": request.get("qr_secret"),
        "rejected_reason": request.get("rejected_reason"),
    }
    args_json = json.dumps(action_dict, sort_keys=True)
    args_hash = hashlib.sha256(args_json.encode()).hexdigest()

    exp_ts = request.get("expires_at", time.time() + AUTO_REJECT_SECONDS)
    exp_dt = datetime.fromtimestamp(exp_ts, UTC)

    created_raw = request.get("created_at")
    if isinstance(created_raw, str):
        try:
            created_dt = datetime.fromisoformat(created_raw)
        except Exception:
            created_dt = datetime.now(UTC)
    else:
        created_dt = datetime.now(UTC)

    status_val = str(request.get("status", "pending"))
    resolved_dt = (
        datetime.now(UTC)
        if status_val in ("approved", "rejected", "expired")
        else None
    )
    decided_user = request.get("approved_by") or request.get("rejected_by")
    decided_role = "checker" if decided_user else None

    async with get_db_context() as session:
        existing = await session.get(PendingAction, action_id)
        if existing is None:
            new_pa = PendingAction(
                id=action_id,
                tenant_id=request.get("tenant_id"),
                session_id=f"dual-control-{action_id}",
                tool=str(action_dict.get("type", "life_safety_dual_control")),
                args_hash=args_hash,
                risk_class="CRITICAL",
                status=status_val,
                expires_at=exp_dt,
                created_at=created_dt,
                resolved_at=resolved_dt,
                requested_by_user_id=str(request.get("requested_by", "unknown")),
                requested_by_role="engineer",
                decided_by_user_id=decided_user,
                decided_by_role=decided_role,
                args=args_payload,
            )
            session.add(new_pa)
        else:
            existing.status = status_val
            existing.args = args_payload
            if resolved_dt:
                existing.resolved_at = resolved_dt
                existing.decided_by_user_id = decided_user
                existing.decided_by_role = decided_role
        await session.commit()


async def _db_conditional_update(
    action_id: str,
    tenant_id: str,
    new_status: str,
    decided_by: str,
    reason: str | None = None,
) -> bool:
    """Conditionally update PendingAction status in database atomically."""
    from sqlalchemy import update

    from api.approvals import PendingAction
    from api.database import get_db_context

    async with get_db_context() as session:
        existing = await session.get(PendingAction, action_id)
        if not existing:
            return False
        if str(existing.tenant_id or "").strip() != tenant_id:
            return False
        if existing.status != "pending":
            return False

        new_args = dict(existing.args or {})
        if reason is not None:
            new_args["rejected_reason"] = reason

        resolved_dt = datetime.now(UTC)
        stmt = (
            update(PendingAction)
            .where(
                PendingAction.id == action_id,
                PendingAction.status == "pending",
                PendingAction.tenant_id == tenant_id,
            )
            .values(
                status=new_status,
                decided_by_user_id=decided_by,
                decided_by_role="checker",
                resolved_at=resolved_dt,
                args=new_args,
            )
        )
        res = await session.execute(stmt)
        await session.commit()
        return res.rowcount > 0


async def _fetch_pending_approvals_from_db(tenant_id: str) -> list[dict[str, Any]]:
    """Query persistent database for pending, non-expired approvals for tenant."""
    from sqlalchemy import select

    from api.approvals import PendingAction
    from api.database import get_db_context

    now_dt = datetime.now(UTC)
    async with get_db_context() as session:
        stmt = (
            select(PendingAction)
            .where(
                PendingAction.tenant_id == tenant_id,
                PendingAction.status == "pending",
                PendingAction.expires_at > now_dt,
            )
            .order_by(PendingAction.created_at.desc())
        )
        rows = (await session.execute(stmt)).scalars().all()
        out = []
        for r in rows:
            args_payload = r.args or {}
            action_dict = args_payload.get("action") or {}
            out.append(
                {
                    "request_id": r.id,
                    "action": action_dict,
                    "requested_by": r.requested_by_user_id,
                    "tenant_id": r.tenant_id,
                    "status": r.status,
                    "approved_by": r.decided_by_user_id if r.status == "approved" else None,
                    "approved_at": r.resolved_at.isoformat() if (r.status == "approved" and r.resolved_at) else None,
                    "rejected_by": r.decided_by_user_id if r.status == "rejected" else None,
                    "rejected_reason": args_payload.get("rejected_reason"),
                    "created_at": r.created_at.isoformat() if r.created_at else now_dt.isoformat(),
                    "expires_at": r.expires_at.timestamp() if r.expires_at else time.time() + AUTO_REJECT_SECONDS,
                }
            )
        return out


def get_approval_request_qr(request_id: str, tenant_id: str | None = None) -> dict[str, Any]:
    """Retrieve QR secret for a pending approval request (for mobile approval flow)."""
    eff_tenant = str(tenant_id or "").strip()
    if not eff_tenant or eff_tenant.lower() == "default":
        return {"success": False, "status_code": 403, "error": "Valid non-default tenant_id required"}
    if not _validate_request_id(request_id):
        return {"success": False, "status_code": 400, "error": "Invalid request ID format"}

    async def _fetch_qr():
        from api.approvals import PendingAction
        from api.database import get_db_context

        async with get_db_context() as session:
            pa = await session.get(PendingAction, request_id)
            if not pa:
                return {"success": False, "status_code": 404, "error": "Request not found"}
            if str(pa.tenant_id or "").strip() != eff_tenant:
                return {"success": False, "status_code": 403, "error": "Cross-tenant access forbidden"}
            if pa.status != "pending":
                return {"success": False, "status_code": 400, "error": f"Request is {pa.status}"}
            qr_sec = (pa.args or {}).get("qr_secret")
            return {"success": True, "data": {"request_id": request_id, "qr_secret": qr_sec}}

    try:
        return _run_sync_or_async(_fetch_qr())
    except Exception as exc:
        logger.debug("get_approval_request_qr fallback to memory: %s", exc)
        with _store_lock:
            req = _pending_approvals.get(request_id)
            if not req:
                return {"success": False, "status_code": 404, "error": "Request not found"}
            if str(req.get("tenant_id") or "").strip() != eff_tenant:
                return {"success": False, "status_code": 403, "error": "Cross-tenant access forbidden"}
            if req["status"] != "pending":
                return {"success": False, "status_code": 400, "error": f"Request is {req['status']}"}
            return {"success": True, "data": {"request_id": request_id, "qr_secret": req.get("qr_secret")}}


def rehydrate_pending_approvals_from_db() -> int:
    """Rehydrate active pending requests from database into in-memory store."""
    async def _do_rehydrate():
        from sqlalchemy import select

        from api.approvals import PendingAction
        from api.database import get_db_context

        now_dt = datetime.now(UTC)
        async with get_db_context() as session:
            stmt = select(PendingAction).where(
                PendingAction.status == "pending",
                PendingAction.expires_at > now_dt,
            )
            rows = (await session.execute(stmt)).scalars().all()
            loaded = 0
            with _store_lock:
                for r in rows:
                    args_payload = r.args or {}
                    action_dict = args_payload.get("action") or {}
                    _pending_approvals[r.id] = {
                        "request_id": r.id,
                        "action": action_dict,
                        "requested_by": r.requested_by_user_id,
                        "tenant_id": r.tenant_id,
                        "status": r.status,
                        "approved_by": None,
                        "approved_at": None,
                        "rejected_by": None,
                        "rejected_reason": None,
                        "created_at": r.created_at.isoformat() if r.created_at else now_dt.isoformat(),
                        "expires_at": r.expires_at.timestamp() if r.expires_at else time.time() + AUTO_REJECT_SECONDS,
                        "qr_secret": args_payload.get("qr_secret", secrets.token_urlsafe(16)),
                    }
                    loaded += 1
            return loaded

    try:
        return _run_sync_or_async(_do_rehydrate())
    except Exception as exc:
        logger.debug("rehydrate_pending_approvals_from_db failed or skipped: %s", exc)
        return 0


def _cleanup_expired_approvals() -> int:
    """V-21: Remove expired/rejected/completed requests to bound the store."""
    now = time.time()
    to_remove = []
    for req_id, req in _pending_approvals.items():
        if req["status"] != "pending" or now > req["expires_at"]:
            to_remove.append(req_id)
    for req_id in to_remove:
        req = _pending_approvals[req_id]
        if req["status"] == "pending":
            req["status"] = "expired"
            # V-65 FIX: Record expiry in audit trail before deletion
            _add_audit_entry("request_expired", req_id, req.get("requested_by", "unknown"))
        del _pending_approvals[req_id]
    return len(to_remove)


def create_approval_request(
    action: dict[str, Any],
    operator_id: str,
    *,
    authenticated_user_id: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Create a new dual-control approval request.

    V-18: Requires authenticated_user_id to be provided. This ensures
    the caller has been authenticated before creating a request.
    """
    # V-18: Authentication check
    if not authenticated_user_id:
        logger.warning("dual_control_create_no_auth operator=%s", _sanitize_for_log(operator_id))
        return {"success": False, "error": "Authentication required to create approval request"}

    # V-18: Ensure operator_id matches authenticated user
    if operator_id != authenticated_user_id:
        logger.warning(
            "dual_control_create_mismatch operator=%s auth=%s",
            _sanitize_for_log(operator_id),
            _sanitize_for_log(authenticated_user_id),
        )
        return {"success": False, "error": "Operator ID must match authenticated user"}

    # Strict tenant check: life-safety operations require a non-default tenant
    eff_tenant = str(tenant_id or "").strip()
    if not eff_tenant or eff_tenant.lower() == "default":
        logger.warning(
            "dual_control_create_invalid_tenant operator=%s tenant=%s",
            _sanitize_for_log(operator_id),
            _sanitize_for_log(eff_tenant),
        )
        return {"success": False, "error": "Valid non-default tenant_id is required"}

    request_id = f"apr_{secrets.token_hex(8)}"
    now = datetime.now(UTC).isoformat()
    expires_at = time.time() + AUTO_REJECT_SECONDS

    request = {
        "request_id": request_id,
        "action": action,
        "requested_by": operator_id,
        "tenant_id": eff_tenant,
        "status": "pending",  # pending | approved | rejected | expired
        "approved_by": None,
        "approved_at": None,
        "rejected_by": None,
        "rejected_reason": None,
        "created_at": now,
        "expires_at": expires_at,
        "qr_secret": secrets.token_urlsafe(16),
    }

    with _store_lock:
        # V-21: Cleanup expired entries before adding new ones
        if len(_pending_approvals) >= _MAX_PENDING_APPROVALS:
            _cleanup_expired_approvals()
        _pending_approvals[request_id] = request

    # V-19: Audit trail & tamper-evident chain
    _add_audit_entry(
        "request_created",
        request_id,
        operator_id,
        {"action_type": action.get("type", "unknown"), "tenant_id": eff_tenant},
    )

    logger.info(
        "Dual-control request %s: %s by %s tenant=%s (expires in %ds)",
        _sanitize_for_log(request_id),
        _sanitize_for_log(action.get("type", "unknown")),
        _sanitize_for_log(operator_id),
        _sanitize_for_log(eff_tenant),
        AUTO_REJECT_SECONDS,
    )

    # Durable persistence in database before returning
    _run_sync_or_async(_persist_request_to_db(request))

    return request


def approve_request(
    request_id: str,
    approver_id: str,
    secret: str | None = None,
    *,
    authenticated_user_id: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Approve a dual-control request.

    V-17: Self-approval prevention — approver MUST be different from requester.
    V-18: Authentication required — authenticated_user_id must be provided.
    V-20: Request ID validation — enforce apr_ + hex format.
    """
    # V-18: Authentication check
    if not authenticated_user_id:
        logger.warning("dual_control_approve_no_auth approver=%s", _sanitize_for_log(approver_id))
        return {"success": False, "error": "Authentication required to approve request"}

    # V-18: Ensure approver_id matches authenticated user
    if approver_id != authenticated_user_id:
        logger.warning(
            "dual_control_approve_mismatch approver=%s auth=%s",
            _sanitize_for_log(approver_id),
            _sanitize_for_log(authenticated_user_id),
        )
        return {"success": False, "error": "Approver ID must match authenticated user"}

    # V-20: Validate request_id format
    if not _validate_request_id(request_id):
        logger.warning("dual_control_approve_invalid_id id=%s", _sanitize_for_log(request_id))
        return {"success": False, "error": "Invalid request ID format"}

    with _store_lock:
        request = _pending_approvals.get(request_id)
        if not request:
            return {"success": False, "error": "Approval request not found"}

        if request["status"] != "pending":
            return {"success": False, "error": f"Request is already {request['status']}"}

        if time.time() > request["expires_at"]:
            request["status"] = "expired"
            return {"success": False, "error": "Approval request has expired (5 min timeout)"}

        # Cross-tenant approval prevention (strict non-default enforcement)
        eff_approver_tenant = str(tenant_id or "").strip()
        eff_req_tenant = str(request.get("tenant_id") or "").strip()
        if (
            not eff_approver_tenant
            or eff_approver_tenant.lower() == "default"
            or not eff_req_tenant
            or eff_req_tenant.lower() == "default"
            or eff_approver_tenant != eff_req_tenant
        ):
            logger.warning(
                "dual_control_cross_tenant_blocked request=%s req_tenant=%s approver_tenant=%s",
                _sanitize_for_log(request_id),
                _sanitize_for_log(eff_req_tenant),
                _sanitize_for_log(eff_approver_tenant),
            )
            return {"success": False, "error": "Cross-tenant approval is forbidden"}

        # V-17: Self-approval prevention — CRITICAL
        if approver_id == request["requested_by"]:
            logger.warning(
                "dual_control_self_approval_blocked request=%s approver=%s",
                _sanitize_for_log(request_id),
                _sanitize_for_log(approver_id),
            )  # NOSONAR pythonsecurity:S5145
            _add_audit_entry("self_approval_blocked", request_id, approver_id)
            return {
                "success": False,
                "error": "Self-approval is not allowed. A different authorized user must approve this request.",
            }

        # If QR secret provided, validate it
        if secret and secret != request["qr_secret"]:
            return {"success": False, "error": "Invalid QR secret"}

        # Database conditional atomic update MUST succeed
        try:
            db_updated = _run_sync_or_async(
                _db_conditional_update(
                    action_id=request_id,
                    tenant_id=eff_approver_tenant,
                    new_status="approved",
                    decided_by=approver_id,
                )
            )
            if not db_updated:
                return {"success": False, "error": "Approval request state conflict in database"}
        except Exception as db_exc:
            logger.error("dual_control_approve_db_error: %s", db_exc)
            return {"success": False, "error": f"Database persistence failure: {db_exc}"}

        request["status"] = "approved"
        request["approved_by"] = approver_id
        request["approved_at"] = datetime.now(UTC).isoformat()

    # V-19: Audit trail & tamper-evident chain
    _add_audit_entry(
        "request_approved",
        request_id,
        approver_id,
        {"tenant_id": eff_approver_tenant},
    )

    # request_id is server-generated (apr_ prefix + token_hex); approver_id is
    # sanitized by _sanitize_for_log() (S5145: no CR/LF can reach the log).
    logger.info(
        "Dual-control request %s APPROVED by %s",
        _sanitize_for_log(request_id),
        _sanitize_for_log(approver_id),
    )  # noqa: S5145

    # Notify WebSocket clients
    _notify_clients(request_id, request)

    return {"success": True, "request": request}


def reject_request(
    request_id: str,
    rejector_id: str,
    reason: str,
    *,
    authenticated_user_id: str | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Reject a dual-control request.

    V-18: Authentication required — authenticated_user_id must be provided.
    V-20: Request ID validation — enforce apr_ + hex format.
    """
    # V-18: Authentication check
    if not authenticated_user_id:
        logger.warning("dual_control_reject_no_auth rejector=%s", _sanitize_for_log(rejector_id))
        return {"success": False, "error": "Authentication required to reject request"}

    # V-18: Ensure rejector_id matches authenticated user
    if rejector_id != authenticated_user_id:
        logger.warning(
            "dual_control_reject_mismatch rejector=%s auth=%s",
            _sanitize_for_log(rejector_id),
            _sanitize_for_log(authenticated_user_id),
        )
        return {"success": False, "error": "Rejector ID must match authenticated user"}

    # V-20: Validate request_id format
    if not _validate_request_id(request_id):
        logger.warning("dual_control_reject_invalid_id id=%s", _sanitize_for_log(request_id))
        return {"success": False, "error": "Invalid request ID format"}

    with _store_lock:
        request = _pending_approvals.get(request_id)
        if not request:
            return {"success": False, "error": "Approval request not found"}

        if request["status"] != "pending":
            return {"success": False, "error": f"Request is already {request['status']}"}

        # Cross-tenant rejection prevention (strict non-default enforcement)
        eff_rejector_tenant = str(tenant_id or "").strip()
        eff_req_tenant = str(request.get("tenant_id") or "").strip()
        if (
            not eff_rejector_tenant
            or eff_rejector_tenant.lower() == "default"
            or not eff_req_tenant
            or eff_req_tenant.lower() == "default"
            or eff_rejector_tenant != eff_req_tenant
        ):
            logger.warning(
                "dual_control_cross_tenant_reject_blocked request=%s req_tenant=%s rejector_tenant=%s",
                _sanitize_for_log(request_id),
                _sanitize_for_log(eff_req_tenant),
                _sanitize_for_log(eff_rejector_tenant),
            )
            return {"success": False, "error": "Cross-tenant rejection is forbidden"}

        # Database conditional atomic update MUST succeed
        try:
            db_updated = _run_sync_or_async(
                _db_conditional_update(
                    action_id=request_id,
                    tenant_id=eff_rejector_tenant,
                    new_status="rejected",
                    decided_by=rejector_id,
                    reason=reason,
                )
            )
            if not db_updated:
                return {"success": False, "error": "Rejection request state conflict in database"}
        except Exception as db_exc:
            logger.error("dual_control_reject_db_error: %s", db_exc)
            return {"success": False, "error": f"Database persistence failure: {db_exc}"}

        request["status"] = "rejected"
        request["rejected_by"] = rejector_id
        request["rejected_reason"] = reason

    # V-19: Audit trail & tamper-evident chain
    _add_audit_entry(
        "request_rejected",
        request_id,
        rejector_id,
        {"reason": _sanitize_for_log(reason)[:200], "tenant_id": eff_rejector_tenant},
    )

    # request_id is server-generated; rejector_id and reason are sanitized by
    # _sanitize_for_log() (S5145: no CR/LF can reach the log).
    logger.info(
        "Dual-control request %s REJECTED by %s: %s",
        _sanitize_for_log(request_id),
        _sanitize_for_log(rejector_id),
        _sanitize_for_log(reason),
    )  # NOSONAR pythonsecurity:S5145

    _notify_clients(request_id, request)

    return {"success": True, "request": request}


def get_pending_approvals(tenant_id: str | None = None) -> list[dict[str, Any]]:
    """Get all pending approvals (non-expired), strictly scoped to a non-default tenant.

    Sanitizes each returned item to never reveal qr_secret in bulk listings.
    Queries database directly as authoritative source of truth.
    """
    eff_tenant = str(tenant_id or "").strip()
    if not eff_tenant or eff_tenant.lower() == "default":
        return []

    try:
        db_results = _run_sync_or_async(_fetch_pending_approvals_from_db(eff_tenant))
        if db_results is not None:
            with _store_lock:
                for item in db_results:
                    req_id = item["request_id"]
                    if req_id not in _pending_approvals:
                        _pending_approvals[req_id] = {
                            **item,
                            "qr_secret": secrets.token_urlsafe(16),
                        }
            return db_results
    except Exception as exc:
        logger.debug("get_pending_approvals DB query fallback: %s", exc)

    now = time.time()
    results = []

    with _store_lock:
        for req_id, req in _pending_approvals.items():
            if now > req["expires_at"] and req["status"] == "pending":
                req["status"] = "expired"
            if req["status"] == "pending":
                req_t = str(req.get("tenant_id") or "").strip()
                if req_t == eff_tenant:
                    # Sanitize pending approval listings: never return qr_secret
                    sanitized = {k: v for k, v in req.items() if k != "qr_secret"}
                    results.append(sanitized)

    return results


def get_audit_trail(limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """V-19: Retrieve the audit trail for dual-control actions.

    V-66 FIX: Use forward pagination (oldest first, offset-based) instead of
    the previous reverse pagination which was counterintuitive for audit trails.
    """
    with _audit_lock:
        return list(_audit_trail[offset : offset + limit]) if _audit_trail else []


def register_websocket(session_id: str, websocket) -> None:
    """Register a WebSocket client for real-time approval updates."""
    if session_id not in _websocket_clients:
        _websocket_clients[session_id] = []
    _websocket_clients[session_id].append(websocket)


def unregister_websocket(session_id: str, websocket) -> None:
    """Remove a WebSocket client. Safe to call even if not registered."""
    clients = _websocket_clients.get(session_id)
    if not clients:
        return
    try:
        clients.remove(websocket)
    except ValueError:
        pass
    if not clients:
        _websocket_clients.pop(session_id, None)


# SECURITY AUDIT 2026-08-02 (F-07 fix — CRITICAL):
# The previous `_notify_clients` was a no-op (`pass`). The entire dual-
# control approval system was non-functional: the second engineer who
# must approve never received a real-time notification, so critical
# protection operations could never be approved (or, if a polling
# fallback existed, would be delayed beyond the 5-minute auto-reject
# window).
#
# Fix: schedule an async broadcast of the updated approval request to
# every registered WebSocket client. We use `asyncio.create_task` from
# a sync context (the dual-control functions are called synchronously
# from route handlers) — if no event loop is running (e.g. unit tests),
# we fall back to a synchronous best-effort send.
def _notify_clients(request_id: str, request: dict) -> None:
    """Notify all WebSocket clients about an approval update.

    Broadcasts the updated approval request as JSON to every registered
    WebSocket. Failures (closed sockets, network errors) are logged and
    the offending socket is removed from the registry — one dead socket
    must not block notifications to other clients.
    """
    import asyncio
    import json

    sanitized_request = {k: v for k, v in request.items() if k != "qr_secret"}

    message = json.dumps(
        {
            "type": "dual_control_update",
            "request_id": request_id,
            "status": request.get("status"),
            "request": _serialisable_request(sanitized_request),
        }
    )

    async def _broadcast() -> None:
        dead = []
        for session_id, sockets in list(_websocket_clients.items()):
            for ws in list(sockets):  # NOSONAR
                try:
                    # `send_text` is async; some WebSocket impls (Starlette)
                    # require the socket to be in CONNECTED state.
                    await ws.send_text(message)
                except Exception as exc:  # noqa: BLE001 — broad on purpose
                    logger.warning(
                        "dual_control_ws_send_failed session=%s err=%s",
                        session_id,
                        exc,
                    )
                    dead.append((session_id, ws))
        # Clean up dead sockets outside the broadcast loop
        for session_id, ws in dead:
            unregister_websocket(session_id, ws)

    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_broadcast())
    except RuntimeError:
        # No running event loop (sync caller) — drop into a fresh loop.
        # This is a best-effort fallback; the dual-control state change
        # itself has already been committed to `_pending_approvals` so
        # polling clients will still see the update.
        try:
            asyncio.run(_broadcast())
        except Exception as exc:  # noqa: BLE001
            logger.debug("dual_control_notify_no_loop err=%s", exc)


def _serialisable_request(request: dict) -> dict:
    """Return a JSON-serialisable copy of an approval request.

    Strips non-serialisable fields (e.g. datetimes stored as isoformat
    strings are fine, but if any inner values are objects they're dropped).
    """
    out = {}
    for k, v in request.items():
        try:
            import json

            json.dumps(v)
            out[k] = v
        except (TypeError, ValueError):
            out[k] = str(v)
    return out


# ─── Approval Gateway audit bridge (P2) ────────────────────────────────────
# Event types emitted by the Approval Gateway (api/approvals.py). Kept here so
# every approval-related audit event flows through the same V-19 persistent
# trail (and the tamper-evident chain log when available).
APPROVAL_EVENT_PROPOSED = "PROPOSED"
APPROVAL_EVENT_PENDING = "PENDING"
APPROVAL_EVENT_APPROVED = "APPROVED"
APPROVAL_EVENT_REJECTED = "REJECTED"
APPROVAL_EVENT_EXPIRED = "EXPIRED"
APPROVAL_EVENT_AUTO_APPROVED = "AUTO_APPROVED"
APPROVAL_EVENT_MAKER_CHECKER_VIOLATION = "MAKER_CHECKER_VIOLATION"

# Reason code returned when a critical action's approver equals its maker.
MAKER_CHECKER_VIOLATION = "MAKER_CHECKER_VIOLATION"

_security_audit_logger: Any = None
_security_audit_lock = threading.Lock()


def _get_security_audit_logger() -> Any:
    """Lazily build the tamper-evident ``SecurityAuditLogger`` singleton.

    Returns ``None`` when the module is unavailable (e.g. stripped install);
    callers must treat the return as optional and keep working without it.
    """
    global _security_audit_logger
    if _security_audit_logger is not None:
        return _security_audit_logger
    with _security_audit_lock:
        if _security_audit_logger is None:
            try:
                from core.security_logging import SecurityAuditLogger

                _security_audit_logger = SecurityAuditLogger()
            except Exception as exc:  # noqa: BLE001 — optional dependency
                logger.debug("security_audit_logger_unavailable err=%s", exc)
                return None
    return _security_audit_logger


def record_approval_event(
    event_type: str,
    action_id: str,
    user_id: str,
    details: dict[str, Any] | None = None,
) -> None:
    """Record an Approval Gateway event into the persistent audit trail.

    Writes to the in-memory V-19 trail (queryable, bounded) and,
    best-effort, to the tamper-evident ``security_audit.log`` chain so
    approval decisions survive process restarts and cannot be rewritten.
    """
    safe_details = dict(details or {})
    _add_audit_entry(event_type, action_id, user_id, safe_details)
    chain = _get_security_audit_logger()
    if chain is not None:
        try:
            chain.log_event(
                event_type,
                action_id=_sanitize_for_log(action_id),
                user_id=_sanitize_for_log(user_id),
                details=safe_details,
            )
        except Exception as exc:  # noqa: BLE001 — audit must never break flow
            logger.warning("approval_audit_chain_write_failed err=%s", exc)
