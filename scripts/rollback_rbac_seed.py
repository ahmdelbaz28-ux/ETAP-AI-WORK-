#!/usr/bin/env python3
"""
scripts/rollback_rbac_seed.py — Atomically restore RBAC tables from a JSON backup.

Fail-closed Production guard:
  Rolling back a Production database (project ref ``kuqwgxzkscqqftcrcuqe`` or
  ``--target production``) requires BOTH ``--confirm-prod`` AND environment
  variable ``AGENT_ALLOW_PROD_SEED=1``.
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

from scripts.backup_rbac_tables import (
    PROD_PROJECT_REF,
    normalize_async_db_url,
    resolve_target_db_url,
)

UTC = timezone.utc  # noqa: UP017
REQUIRED_KEYS = ("permissions", "roles", "role_permissions", "user_roles")


def enforce_prod_mutation_guard(
    *,
    target: str,
    db_url: str,
    confirm_prod: bool,
    dry_run: bool,
) -> None:
    """Block unintended Production database writes fail-closed."""
    if dry_run:
        return
    is_prod_target = target == "production" or PROD_PROJECT_REF in db_url
    if not is_prod_target:
        try:
            from api.environment import is_strict_production_environment

            is_prod_target = is_strict_production_environment()
        except Exception:
            is_prod_target = False

    if is_prod_target:
        allow_env = os.environ.get("AGENT_ALLOW_PROD_SEED", "").strip() == "1"
        if not (confirm_prod and allow_env):
            raise PermissionError(
                "Refusing Production RBAC mutation: requires both --confirm-prod and AGENT_ALLOW_PROD_SEED=1."
            )


def _parse_dt(val: str | None) -> datetime:
    if not val:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(val)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _validate_backup_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or any(k not in payload for k in REQUIRED_KEYS):
        raise ValueError(f"Backup JSON must contain keys: {REQUIRED_KEYS}")
    return payload


async def _apply_restore(session: Any, data: dict[str, Any]) -> None:
    from sqlalchemy import delete

    from api.rbac import Permission, Role, UserRole, role_permissions

    await session.execute(delete(UserRole))
    await session.execute(delete(role_permissions))
    await session.execute(delete(Role))
    await session.execute(delete(Permission))
    await session.flush()

    for p in data["permissions"]:
        session.add(
            Permission(
                id=p["id"],
                tenant_id=p.get("tenant_id"),
                resource=p["resource"],
                action=p["action"],
                description=p.get("description"),
                created_at=_parse_dt(p.get("created_at")),
            )
        )
    for r in data["roles"]:
        session.add(
            Role(
                id=r["id"],
                tenant_id=r.get("tenant_id"),
                name=r["name"],
                description=r.get("description"),
                is_system=bool(r.get("is_system", False)),
                created_at=_parse_dt(r.get("created_at")),
                updated_at=_parse_dt(r.get("updated_at")),
            )
        )
    await session.flush()

    if data["role_permissions"]:
        await session.execute(role_permissions.insert(), data["role_permissions"])

    for ur in data["user_roles"]:
        session.add(
            UserRole(
                id=ur["id"],
                tenant_id=ur.get("tenant_id"),
                user_id=ur["user_id"],
                role_id=ur["role_id"],
                assigned_by=ur.get("assigned_by"),
                assigned_at=_parse_dt(ur.get("assigned_at")),
            )
        )


async def restore_rbac_backup(
    db_url: str,
    backup_path: Path,
    *,
    target: str = "local",
    dry_run: bool = False,
    confirm_prod: bool = False,
) -> dict[str, int]:
    """Restore RBAC structural tables from ``backup_path`` inside one transaction."""
    enforce_prod_mutation_guard(
        target=target,
        db_url=db_url,
        confirm_prod=confirm_prod,
        dry_run=dry_run,
    )
    data = _validate_backup_payload(json.loads(backup_path.read_text(encoding="utf-8")))
    restored_counts = {k: len(data[k]) for k in REQUIRED_KEYS}
    if dry_run:
        return restored_counts

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    engine = create_async_engine(normalize_async_db_url(db_url), future=True)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with session_factory() as session:
            async with session.begin():
                await _apply_restore(session, data)
        return restored_counts
    finally:
        await engine.dispose()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Rollback RBAC tables from backup JSON.")
    parser.add_argument("--backup-file", required=True, help="Path to JSON backup created by backup_rbac_tables.py")
    parser.add_argument("--target", choices=("local", "staging", "production"), default="local")
    parser.add_argument("--database-url", default=None, help="Explicit async SQLAlchemy DB URL")
    parser.add_argument("--dry-run", action="store_true", help="Validate backup without modifying DB")
    parser.add_argument("--confirm-prod", action="store_true", help="Confirm Production rollback alongside AGENT_ALLOW_PROD_SEED=1")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    db_url = resolve_target_db_url(args.target, args.database_url)
    counts = asyncio.run(
        restore_rbac_backup(
            db_url,
            Path(args.backup_file),
            target=args.target,
            dry_run=args.dry_run,
            confirm_prod=args.confirm_prod,
        )
    )
    mode = "DRY_RUN" if args.dry_run else "RESTORED"
    print(
        f"[RBAC Rollback] mode={mode} target={args.target} "
        f"roles={counts['roles']} permissions={counts['permissions']} "
        f"role_permissions={counts['role_permissions']} user_roles={counts['user_roles']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
