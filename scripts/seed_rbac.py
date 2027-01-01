"""
scripts/seed_rbac.py — Seed default RBAC roles and permissions.

Run this script to initialize the database with:
- Core permissions (read, write, delete, manage for each resource)
- Default system roles (admin, engineer, viewer, guest)
- Admin role assigned ONLY to a specified user (NOT all users)

SECURITY (LAUNCH-BLOCKER): The previous version assigned admin role to
ALL existing users — a critical privilege escalation. Now admin is
assigned only to:
1. A user specified via --admin-username or --admin-email CLI arg
2. Or the first user in the database (if no arg given)
3. Or no user (if database is empty — admin must be created separately)

Usage:
    python scripts/seed_rbac.py                          # assigns admin to first user
    python scripts/seed_rbac.py --admin-username admin   # assigns admin to 'admin' user
    python scripts/seed_rbac.py --admin-email admin@example.com  # by email

Requires:
    - DATABASE_URL environment variable (or defaults to SQLite)
    - ENGINEERING_SERVICE_API_KEY for API auth (optional in dev)
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import AsyncSession

UTC = timezone.utc  # noqa: UP017

# Add parent directory to path so we can import api modules
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_RESOURCES: tuple[str, ...] = (
    "studies",
    "projects",
    "users",
    "roles",
    "permissions",
    "equipment",
    "reports",
    "settings",
    "notifications",
    "dashboard",
    "templates",
    "batch",
    "export",
    "import",
    "logs",
    "audit",
)

DEFAULT_ACTIONS: tuple[str, ...] = ("list", "read", "create", "update", "delete", "manage")

_ENGINEER_RW_RESOURCES: tuple[str, ...] = (
    "studies",
    "projects",
    "equipment",
    "reports",
    "templates",
    "batch",
    "export",
    "import",
    "dashboard",
    "notifications",
)
_ENGINEER_RW_ACTIONS: tuple[str, ...] = ("list", "read", "create", "update")
_VIEWER_RESOURCES: tuple[str, ...] = ("studies", "projects", "dashboard", "reports")


def get_default_role_descriptions() -> dict[str, str]:
    """Return canonical descriptions for default system roles."""
    return {
        "admin": "System administrator with full access",
        "engineer": "Power systems engineer with study and project access",
        "viewer": "Read-only access to studies and projects",
        "guest": "Guest with minimal access",
    }


def get_default_permission_pairs_for_role(role_name: str) -> list[tuple[str, str]]:
    """Return canonical ``(resource, action)`` pairs for a default system role."""
    if role_name == "admin":
        return [(r, a) for r in DEFAULT_RESOURCES for a in DEFAULT_ACTIONS]
    if role_name == "engineer":
        pairs = [(r, a) for r in _ENGINEER_RW_RESOURCES for a in _ENGINEER_RW_ACTIONS]
        pairs.extend([("settings", "list"), ("settings", "read")])
        return pairs
    if role_name == "viewer":
        return [(r, a) for r in _VIEWER_RESOURCES for a in ("list", "read")]
    if role_name == "guest":
        return [("dashboard", "list"), ("dashboard", "read")]
    return []


PLATFORM_ROLE_NAMES: tuple[str, ...] = ("viewer", "engineer", "admin")
DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000000"


def _resolve_default_tenant_id() -> str:
    """Resolve canonical platform default tenant ID without importing circularly."""
    try:
        from api.tenants import DEFAULT_TENANT_ID as _CANONICAL_DEFAULT_TENANT_ID

        return _CANONICAL_DEFAULT_TENANT_ID
    except Exception:
        return DEFAULT_TENANT_ID


async def ensure_permissions(
    session: AsyncSession,
    *,
    tenant_id: str | None = None,
) -> dict[tuple[str, str], object]:
    """Create any missing default ``Permission`` rows idempotently and return the full map."""
    from sqlalchemy import select

    from api.rbac import Permission

    resolved_tenant_id = tenant_id or _resolve_default_tenant_id()
    existing_res = await session.execute(select(Permission))
    perm_map: dict[tuple[str, str], Permission] = {
        (p.resource, p.action): p for p in existing_res.scalars().all()
    }

    added = False
    for resource in DEFAULT_RESOURCES:
        for action in DEFAULT_ACTIONS:
            key = (resource, action)
            if key not in perm_map:
                perm = Permission(
                    id=str(uuid.uuid4()),
                    tenant_id=resolved_tenant_id,
                    resource=resource,
                    action=action,
                    description=f"Can {action} {resource}",
                )
                session.add(perm)
                perm_map[key] = perm
                added = True

    if added:
        await session.flush()
    return perm_map


async def ensure_default_role_with_permissions(
    session: AsyncSession,
    role_name: str,
    *,
    all_permissions: dict[tuple[str, str], object] | None = None,
    tenant_id: str | None = None,
) -> object:
    """Get or create a ``Role`` and idempotently bind its default permissions."""
    from sqlalchemy import select

    from api.rbac import Permission, Role, role_permissions

    resolved_tenant_id = tenant_id or _resolve_default_tenant_id()
    descriptions = get_default_role_descriptions()
    role_res = await session.execute(select(Role).where(Role.name == role_name))
    role_obj = role_res.scalar_one_or_none()
    if role_obj is None:
        is_system = role_name in descriptions
        role_obj = Role(
            id=str(uuid.uuid4()),
            tenant_id=resolved_tenant_id,
            name=role_name,
            description=descriptions.get(role_name, f"Role {role_name}"),
            is_system=is_system,
        )
        session.add(role_obj)
        await session.flush()

    desired_pairs = get_default_permission_pairs_for_role(role_name)
    if not desired_pairs:
        return role_obj

    if all_permissions is None:
        all_permissions = {}
        existing_res = await session.execute(select(Permission))
        for existing_perm in existing_res.scalars().all():
            all_permissions[(existing_perm.resource, existing_perm.action)] = existing_perm

    linked_res = await session.execute(
        select(role_permissions.c.permission_id).where(role_permissions.c.role_id == role_obj.id)
    )
    existing_perm_ids = {row[0] for row in linked_res.fetchall()}

    for resource, action in desired_pairs:
        key = (resource, action)
        perm = all_permissions.get(key)
        if perm is None:
            perm = Permission(
                id=str(uuid.uuid4()),
                tenant_id=resolved_tenant_id,
                resource=resource,
                action=action,
                description=f"Can {action} {resource}",
            )
            session.add(perm)
            await session.flush()
            all_permissions[key] = perm

        if perm.id not in existing_perm_ids:
            await session.execute(
                role_permissions.insert().values(
                    role_id=role_obj.id,
                    permission_id=perm.id,
                )
            )
            existing_perm_ids.add(perm.id)

    return role_obj


async def ensure_default_rbac(session: AsyncSession) -> dict[str, object]:
    """Idempotently seed all default permissions and system roles within ``session``."""
    all_permissions = await ensure_permissions(session)
    roles: dict[str, object] = {}
    for role_name in ("admin", "engineer", "viewer", "guest"):
        roles[role_name] = await ensure_default_role_with_permissions(
            session,
            role_name,
            all_permissions=all_permissions,
        )
    return roles


async def seed_rbac(
    *,
    admin_username: str | None = None,
    admin_email: str | None = None,
) -> None:
    """Seed the database with default RBAC roles and permissions (strictly idempotent)."""
    from sqlalchemy import select

    from api.auth import User
    from api.database import async_session, init_db
    from api.rbac import UserRole

    # Initialize tables
    await init_db()

    async with async_session() as session:
        async with session.begin():
            print("[RBAC Seed] Ensuring default permissions and system roles...")
            roles = await ensure_default_rbac(session)
            admin_role = roles["admin"]

            # ── Assign admin role to ONE specified user (NOT all users) ──
            # SECURITY (LAUNCH-BLOCKER): Previous version gave admin to
            # ALL users. Now admin is assigned to only one user:
            # 1. --admin-username arg if provided
            # 2. --admin-email arg if provided
            # 3. First user in DB (if no arg)
            # 4. No one (if DB is empty)
            if admin_username is None and admin_email is None:
                import argparse as _ap

                _parser = _ap.ArgumentParser(description="Seed RBAC")
                _parser.add_argument(
                    "--admin-username", default=None, help="Username to assign admin role"
                )
                _parser.add_argument(
                    "--admin-email", default=None, help="Email to assign admin role"
                )
                _args, _ = _parser.parse_known_args()
                admin_username = _args.admin_username
                admin_email = _args.admin_email

            target_user = None
            if admin_username:
                user_result = await session.execute(
                    select(User).where(User.username == admin_username)
                )
                target_user = user_result.scalar_one_or_none()
                if target_user is None:
                    print(
                        f"[RBAC Seed] ⚠️  User '{admin_username}' not found — no admin assigned."
                    )
            elif admin_email:
                user_result = await session.execute(
                    select(User).where(User.email == admin_email)
                )
                target_user = user_result.scalar_one_or_none()
                if target_user is None:
                    print(
                        f"[RBAC Seed] ⚠️  User '{admin_email}' not found — no admin assigned."
                    )
            else:
                # Default: assign to first user (oldest account)
                user_result = await session.execute(
                    select(User).order_by(User.created_at.asc()).limit(1)
                )
                target_user = user_result.scalar_one_or_none()
                if target_user:
                    print(
                        f"[RBAC Seed] No --admin-username specified. Assigning admin to first user: '{target_user.username}'"
                    )

            if target_user is not None:
                # Check if already assigned
                existing_ur = await session.execute(
                    select(UserRole).where(
                        UserRole.user_id == target_user.id,
                        UserRole.role_id == admin_role.id,
                    )
                )
                if existing_ur.scalar_one_or_none() is None:
                    user_role = UserRole(
                        id=str(uuid.uuid4()),
                        tenant_id=target_user.tenant_id or _resolve_default_tenant_id(),
                        user_id=target_user.id,
                        role_id=admin_role.id,
                        assigned_by="system",
                    )
                    session.add(user_role)
                    print(f"[RBAC Seed] ✅ Assigned admin role to user: '{target_user.username}'")
                else:
                    print(f"[RBAC Seed] User '{target_user.username}' already has admin role.")
            else:
                print(
                    "[RBAC Seed] ⚠️  No users in database. Create a user first, then re-run with --admin-username."
                )

    print("[RBAC Seed] ✅ RBAC seeding complete!")


def main() -> None:
    """Entry point for the seed script."""
    asyncio.run(seed_rbac())


if __name__ == "__main__":
    main()


def seed_default_roles_sync(connection: sa.engine.Connection) -> dict[str, int]:
    """Idempotent seed of the default roles, their permissions and grants (SQLAlchemy Core).

    Owner round 2027-01-01, item 1: the default roles used to be created lazily at the
    first registration, so a freshly migrated database listed none. This function is what
    migration ``030_seed_platform_roles`` runs; it can be re-run at any time. It touches
    nothing when one of the RBAC tables is missing — a live schema without them must never
    abort the boot (incident 2026-12-29). The caller owns the transaction.
    """
    import uuid as _uuid
    from datetime import UTC, datetime

    import sqlalchemy as sa

    inspector = sa.inspect(connection)
    tables = set(inspector.get_table_names())
    if not {"roles", "permissions", "role_permissions"} <= tables:
        return {"skipped": 1}
    # Migration 008 makes roles.tenant_id / permissions.tenant_id NOT NULL on PostgreSQL and
    # backfills them with the platform default tenant; the lazy runtime seed binds new roles to
    # the same tenant. The migration seed must write the same owner, never NULL.
    tenant_id = _resolve_default_tenant_id()
    if "tenants" in tables:
        tenants = sa.Table("tenants", sa.MetaData(), autoload_with=connection)
        if connection.execute(sa.select(tenants.c.id).where(tenants.c.id == tenant_id)).first() is None:
            return {"skipped": 1}  # no platform tenant yet: nothing to own the roles
    metadata = sa.MetaData()
    roles = sa.Table("roles", metadata, autoload_with=connection)
    permissions = sa.Table("permissions", metadata, autoload_with=connection)
    grants = sa.Table("role_permissions", metadata, autoload_with=connection)

    def _insert_if_absent(table: sa.Table, lookup: dict[str, object], values: dict[str, object]) -> bool:
        if connection.execute(
            sa.select(table.c.id).where(*[table.c[k] == v for k, v in lookup.items()])
        ).first():
            return False
        columns = {name: value for name, value in values.items() if name in table.c}
        connection.execute(table.insert().values(**columns))
        return True

    now = datetime.now(UTC)
    created: dict[str, int] = {"roles": 0, "permissions": 0, "grants": 0}
    for role_name in PLATFORM_ROLE_NAMES:
        existing = connection.execute(sa.select(roles.c.id).where(roles.c.name == role_name)).first()
        if existing is None:
            role_id = str(_uuid.uuid4())
            _insert_if_absent(
                roles,
                {"name": role_name},
                {
                    "id": role_id,
                    "tenant_id": tenant_id,  # the platform default tenant, as migration 008 backfills
                    "name": role_name,
                    "description": get_default_role_descriptions().get(role_name, f"Role {role_name}"),
                    "is_system": True,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            created["roles"] += 1
        else:
            role_id = existing[0]

        for resource, action in get_default_permission_pairs_for_role(role_name):
            perm = connection.execute(
                sa.select(permissions.c.id).where(
                    permissions.c.resource == resource, permissions.c.action == action
                )
            ).first()
            if perm is None:
                perm_id = str(_uuid.uuid4())
                _insert_if_absent(
                    permissions,
                    {"resource": resource, "action": action},
                    {
                        "id": perm_id,
                        "tenant_id": tenant_id,
                        "resource": resource,
                        "action": action,
                        "description": f"Can {action} {resource}",
                        "created_at": now,
                        "updated_at": now,
                    },
                )
                created["permissions"] += 1
            else:
                perm_id = perm[0]
            if (
                connection.execute(
                    sa.select(grants.c.role_id).where(
                        grants.c.role_id == role_id, grants.c.permission_id == perm_id
                    )
                ).first()
                is None
            ):
                connection.execute(grants.insert().values(role_id=role_id, permission_id=perm_id))
                created["grants"] += 1
    return created
