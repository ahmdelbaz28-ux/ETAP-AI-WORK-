"""api/session_ownership.py — Unified authority for session ownership and auto-approval.

Provides a single in-process seam for managing session ownership and auto-approval toggles.
Enforces first-claim invariants, role gates, admin overrides, and fail-closed security.

Security audit 2026-12 (HIGH): the auto-approval flag used to be keyed by the
bare ``session_id``. Any engineer who learned another user's session id could
flip that session's auto-approval and drive destructive CUA actions with zero
human approval. The flag is now bound to ``(tenant_id, owner_user_id,
session_id)`` at set time, and ``is_auto_approve`` fails closed unless the
caller proves the matching owner (user path) or at least the matching tenant
(service path).
"""

import threading
from dataclasses import dataclass
from typing import Dict, Optional, Set, Tuple

ALLOWED_ROLES: Set[str] = {"admin", "lead_engineer", "senior_engineer", "engineer"}
DISALLOWED_ROLES: Set[str] = {"viewer", "guest", "readonly"}
_MSG_SESSION_ID_EMPTY = "Session ID cannot be empty."
_MSG_USER_ID_EMPTY = "User ID cannot be empty."


@dataclass(frozen=True)
class Actor:
    """Representation of an acting principal in the session ownership domain.

    Attributes:
        user_id: Unique identifier for the user.
        role: Security role assigned to the user.
        is_admin: Whether the user possesses administrative privileges.
        tenant_id: Optional tenant identifier for multi-tenant isolation.
    """

    user_id: str
    role: str
    is_admin: bool
    tenant_id: str = ""


class OwnershipDenied(Exception):
    """Raised when session ownership verification or mutation is rejected."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


# Redis adapter note (updated for F-544594c897): the first-claim ownership
# store is mirrored into the shared Redis client (api/redis_client.py) when
# Redis is configured, so all API replicas enforce the SAME per-session
# access control. The in-process dict below remains the authoritative
# fallback and cache when Redis is unavailable — in that mode ownership is
# process-local and multi-replica deployments would scope access per replica
# (documented limitation). Same seam, same caller contracts.

_lock = threading.Lock()
_owners: Dict[Tuple[str, str], str] = {}
# Auto-approval flags keyed by (tenant_id, owner_user_id, session_id).
# SECURITY (audit 2026-12 HIGH): flags MUST NOT be keyed by bare session_id —
# that allowed any engineer to toggle another user's auto-approval.
_flags: Dict[Tuple[str, str, str], bool] = {}

# F-544594c897: shared-store TTL. Ownership claims and auto-approval flags are
# leases: they expire after this window and are refreshed on access.
_OWNERSHIP_TTL_SECONDS = 86400


def _flag_key(tid: str, uid: str, sid: str) -> Tuple[str, str, str]:
    """Normalise a flag key from its three binding components."""
    return (str(tid or "").strip(), str(uid or "").strip(), str(sid or "").strip())


def _check_role(role: str) -> None:
    clean_role = str(role or "").strip()
    if clean_role in DISALLOWED_ROLES or (clean_role and clean_role not in ALLOWED_ROLES):
        raise OwnershipDenied(
            "INSUFFICIENT_ROLE",
            "Only engineering and admin roles can toggle session auto-approval.",
        )


def set_auto_approve(session_id: str, actor: Actor, enabled: bool) -> bool:
    """Enable or disable auto-approval for a session.

    Args:
        session_id: Session identifier.
        actor: Principal requesting the mutation.
        enabled: Target toggle state.

    Returns:
        True if the toggle was successfully set.

    Raises:
        OwnershipDenied: If principal is invalid, role is insufficient, or caller
            is not the session owner.
    """
    if not session_id or not str(session_id).strip():
        raise OwnershipDenied("INVALID_PRINCIPAL", _MSG_SESSION_ID_EMPTY)
    if not actor.user_id or not str(actor.user_id).strip():
        raise OwnershipDenied("INVALID_PRINCIPAL", _MSG_USER_ID_EMPTY)

    _check_role(actor.role)

    sid = str(session_id).strip()
    uid = str(actor.user_id).strip()
    tid = str(getattr(actor, "tenant_id", "") or "").strip()
    key = (tid, sid)

    if actor.is_admin:
        # Admin bypasses ownership, but the flag is still bound to the session
        # owner when one is known so it cannot be read across owners.
        with _lock:
            _flags[_flag_key(tid, _lookup_owner_locked(tid, sid) or "", sid)] = bool(enabled)
        return True

    with _lock:
        existing = _owners.get(key)
        if existing is None and not tid:
            for (_, s), owner in _owners.items():
                if s == sid:
                    existing = owner
                    break

        if existing is None:
            # First claim wins
            _owners[key] = uid
        elif existing != uid:
            raise OwnershipDenied(
                "FORBIDDEN",
                "Cannot modify another user's session auto-approval.",
            )

        # Bind the flag to (tenant, owner, session) — not the bare session id.
        _flags[_flag_key(tid, uid, sid)] = bool(enabled)
        return True


def _lookup_owner_locked(tid: str, sid: str) -> Optional[str]:
    """Return the owner for (tid, sid) — caller must hold _lock."""
    if (tid, sid) in _owners:
        return _owners[(tid, sid)]
    if ("", sid) in _owners:
        return _owners[("", sid)]
    for (t, s), owner in _owners.items():
        if s == sid and (not t or not tid or t == tid):
            return owner
    return None


def is_auto_approve(
    session_id: str, tenant_id: str = "", user_id: str = ""
) -> bool:
    """Hot read for the session auto-approval toggle. Never claims, never raises.

    SECURITY (audit 2026-12 HIGH): fail-closed binding. The flag can only be
    honoured when the caller is bound to it:

    * ``user_id`` provided (user-authenticated path): a flag entry owned by
      that exact user (and, when both are known, the same tenant) must exist.
    * only ``tenant_id`` provided (service path, e.g. CUA executor): a flag
      entry within that tenant (or unscoped) must exist.
    * no context at all: **False** — a bare session id never grants
      auto-approval.

    Args:
        session_id: Session identifier.
        tenant_id: Caller tenant scope ("" when unknown).
        user_id: Caller user id ("" when the caller is a service principal).

    Returns:
        True only if a bound flag authorises this caller; otherwise False.
    """
    try:
        if not session_id or not isinstance(session_id, str):
            return False
        sid = session_id.strip()
        if not sid:
            return False
        tid = str(tenant_id or "").strip()
        uid = str(user_id or "").strip()
        with _lock:
            entries = []
            for key, value in _flags.items():
                if not isinstance(key, tuple) or len(key) != 3:
                    continue  # ignore legacy/malformed keys (fail closed)
                t, u, s = key
                if s != sid:
                    continue
                entries.append((t, u, bool(value)))
        if not entries:
            return False
        if uid:
            # Owner-bound read: the flag must belong to this exact user.
            for t, u, v in entries:
                if u == uid and (not t or not tid or t == tid):
                    return v
            return False  # owner mismatch — fail closed
        if tid:
            # Tenant-scoped service read (no user identity available).
            return any(v for t, _u, v in entries if not t or t == tid)
        return False  # no caller context — fail closed
    except Exception:
        return False


def admin_set(session_id: str, actor: Actor, enabled: bool, *, reason: str) -> bool:
    """Admin override to set session auto-approval with an audit reason.

    Args:
        session_id: Session identifier.
        actor: Admin principal requesting the override.
        enabled: Target toggle state.
        reason: Mandatory justification for the administrative override.

    Returns:
        True if the override was successfully applied.

    Raises:
        OwnershipDenied: If actor lacks admin role, principals are empty, or reason is empty.
    """
    if not actor.is_admin or str(actor.role).strip() != "admin":
        raise OwnershipDenied(
            "INSUFFICIENT_ROLE",
            "Admin privileges required for admin_set.",
        )
    if not reason or not str(reason).strip():
        raise OwnershipDenied(
            "INVALID_PRINCIPAL",
            "Admin override requires a non-empty reason.",
        )
    if not session_id or not str(session_id).strip():
        raise OwnershipDenied("INVALID_PRINCIPAL", _MSG_SESSION_ID_EMPTY)
    if not actor.user_id or not str(actor.user_id).strip():
        raise OwnershipDenied("INVALID_PRINCIPAL", _MSG_USER_ID_EMPTY)

    sid = str(session_id).strip()
    with _lock:
        # Bind the admin override to the session owner when one is known.
        tid = str(getattr(actor, "tenant_id", "") or "").strip()
        owner = _lookup_owner_locked(tid, sid) or ""
        _flags[_flag_key(tid, owner, sid)] = bool(enabled)
    return True


def get_owner(session_id: str, tenant_id: str = "") -> Optional[str]:
    """Retrieve the owner user_id for session_id, or None if unclaimed."""
    if not session_id or not str(session_id).strip():
        return None
    sid = str(session_id).strip()
    tid = str(tenant_id or "").strip()
    with _lock:
        if tid and (tid, sid) in _owners:
            return _owners[(tid, sid)]
        if ("", sid) in _owners:
            return _owners[("", sid)]
        for (_, s), owner in _owners.items():
            if s == sid:
                return owner
        return None


def verify_ownership(
    session_id: str,
    user_id: str,
    is_admin: bool = False,
    tenant_id: str = "",
) -> bool:
    """Verify or claim initial ownership of session_id by user_id.

    Raises OwnershipDenied on conflict, empty principals, or forbidden access.
    """
    if not session_id or not str(session_id).strip():
        raise OwnershipDenied("INVALID_PRINCIPAL", _MSG_SESSION_ID_EMPTY)
    if not user_id or not str(user_id).strip():
        raise OwnershipDenied("INVALID_PRINCIPAL", _MSG_USER_ID_EMPTY)

    if is_admin:
        return True

    sid = str(session_id).strip()
    uid = str(user_id).strip()
    tid = str(tenant_id or "").strip()
    key = (tid, sid)

    with _lock:
        existing = _owners.get(key)
        if existing is None and not tid:
            for (_, s), owner in _owners.items():
                if s == sid:
                    existing = owner
                    break

        if existing is None:
            _owners[key] = uid
            return True

        if existing != uid:
            raise OwnershipDenied("FORBIDDEN", "Cannot access another user's session.")

        return True


def reset_session_ownership() -> None:
    """Clear all session ownership and auto-approve registries (for testing)."""
    with _lock:
        _owners.clear()
        _flags.clear()


# ---------------------------------------------------------------------------
# Shared (cross-replica) store — F-544594c897
# ---------------------------------------------------------------------------


async def _shared_redis_client():
    """Return the shared async Redis client, or None when unavailable."""
    try:
        from api.redis_client import get_redis

        return await get_redis()
    except Exception:  # noqa: BLE001 — Redis problems must never break auth
        return None


def _ownership_redis_key(tid: str, sid: str) -> str:
    return f"sessown:{tid or '_'}:{sid}"


def _flag_redis_key(tid: str, uid: str, sid: str) -> str:
    return f"sessflag:{tid or '_'}:{uid or '_'}:{sid}"


async def verify_ownership_shared(
    session_id: str,
    user_id: str,
    is_admin: bool = False,
    tenant_id: str = "",
) -> bool:
    """Verify or first-claim session ownership with a SHARED backing store.

    F-544594c897 (distributed-state-inconsistency, HIGH): the API ships with
    multiple replicas; a process-local first-claim map lets a user claim (and
    then access) the same session id on a different replica. When Redis is
    configured the first-claim decision is made atomically via ``SET NX``
    (with a TTL lease) so every replica sees the same owner; the in-process
    dict is mirrored as cache/fallback. With Redis unavailable this degrades
    to the single-replica in-process behaviour (documented limitation).

    Returns ``True`` when the caller owns or successfully claims the session;
    ``False`` on conflict. Raises :class:`OwnershipDenied` on invalid
    principals (same contract as :func:`verify_ownership`).
    """
    if not session_id or not str(session_id).strip():
        raise OwnershipDenied("INVALID_PRINCIPAL", _MSG_SESSION_ID_EMPTY)
    if not user_id or not str(user_id).strip():
        raise OwnershipDenied("INVALID_PRINCIPAL", _MSG_USER_ID_EMPTY)

    sid = str(session_id).strip()
    uid = str(user_id).strip()
    tid = str(tenant_id or "").strip()

    if is_admin:
        # Admin bypasses ownership; record the claim locally for consistency.
        verify_ownership(sid, uid, is_admin=True, tenant_id=tid)
        return True

    async def _fallback_in_process() -> bool:
        try:
            return bool(verify_ownership(sid, uid, tenant_id=tid))
        except OwnershipDenied:
            return False

    def _mirror_local() -> None:
        with _lock:
            if (tid, sid) not in _owners:
                _owners[(tid, sid)] = uid

    client = await _shared_redis_client()
    if client is None:
        return await _fallback_in_process()

    try:
        claimed = await client.set(
            _ownership_redis_key(tid, sid), uid, nx=True, ex=_OWNERSHIP_TTL_SECONDS
        )
        if claimed:
            _mirror_local()
            return True
        existing = await client.get(_ownership_redis_key(tid, sid))
        with _lock:
            local_owner = _lookup_owner_locked(tid, sid)
        if existing == uid or local_owner == uid:
            _mirror_local()
            # Refresh the lease so long-lived sessions do not lose ownership.
            try:
                await client.set(
                    _ownership_redis_key(tid, sid), uid, ex=_OWNERSHIP_TTL_SECONDS
                )
            except Exception:  # noqa: BLE001
                pass
            return True
        return False
    except Exception:  # noqa: BLE001 — Redis hiccup: degrade to in-process
        return await _fallback_in_process()


async def set_auto_approve_shared(session_id: str, actor: Actor, enabled: bool) -> bool:
    """Toggle auto-approval AND mirror the (tenant, owner, session) flag to Redis.

    Raises :class:`OwnershipDenied` under the same conditions as
    :func:`set_auto_approve`; the Redis mirror is best-effort.
    """
    result = set_auto_approve(session_id, actor, enabled)
    client = await _shared_redis_client()
    if client is not None:
        sid = str(session_id).strip()
        tid = str(getattr(actor, "tenant_id", "") or "").strip()
        uid = str(getattr(actor, "user_id", "") or "").strip()
        with _lock:
            owner = _lookup_owner_locked(tid, sid) or ""
        key = _flag_redis_key(tid, uid or owner, sid)
        try:
            await client.set(key, "1" if enabled else "0", ex=_OWNERSHIP_TTL_SECONDS)
        except Exception:  # noqa: BLE001
            pass
    return result


async def is_auto_approve_shared(
    session_id: str, tenant_id: str = "", user_id: str = ""
) -> bool:
    """Cross-replica read of the session auto-approval flag.

    Checks the in-process store first (fast path), then the Redis mirror of
    the (tenant, owner, session)-bound flag. Fails closed: a bare session id
    with no caller identity never grants auto-approval.
    """
    if is_auto_approve(session_id, tenant_id=tenant_id, user_id=user_id):
        return True
    if not user_id or not session_id or not str(session_id).strip():
        return False
    client = await _shared_redis_client()
    if client is None:
        return False
    sid = str(session_id).strip()
    tid = str(tenant_id or "").strip()
    uid = str(user_id).strip()
    try:
        value = await client.get(_flag_redis_key(tid, uid, sid))
    except Exception:  # noqa: BLE001
        return False
    return value == "1"
