#!/usr/bin/env python3
"""
scripts/backup_rbac_tables.py — Export RBAC structural tables to safe JSON.

Exports only non-secret RBAC rows (``permissions``, ``roles``, ``role_permissions``,
``user_roles``) to ``ops/rbac_backup/`` before seeding or backfill operations.
Credentials, database URLs, passwords, and user PII are never written to disk.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

UTC = timezone.utc  # noqa: UP017
PROD_PROJECT_REF = "kuqwgxzkscqqftcrcuqe"
STAGING_PROJECT_REF = "guunodspzhcxpmdwwyjv"


def normalize_async_db_url(raw_url: str) -> str:
    """Convert postgresql:// URLs to SQLAlchemy postgresql+asyncpg:// when needed."""
    url = (raw_url or "").strip()
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://") :]
    return url


def resolve_target_db_url(target: str, explicit_url: str | None = None) -> str:
    """Resolve database URL from CLI argument or environment without exposing secrets."""
    if explicit_url and explicit_url.strip():
        return normalize_async_db_url(explicit_url)
    if target == "staging":
        raw = os.environ.get("STAGING_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    elif target == "production":
        raw = os.environ.get("PROD_DATABASE_URL", "") or os.environ.get("DATABASE_URL", "")
    else:
        raw = os.environ.get("DATABASE_URL", "")
    if not raw.strip():
        raise RuntimeError(
            f"Missing database URL for target '{target}'. Pass --database-url or set the matching *_DATABASE_URL env var."
        )
    return normalize_async_db_url(raw)


def _iso_or_none(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.astimezone(UTC).isoformat() if val.tzinfo else val.replace(tzinfo=UTC).isoformat()
    return str(val)


async def export_rbac_tables(db_url: str, *, target: str = "local") -> dict[str, Any]:
    """Read RBAC tables from ``db_url`` and return a sanitized backup dictionary."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from api.rbac import Permission, Role, UserRole, role_permissions

    engine = create_async_engine(normalize_async_db_url(db_url), future=True)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with session_factory() as session:
            perms = (await session.execute(select(Permission).order_by(Permission.resource, Permission.action))).scalars().all()
            roles = (await session.execute(select(Role).order_by(Role.name))).scalars().all()
            rp_rows = (
                await session.execute(
                    select(role_permissions.c.role_id, role_permissions.c.permission_id).order_by(
                        role_permissions.c.role_id, role_permissions.c.permission_id
                    )
                )
            ).all()
            ur_rows = (await session.execute(select(UserRole).order_by(UserRole.user_id, UserRole.role_id))).scalars().all()

        payload: dict[str, Any] = {
            "metadata": {
                "schema_version": 1,
                "target": target,
                "exported_at": datetime.now(UTC).isoformat(),
                "counts": {
                    "permissions": len(perms),
                    "roles": len(roles),
                    "role_permissions": len(rp_rows),
                    "user_roles": len(ur_rows),
                },
            },
            "permissions": [
                {
                    "id": p.id,
                    "tenant_id": p.tenant_id,
                    "resource": p.resource,
                    "action": p.action,
                    "description": p.description,
                    "created_at": _iso_or_none(p.created_at),
                }
                for p in perms
            ],
            "roles": [
                {
                    "id": r.id,
                    "tenant_id": r.tenant_id,
                    "name": r.name,
                    "description": r.description,
                    "is_system": bool(r.is_system),
                    "created_at": _iso_or_none(r.created_at),
                    "updated_at": _iso_or_none(r.updated_at),
                }
                for r in roles
            ],
            "role_permissions": [
                {"role_id": row[0], "permission_id": row[1]} for row in rp_rows
            ],
            "user_roles": [
                {
                    "id": ur.id,
                    "tenant_id": ur.tenant_id,
                    "user_id": ur.user_id,
                    "role_id": ur.role_id,
                    "assigned_by": ur.assigned_by,
                    "assigned_at": _iso_or_none(ur.assigned_at),
                }
                for ur in ur_rows
            ],
        }
        return payload
    finally:
        await engine.dispose()


def write_backup_file(payload: dict[str, Any], output_path: Path | None, target: str) -> Path:
    """Persist backup JSON safely to ``ops/rbac_backup/`` (or explicit ``output_path``)."""
    if output_path is None:
        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        dest = REPO_ROOT / "ops" / "rbac_backup" / f"rbac_backup_{target}_{ts}.json"
    else:
        dest = output_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return dest


async def verify_rbac_state(db_url: str, *, target: str = "local") -> dict[str, Any]:
    """Read-only RBAC structural count, orphan-user, and schema revision summary (zero PII)."""
    from sqlalchemy import func, select, text
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from api.auth import User
    from api.rbac import Permission, Role, UserRole, role_permissions

    engine = create_async_engine(normalize_async_db_url(db_url), future=True)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with session_factory() as session:
            roles_count = int((await session.execute(select(func.count()).select_from(Role))).scalar_one())
            perms_count = int((await session.execute(select(func.count()).select_from(Permission))).scalar_one())
            rp_count = int((await session.execute(select(func.count()).select_from(role_permissions))).scalar_one())
            ur_count = int((await session.execute(select(func.count()).select_from(UserRole))).scalar_one())
            users_total = int((await session.execute(select(func.count()).select_from(User))).scalar_one())
            orphan_stmt = select(func.count()).select_from(User).where(
                ~select(UserRole.id).where(UserRole.user_id == User.id).exists()
            )
            orphan_users = int((await session.execute(orphan_stmt)).scalar_one())
            alembic_version: str | None = None
            try:
                ver_res = await session.execute(text("SELECT version_num FROM alembic_version"))
                alembic_version = ver_res.scalar_one_or_none()
            except SQLAlchemyError:
                alembic_version = None
    finally:
        await engine.dispose()

    return {
        "target": target,
        "alembic_version": alembic_version,
        "counts": {
            "roles": roles_count,
            "permissions": perms_count,
            "role_permissions": rp_count,
            "user_roles": ur_count,
            "users_total": users_total,
            "orphan_users": orphan_users,
        },
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backup RBAC structural tables to JSON.")
    parser.add_argument("--target", choices=("local", "staging", "production"), default="local")
    parser.add_argument("--database-url", default=None, help="Explicit async SQLAlchemy DB URL")
    parser.add_argument("--output", default=None, help="Explicit output JSON path")
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Print read-only RBAC structural counts, orphan user count, and alembic_version as JSON",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    db_url = resolve_target_db_url(args.target, args.database_url)
    if args.verify_only:
        summary = asyncio.run(verify_rbac_state(db_url, target=args.target))
        print(json.dumps(summary, sort_keys=True))
        return 0
    payload = asyncio.run(export_rbac_tables(db_url, target=args.target))
    out_path = write_backup_file(
        payload,
        Path(args.output) if args.output else None,
        args.target,
    )
    counts = payload["metadata"]["counts"]
    print(
        f"[RBAC Backup] target={args.target} file={out_path} "
        f"roles={counts['roles']} permissions={counts['permissions']} "
        f"role_permissions={counts['role_permissions']} user_roles={counts['user_roles']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
