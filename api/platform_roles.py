"""api/platform_roles.py — the single writer of a user's effective platform role.

Owner round 2027-01-01, item 1. The effective role is ``users.role``: it is the claim
copied into every access token and the role the ABAC middleware evaluates. The RBAC
tables (``user_roles`` → ``role_permissions``) only grant permissions on top of it.

Before this module the two stores were written separately: ``POST /auth/users/{id}/roles``
wrote ``user_roles`` only and the admin review wrote ``users.role`` only. A user
"upgraded" through the RBAC screen therefore kept a viewer token and stayed locked out,
and a token kept the role it was issued with until it expired.

Every platform-role change now goes through :func:`set_platform_role`: one transaction,
both stores, a revocation epoch for every outstanding token and an audit line. Public
registration stays ``viewer`` (``ETAP_PUBLIC_SIGNUP_ROLE``).
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from api._log_sanitize import sanitize_for_log

if TYPE_CHECKING:  # pragma: no cover - typing only
    from sqlalchemy.ext.asyncio import AsyncSession

    from api.auth import User

logger = logging.getLogger("api.platform_roles")

#: The platform roles, least to most privileged. Anything else is a permission-only
#: (custom) RBAC role and never the effective role.
PLATFORM_ROLES: tuple[str, ...] = ("viewer", "engineer", "admin")


class PlatformRoleError(ValueError):
    """Raised for a value that is not a platform role."""


def normalise_platform_role(role: Any) -> str:
    """Return ``role`` in canonical form or raise :class:`PlatformRoleError`."""
    value = str(role or "").strip().lower()
    if value not in PLATFORM_ROLES:
        raise PlatformRoleError(f"role must be one of: {', '.join(PLATFORM_ROLES)}")
    return value


def token_precedes_revocation(payload: dict[str, Any], user: User) -> bool:
    """True when an access token was issued before the user's revocation epoch.

    The JWT carries the role the user HAD at sign-in; after a role change (or a
    password change — the same epoch) every older token must stop working, not
    only the refresh token. Tokens without ``iat`` cannot prove they post-date
    the epoch and are treated as revoked (fail closed).
    """
    revoked_at = getattr(user, "tokens_revoked_at", None)
    if revoked_at is None:
        return False
    iat = payload.get("iat")
    if not isinstance(iat, (int, float)) or isinstance(iat, bool):
        return True
    try:
        datetime.fromtimestamp(iat, tz=UTC)  # rejects an out-of-range or non-finite iat
    except (OverflowError, OSError, ValueError):
        return True
    revoked_utc = revoked_at if revoked_at.tzinfo is not None else revoked_at.replace(tzinfo=UTC)
    # ``iat`` has one-second resolution and the epoch microseconds: a sign-in in the second of
    # the change is current, not revoked (12:00:00 is not before 12:00:00.737).
    return int(iat) < int(revoked_utc.timestamp())


async def _bind_platform_role(
    db: AsyncSession, target: User, role_name: str, actor_user_id: str
) -> None:
    """Keep ``user_roles`` in step with the effective role: the platform role is bound,
    the other platform roles are unbound, custom permission roles are left alone."""
    from sqlalchemy import delete, select

    from api.rbac import Role, UserRole
    from scripts.seed_rbac import ensure_default_role_with_permissions

    role_obj = await ensure_default_role_with_permissions(db, role_name)
    other_names = [name for name in PLATFORM_ROLES if name != role_name]
    other_ids = [
        row.id
        for row in (await db.execute(select(Role).where(Role.name.in_(other_names))))
        .scalars()
        .all()
    ]
    if other_ids:
        await db.execute(
            delete(UserRole).where(UserRole.user_id == target.id, UserRole.role_id.in_(other_ids))
        )
    bound = await db.execute(
        select(UserRole.id).where(UserRole.user_id == target.id, UserRole.role_id == role_obj.id)
    )
    if bound.scalar_one_or_none() is None:
        db.add(
            UserRole(
                id=str(uuid.uuid4()),
                tenant_id=target.tenant_id,
                user_id=target.id,
                role_id=role_obj.id,
                assigned_by=actor_user_id,
            )
        )
        await db.flush()


async def set_platform_role(
    db: AsyncSession,
    *,
    target: User,
    role: str,
    actor_user_id: str,
    reason: str = "",
) -> dict[str, Any]:
    """Make ``role`` the effective platform role of ``target``.

    Writes ``users.role`` and the matching ``user_roles`` binding in the caller's
    transaction, advances the token revocation epoch (every access and refresh token
    issued before this call stops working) and writes an audit line. Assigning the
    role the user already has only repairs the binding and changes nothing else.
    """
    new_role = normalise_platform_role(role)
    previous = str(getattr(target, "role", "") or "").strip().lower()
    if previous == new_role:
        await _bind_platform_role(db, target, new_role, actor_user_id)
        return {
            "user_id": str(target.id),
            "previous_role": previous,
            "role": new_role,
            "changed": False,
        }

    now = datetime.now(UTC)
    target.role = new_role
    target.updated_at = now
    target.tokens_revoked_at = now
    db.add(target)
    await db.flush()
    await _bind_platform_role(db, target, new_role, actor_user_id)
    logger.info(
        "PLATFORM_ROLE_CHANGED actor=%s target=%s from=%s to=%s reason=%s",
        sanitize_for_log(str(actor_user_id)),
        sanitize_for_log(str(target.id)),
        sanitize_for_log(previous),
        sanitize_for_log(new_role),
        sanitize_for_log(str(reason or "")),
    )
    return {"user_id": str(target.id), "previous_role": previous, "role": new_role, "changed": True}
