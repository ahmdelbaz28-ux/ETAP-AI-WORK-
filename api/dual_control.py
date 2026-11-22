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


def _ensure_utc(dt: datetime | None) -> datetime | None:
    """Ensure datetime is timezone-aware and set to UTC (handles SQLite naive datetimes)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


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
        """Clear in-memory cache only. Does NOT delete records from PostgreSQL database."""
        super().clear()


# In-memory store for pending approvals (serves as temporary read cache; DB is authoritative)
_pending_approvals: dict[str, dict[str, Any]] = _ApprovalsStore()
_websocket_clients: dict[str, list] = {}  # session_id -> [websocket connections]

AUTO_REJECT_SECONDS = 300  # 5 minutes
_MAX_PENDING_APPROVALS = 1000  # V-21: Bound the store size


def _validate_request_id(request_id: str) -> bool:
    """V-20: Validate that request_id matches the expected format (apr_ + 16 hex chars)."""
    return bool(_REQUEST_ID_PATTERN.match(request_id))


async def _db_record_audit_event_in_session(
    session: Any,
    request_id: str,
    tenant_id: str | None,
    event_type: str,
    actor_user_id: str,
    actor_role: str | None = None,
    details: dict[str, Any] | None = None,
) -> Any:
    """Record a cryptographically chained audit event to DualControlAuditEvent inside an existing SQLAlchemy session."""
    import hashlib
    import json

    from sqlalchemy import select

    from api.approvals import DualControlAuditEvent

    try:
        stmt = (
            select(DualControlAuditEvent.event_hash)
            .order_by(DualControlAuditEvent.timestamp.desc())
            .limit(1)
        )
        last_hash = (await session.execute(stmt)).scalar_one_or_none() or ("0" * 64)
    except Exception:
        last_hash = "0" * 64

    evt_id = f"evt_{secrets.token_hex(16)}"
    now_dt = datetime.now(UTC)
    details_dict = details or {}
    details_json = json.dumps(details_dict, sort_keys=True)

    payload = f"{evt_id}|{request_id}|{tenant_id or ''}|{event_type}|{actor_user_id}|{last_hash}|{details_json}"
    evt_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()

    try:
        audit_entry = DualControlAuditEvent(
            event_id=evt_id,
            request_id=request_id,
            tenant_id=tenant_id,
            event_type=event_type,
            actor_user_id=actor_user_id,
            actor_role=actor_role or "engineer",
            timestamp=now_dt,
            previous_hash=last_hash,
            event_hash=evt_hash,
            details=details_dict,
        )
        session.add(audit_entry)
    except Exception as exc:
        logger.error("Failed to construct or stage DualControlAuditEvent: %s", exc)
        raise

    memory_entry = {
        "event_id": evt_id,
        "timestamp": now_dt.isoformat(),
        "event_type": event_type,
        "request_id": request_id,
        "tenant_id": tenant_id,
        "user_id": _sanitize_for_log(actor_user_id),
        "actor_role": actor_role or "engineer",
        "previous_hash": last_hash,
        "event_hash": evt_hash,
        "details": details_dict,
    }
    with _audit_lock:
        _audit_trail.append(memory_entry)
        if len(_audit_trail) > _AUDIT_TRAIL_MAX:
            _audit_trail[:] = _audit_trail[-_AUDIT_TRAIL_MAX // 2 :]

    logger.info(
        "audit_trail event=%s request=%s user=%s hash=%s",
        _sanitize_for_log(event_type),
        _sanitize_for_log(request_id),
        _sanitize_for_log(actor_user_id),
        evt_hash[:8],
    )

    chain = _get_security_audit_logger()
    if chain is not None:
        try:
            chain.log_event(
                event_type,
                action_id=_sanitize_for_log(request_id),
                user_id=_sanitize_for_log(actor_user_id),
                details=details_dict,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("dual_control_audit_chain_failed: %s", exc)

    return audit_entry


def _add_audit_entry(
    event_type: str,
    request_id: str,
    user_id: str,
    details: dict[str, Any] | None = None,
    tenant_id: str | None = None,
    actor_role: str | None = None,
) -> None:
    """V-19: Add an entry to the persistent audit trail in database and tamper-evident chain."""
    eff_tenant = tenant_id or (details or {}).get("tenant_id")
    async def _do_persist():
        from api.database import get_db_context
        async with get_db_context() as session:
            await _db_record_audit_event_in_session(
                session=session,
                request_id=request_id,
                tenant_id=eff_tenant,
                event_type=event_type,
                actor_user_id=user_id,
                actor_role=actor_role or "engineer",
                details=details or {},
            )
            await session.commit()
    try:
        _run_sync_or_async(_do_persist())
    except Exception as exc:
        logger.warning("dual_control_audit_db_persist_failed: %s", exc)
        entry = {
            "timestamp": datetime.now(UTC).isoformat(),
            "event_type": event_type,
            "request_id": request_id,
            "user_id": _sanitize_for_log(user_id),
            "details": details or {},
        }
        with _audit_lock:
            _audit_trail.append(entry)


async def _db_create_approval_request(request: dict[str, Any]) -> None:
    """Durably persist dual-control request to PendingAction and record audit event in PostgreSQL."""
    import hashlib
    import json

    from api.approvals import PendingAction
    from api.database import get_db_context

    action_id = request.get("request_id")
    if not action_id:
        raise ValueError("request_id is required")

    action_dict = request.get("action") or {}
    args_payload = {
        "action": action_dict,
        "qr_secret": request.get("qr_secret"),
        "rejected_reason": None,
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

    eff_tenant = request.get("tenant_id")
    operator_id = str(request.get("requested_by", "unknown"))

    async with get_db_context() as session:
        new_pa = PendingAction(
            id=action_id,
            tenant_id=eff_tenant,
            session_id=f"dual-control-{action_id}",
            tool=str(action_dict.get("type", "life_safety_dual_control")),
            args_hash=args_hash,
            risk_class="CRITICAL",
            status="pending",
            expires_at=exp_dt,
            created_at=created_dt,
            resolved_at=None,
            requested_by_user_id=operator_id,
            requested_by_role="engineer",
            decided_by_user_id=None,
            decided_by_role=None,
            args=args_payload,
        )
        session.add(new_pa)
        await _db_record_audit_event_in_session(
            session=session,
            request_id=action_id,
            tenant_id=eff_tenant,
            event_type="request_created",
            actor_user_id=operator_id,
            actor_role="engineer",
            details={"action_type": action_dict.get("type", "unknown"), "tenant_id": eff_tenant},
        )
        await session.commit()


async def _persist_request_to_db(request: dict[str, Any]) -> None:
    """Backward compatibility wrapper around _db_create_approval_request."""
    await _db_create_approval_request(request)


async def _db_approve_request(
    request_id: str,
    approver_id: str,
    tenant_id: str,
    secret: str | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Execute approval directly in DB with row lock, atomic update, and audit recording."""
    from sqlalchemy import select, update

    from api.approvals import PendingAction
    from api.database import get_db_context

    async with get_db_context() as session:
        stmt = select(PendingAction).where(PendingAction.id == request_id).with_for_update()
        res = await session.execute(stmt)
        pa = res.scalar_one_or_none()
        if not pa:
            return False, "Approval request not found", None

        req_tenant = str(pa.tenant_id or "").strip()
        if not req_tenant or req_tenant.lower() == "default" or req_tenant != tenant_id:
            await _db_record_audit_event_in_session(
                session=session,
                request_id=request_id,
                tenant_id=req_tenant or tenant_id,
                event_type="cross_tenant_approval_blocked",
                actor_user_id=approver_id,
                actor_role="checker",
                details={"target_tenant": req_tenant, "attempted_tenant": tenant_id},
            )
            await session.commit()
            return False, "Cross-tenant approval is forbidden", None

        if pa.status != "pending":
            return False, f"Request is already {pa.status}", None

        now_dt = datetime.now(UTC)
        pa_exp = _ensure_utc(pa.expires_at)
        if pa_exp and now_dt > pa_exp:
            pa.status = "expired"
            pa.resolved_at = now_dt
            await _db_record_audit_event_in_session(
                session=session,
                request_id=request_id,
                tenant_id=req_tenant,
                event_type="request_expired",
                actor_user_id=pa.requested_by_user_id,
                actor_role="engineer",
                details={"reason": "Expired at approval attempt"},
            )
            await session.commit()
            return False, "Approval request has expired (5 min timeout)", None

        if approver_id == pa.requested_by_user_id:
            await _db_record_audit_event_in_session(
                session=session,
                request_id=request_id,
                tenant_id=req_tenant,
                event_type="self_approval_blocked",
                actor_user_id=approver_id,
                actor_role="checker",
                details={"requested_by": pa.requested_by_user_id},
            )
            await session.commit()
            return (
                False,
                "Self-approval is not allowed. A different authorized user must approve this request.",
                None,
            )

        args_payload = dict(pa.args or {})
        if secret and secret != args_payload.get("qr_secret"):
            return False, "Invalid QR secret", None

        resolved_dt = datetime.now(UTC)
        update_stmt = (
            update(PendingAction)
            .where(
                PendingAction.id == request_id,
                PendingAction.status == "pending",
                PendingAction.tenant_id == tenant_id,
            )
            .values(
                status="approved",
                decided_by_user_id=approver_id,
                decided_by_role="checker",
                resolved_at=resolved_dt,
            )
        )
        update_res = await session.execute(update_stmt)
        if update_res.rowcount == 0:
            return False, "Approval request state conflict in database", None

        await _db_record_audit_event_in_session(
            session=session,
            request_id=request_id,
            tenant_id=tenant_id,
            event_type="request_approved",
            actor_user_id=approver_id,
            actor_role="checker",
            details={"tenant_id": tenant_id},
        )
        await session.commit()

        action_dict = args_payload.get("action") or {}
        pa_created = _ensure_utc(pa.created_at)
        pa_expires = _ensure_utc(pa.expires_at)
        updated_dict = {
            "request_id": request_id,
            "action": action_dict,
            "requested_by": pa.requested_by_user_id,
            "tenant_id": tenant_id,
            "status": "approved",
            "approved_by": approver_id,
            "approved_at": resolved_dt.isoformat(),
            "rejected_by": None,
            "rejected_reason": None,
            "created_at": pa_created.isoformat() if pa_created else now_dt.isoformat(),
            "expires_at": pa_expires.timestamp() if pa_expires else time.time() + AUTO_REJECT_SECONDS,
            "qr_secret": args_payload.get("qr_secret"),
        }
        return True, None, updated_dict


async def _db_reject_request(
    request_id: str,
    rejector_id: str,
    tenant_id: str,
    reason: str,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Execute rejection directly in DB with row lock, atomic update, and audit recording."""
    from sqlalchemy import select, update

    from api.approvals import PendingAction
    from api.database import get_db_context

    async with get_db_context() as session:
        stmt = select(PendingAction).where(PendingAction.id == request_id).with_for_update()
        res = await session.execute(stmt)
        pa = res.scalar_one_or_none()
        if not pa:
            return False, "Approval request not found", None

        req_tenant = str(pa.tenant_id or "").strip()
        if not req_tenant or req_tenant.lower() == "default" or req_tenant != tenant_id:
            await _db_record_audit_event_in_session(
                session=session,
                request_id=request_id,
                tenant_id=req_tenant or tenant_id,
                event_type="cross_tenant_rejection_blocked",
                actor_user_id=rejector_id,
                actor_role="checker",
                details={"target_tenant": req_tenant, "attempted_tenant": tenant_id},
            )
            await session.commit()
            return False, "Cross-tenant rejection is forbidden", None

        if pa.status != "pending":
            return False, f"Request is already {pa.status}", None

        resolved_dt = datetime.now(UTC)
        args_payload = dict(pa.args or {})
        args_payload["rejected_reason"] = reason

        update_stmt = (
            update(PendingAction)
            .where(
                PendingAction.id == request_id,
                PendingAction.status == "pending",
                PendingAction.tenant_id == tenant_id,
            )
            .values(
                status="rejected",
                decided_by_user_id=rejector_id,
                decided_by_role="checker",
                resolved_at=resolved_dt,
                args=args_payload,
            )
        )
        update_res = await session.execute(update_stmt)
        if update_res.rowcount == 0:
            return False, "Rejection request state conflict in database", None

        await _db_record_audit_event_in_session(
            session=session,
            request_id=request_id,
            tenant_id=tenant_id,
            event_type="request_rejected",
            actor_user_id=rejector_id,
            actor_role="checker",
            details={"reason": _sanitize_for_log(reason)[:200], "tenant_id": tenant_id},
        )
        await session.commit()

        now_dt = datetime.now(UTC)
        action_dict = args_payload.get("action") or {}
        pa_created = _ensure_utc(pa.created_at)
        pa_expires = _ensure_utc(pa.expires_at)
        updated_dict = {
            "request_id": request_id,
            "action": action_dict,
            "requested_by": pa.requested_by_user_id,
            "tenant_id": tenant_id,
            "status": "rejected",
            "approved_by": None,
            "approved_at": None,
            "rejected_by": rejector_id,
            "rejected_reason": reason,
            "created_at": pa_created.isoformat() if pa_created else now_dt.isoformat(),
            "expires_at": pa_expires.timestamp() if pa_expires else time.time() + AUTO_REJECT_SECONDS,
            "qr_secret": args_payload.get("qr_secret"),
        }
        return True, None, updated_dict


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
            r_created = _ensure_utc(r.created_at)
            r_expires = _ensure_utc(r.expires_at)
            r_resolved = _ensure_utc(r.resolved_at)
            out.append(
                {
                    "request_id": r.id,
                    "action": action_dict,
                    "requested_by": r.requested_by_user_id,
                    "tenant_id": r.tenant_id,
                    "status": r.status,
                    "approved_by": r.decided_by_user_id if r.status == "approved" else None,
                    "approved_at": r_resolved.isoformat() if (r.status == "approved" and r_resolved) else None,
                    "rejected_by": r.decided_by_user_id if r.status == "rejected" else None,
                    "rejected_reason": args_payload.get("rejected_reason"),
                    "created_at": r_created.isoformat() if r_created else now_dt.isoformat(),
                    "expires_at": r_expires.timestamp() if r_expires else time.time() + AUTO_REJECT_SECONDS,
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
        logger.error("get_approval_request_qr DB error: %s", exc)
        return {"success": False, "status_code": 503, "error": f"Database unavailable: {exc}"}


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
    P0 Database-First: Persists directly to PostgreSQL before touching memory cache.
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

    # P0: Persist to database FIRST. If DB fails, abort without updating cache.
    try:
        _run_sync_or_async(_db_create_approval_request(request))
    except Exception as exc:
        logger.error("dual_control_create_db_error: %s", exc)
        return {"success": False, "status_code": 503, "error": f"Database persistence failure: {exc}"}

    # Only update memory read-cache after DB commit succeeds
    with _store_lock:
        if len(_pending_approvals) >= _MAX_PENDING_APPROVALS:
            _cleanup_expired_approvals()
        _pending_approvals[request_id] = request

    logger.info(
        "Dual-control request %s: %s by %s tenant=%s (expires in %ds)",
        _sanitize_for_log(request_id),
        _sanitize_for_log(action.get("type", "unknown")),
        _sanitize_for_log(operator_id),
        _sanitize_for_log(eff_tenant),
        AUTO_REJECT_SECONDS,
    )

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
    P0 Database-First: Atomic row-level lock and conditional update in PostgreSQL.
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

    eff_approver_tenant = str(tenant_id or "").strip()
    if not eff_approver_tenant or eff_approver_tenant.lower() == "default":
        return {"success": False, "error": "Valid non-default tenant_id is required"}

    # P0: Database-first atomic approval with row lock
    try:
        success, error_msg, updated_req = _run_sync_or_async(
            _db_approve_request(
                request_id=request_id,
                approver_id=approver_id,
                tenant_id=eff_approver_tenant,
                secret=secret,
            )
        )
        if not success:
            return {"success": False, "error": error_msg or "Approval failed"}
    except Exception as db_exc:
        logger.error("dual_control_approve_db_error: %s", db_exc)
        return {"success": False, "status_code": 503, "error": f"Database persistence failure: {db_exc}"}

    # Update cache and broadcast WebSocket notification after DB commit
    with _store_lock:
        _pending_approvals[request_id] = updated_req

    logger.info(
        "Dual-control request %s APPROVED by %s",
        _sanitize_for_log(request_id),
        _sanitize_for_log(approver_id),
    )

    _notify_clients(request_id, updated_req)

    return {"success": True, "request": updated_req}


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
    P0 Database-First: Atomic row-level lock and conditional update in PostgreSQL.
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

    eff_rejector_tenant = str(tenant_id or "").strip()
    if not eff_rejector_tenant or eff_rejector_tenant.lower() == "default":
        return {"success": False, "error": "Valid non-default tenant_id is required"}

    # P0: Database-first atomic rejection with row lock
    try:
        success, error_msg, updated_req = _run_sync_or_async(
            _db_reject_request(
                request_id=request_id,
                rejector_id=rejector_id,
                tenant_id=eff_rejector_tenant,
                reason=reason,
            )
        )
        if not success:
            return {"success": False, "error": error_msg or "Rejection failed"}
    except Exception as db_exc:
        logger.error("dual_control_reject_db_error: %s", db_exc)
        return {"success": False, "status_code": 503, "error": f"Database persistence failure: {db_exc}"}

    # Update cache and broadcast WebSocket notification after DB commit
    with _store_lock:
        _pending_approvals[request_id] = updated_req

    logger.info(
        "Dual-control request %s REJECTED by %s: %s",
        _sanitize_for_log(request_id),
        _sanitize_for_log(rejector_id),
        _sanitize_for_log(reason),
    )

    _notify_clients(request_id, updated_req)

    return {"success": True, "request": updated_req}


def get_pending_approvals(tenant_id: str | None = None) -> list[dict[str, Any]]:
    """Get all pending approvals (non-expired), strictly scoped to a non-default tenant.

    Sanitizes each returned item to never reveal qr_secret in bulk listings.
    Queries database directly as authoritative source of truth (fails closed if DB is unavailable).
    """
    eff_tenant = str(tenant_id or "").strip()
    if not eff_tenant or eff_tenant.lower() == "default":
        return []

    # Database is single source of truth - no fallback to stale memory cache
    db_results = _run_sync_or_async(_fetch_pending_approvals_from_db(eff_tenant))
    with _store_lock:
        for item in db_results:
            req_id = item["request_id"]
            if req_id not in _pending_approvals:
                _pending_approvals[req_id] = {
                    **item,
                    "qr_secret": secrets.token_urlsafe(16),
                }
    return db_results


async def _fetch_audit_trail_from_db(limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """Query persistent database for dual-control audit events."""
    from sqlalchemy import select

    from api.approvals import DualControlAuditEvent
    from api.database import get_db_context

    async with get_db_context() as session:
        stmt = (
            select(DualControlAuditEvent)
            .order_by(DualControlAuditEvent.timestamp.asc())
            .offset(offset)
            .limit(limit)
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [
            {
                "event_id": r.event_id,
                "timestamp": _ensure_utc(r.timestamp).isoformat() if r.timestamp else None,
                "event_type": r.event_type,
                "request_id": r.request_id,
                "tenant_id": r.tenant_id,
                "user_id": _sanitize_for_log(r.actor_user_id),
                "actor_role": r.actor_role,
                "previous_hash": r.previous_hash,
                "event_hash": r.event_hash,
                "details": r.details or {},
            }
            for r in rows
        ]


def get_audit_trail(limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """V-19: Retrieve the audit trail for dual-control actions directly from persistent database."""
    try:
        return _run_sync_or_async(_fetch_audit_trail_from_db(limit=limit, offset=offset))
    except Exception as exc:
        logger.error("get_audit_trail DB error: %s", exc)
        raise RuntimeError(f"Database unavailable for audit trail: {exc}") from exc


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
