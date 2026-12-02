#!/usr/bin/env python3
"""
scripts/backfill_user_roles.py — Idempotently backfill ``user_roles`` from ``users.role``.

Ensures pre-M4-B users without an explicit ``user_roles`` row receive a binding
matching their existing ``User.role`` (never elevating privileges beyond the
user's stored role and enforcing fail-closed Production guards).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.backup_rbac_tables import normalize_async_db_url, resolve_target_db_url
from scripts.rollback_rbac_seed import enforce_prod_mutation_guard


async def backfill_user_roles(
    db_url: str,
    *,
    target: str = "local",
    dry_run: bool = False,
    confirm_prod: bool = False,
) -> dict[str, int]:
    """Bind missing ``UserRole`` entries for users whose stored role exists in ``roles``."""
    enforce_prod_mutation_guard(
        target=target,
        db_url=db_url,
        confirm_prod=confirm_prod,
        dry_run=dry_run,
    )

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from api.auth import User
    from api.rbac import Role, UserRole

    engine = create_async_engine(normalize_async_db_url(db_url), future=True)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    inserted = 0
    already_bound = 0
    skipped_unmatched = 0
    try:
        async with session_factory() as session:
            async with session.begin():
                roles = (await session.execute(select(Role))).scalars().all()
                role_by_name = {r.name.lower(): r for r in roles}
                users = (await session.execute(select(User).order_by(User.created_at.asc()))).scalars().all()
                bound_user_ids = {
                    row[0] for row in (await session.execute(select(UserRole.user_id))).all()
                }
                for user in users:
                    if user.id in bound_user_ids:
                        already_bound += 1
                        continue
                    role_obj = role_by_name.get(str(user.role or "").strip().lower())
                    if role_obj is None:
                        skipped_unmatched += 1
                        continue
                    inserted += 1
                    if not dry_run:
                        session.add(
                            UserRole(
                                id=str(uuid.uuid4()),
                                tenant_id=user.tenant_id,
                                user_id=user.id,
                                role_id=role_obj.id,
                                assigned_by="system_backfill",
                            )
                        )
        return {
            "inserted": inserted,
            "already_bound": already_bound,
            "skipped_unmatched": skipped_unmatched,
        }
    finally:
        await engine.dispose()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backfill user_roles from users.role.")
    parser.add_argument("--target", choices=("local", "staging", "production"), default="local")
    parser.add_argument("--database-url", default=None, help="Explicit async SQLAlchemy DB URL")
    parser.add_argument("--dry-run", action="store_true", help="Count planned rows without modifying DB")
    parser.add_argument("--confirm-prod", action="store_true", help="Confirm Production write alongside AGENT_ALLOW_PROD_SEED=1")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    db_url = resolve_target_db_url(args.target, args.database_url)
    summary = asyncio.run(
        backfill_user_roles(
            db_url,
            target=args.target,
            dry_run=args.dry_run,
            confirm_prod=args.confirm_prod,
        )
    )
    mode = "DRY_RUN" if args.dry_run else "APPLIED"
    print(
        f"[RBAC Backfill] mode={mode} target={args.target} "
        f"inserted={summary['inserted']} already_bound={summary['already_bound']} "
        f"skipped_unmatched={summary['skipped_unmatched']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
