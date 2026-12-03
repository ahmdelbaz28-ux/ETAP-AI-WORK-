"""Dry-run, backup, backfill, rollback, and Production guard tests for Phase C RBAC tooling."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.auth import User
from api.database import Base
from api.rbac import Role
from scripts.backfill_user_roles import backfill_user_roles
from scripts.backup_rbac_tables import PROD_PROJECT_REF, export_rbac_tables, write_backup_file
from scripts.rollback_rbac_seed import restore_rbac_backup
from scripts.seed_rbac import ensure_default_rbac


@pytest.mark.asyncio
async def test_rbac_backup_seed_backfill_and_rollback_cycle(tmp_path: Path) -> None:
    db_file = tmp_path / "rbac_dry_run.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    engine = create_async_engine(db_url, future=True)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Create pre-M4-B Staging-like users without user_roles bindings
    async with session_factory() as session:
        async with session.begin():
            session.add_all(
                [
                    User(
                        id=str(uuid.uuid4()),
                        username="admin_u",
                        email="admin_u@ahmedetap.internal",
                        password_hash="bcrypt_placeholder_hash_not_exported",
                        role="admin",
                        tenant_id=None,
                        is_active=True,
                    ),
                    User(
                        id=str(uuid.uuid4()),
                        username="staging_tester",
                        email="staging_tester@ahmedetap.internal",
                        password_hash="bcrypt_placeholder_hash_not_exported_2",
                        role="engineer",
                        tenant_id=None,
                        is_active=True,
                    ),
                ]
            )

    # 1. Backup pre-seed empty RBAC state
    empty_payload = await export_rbac_tables(db_url, target="staging")
    assert empty_payload["metadata"]["counts"] == {
        "permissions": 0,
        "roles": 0,
        "role_permissions": 0,
        "user_roles": 0,
    }
    empty_backup = write_backup_file(empty_payload, tmp_path / "empty_backup.json", "staging")

    # 2. Seed roles/permissions + backfill user_roles
    async with session_factory() as session:
        async with session.begin():
            await ensure_default_rbac(session)

    dry_bf = await backfill_user_roles(db_url, target="staging", dry_run=True)
    assert dry_bf == {"inserted": 2, "already_bound": 0, "skipped_unmatched": 0}

    applied_bf = await backfill_user_roles(db_url, target="staging", dry_run=False)
    assert applied_bf == {"inserted": 2, "already_bound": 0, "skipped_unmatched": 0}

    seeded_payload = await export_rbac_tables(db_url, target="staging")
    counts = seeded_payload["metadata"]["counts"]
    assert Role.__tablename__ == "roles"
    assert counts["roles"] == 4
    assert counts["permissions"] == 96
    assert counts["role_permissions"] > 0
    assert counts["user_roles"] == 2

    # Backup JSON must never include password hashes or user emails
    raw_text = json.dumps(seeded_payload)
    assert "bcrypt_placeholder" not in raw_text
    assert "staging_tester@ahmedetap.internal" not in raw_text
    seeded_backup = write_backup_file(seeded_payload, tmp_path / "seeded_backup.json", "staging")

    # 3. Dry-run rollback preserves seeded rows; real rollback restores empty state; re-restore brings seeded back
    dry_counts = await restore_rbac_backup(db_url, empty_backup, target="staging", dry_run=True)
    assert dry_counts == {"permissions": 0, "roles": 0, "role_permissions": 0, "user_roles": 0}
    assert (await export_rbac_tables(db_url, target="staging"))["metadata"]["counts"]["roles"] == 4

    await restore_rbac_backup(db_url, empty_backup, target="staging", dry_run=False)
    after_rollback = await export_rbac_tables(db_url, target="staging")
    assert after_rollback["metadata"]["counts"] == {
        "permissions": 0,
        "roles": 0,
        "role_permissions": 0,
        "user_roles": 0,
    }

    await restore_rbac_backup(db_url, seeded_backup, target="staging", dry_run=False)
    re_restored = await export_rbac_tables(db_url, target="staging")
    assert re_restored["metadata"]["counts"] == counts

    await engine.dispose()


@pytest.mark.asyncio
async def test_prod_rbac_mutation_fails_closed_without_env_and_flag(tmp_path: Path, monkeypatch) -> None:
    backup_path = tmp_path / "empty.json"
    backup_path.write_text(
        json.dumps({"permissions": [], "roles": [], "role_permissions": [], "user_roles": []}),
        encoding="utf-8",
    )
    prod_like_url = f"postgresql+asyncpg://postgres.{PROD_PROJECT_REF}:pw@localhost:5432/postgres"

    monkeypatch.delenv("AGENT_ALLOW_PROD_SEED", raising=False)
    with pytest.raises(PermissionError, match="AGENT_ALLOW_PROD_SEED=1"):
        await restore_rbac_backup(prod_like_url, backup_path, target="production", confirm_prod=True)

    monkeypatch.setenv("AGENT_ALLOW_PROD_SEED", "1")
    with pytest.raises(PermissionError, match="confirm-prod"):
        await backfill_user_roles(prod_like_url, target="production", confirm_prod=False)


@pytest.mark.asyncio
async def test_seed_rbac_roles_only_preserves_non_admin_user_role(tmp_path: Path, monkeypatch) -> None:
    from scripts.seed_rbac import seed_rbac

    db_file = tmp_path / "rbac_roles_only.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    engine = create_async_engine(db_url, future=True)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with session_factory() as session:
        async with session.begin():
            session.add(
                User(
                    id=str(uuid.uuid4()),
                    username="first_eng",
                    email="first_eng@ahmedetap.internal",
                    password_hash="placeholder_hash_not_used",
                    role="engineer",
                    tenant_id=None,
                    is_active=True,
                )
            )
    await engine.dispose()

    await seed_rbac(roles_only=True, db_url=db_url, target="staging")
    seeded = await export_rbac_tables(db_url, target="staging")
    assert seeded["metadata"]["counts"]["roles"] == 4
    assert seeded["metadata"]["counts"]["permissions"] == 96
    assert seeded["metadata"]["counts"]["user_roles"] == 0

    await backfill_user_roles(db_url, target="staging", dry_run=False)
    after = await export_rbac_tables(db_url, target="staging")
    assert after["metadata"]["counts"]["user_roles"] == 1
    role_by_id = {r["id"]: r["name"] for r in after["roles"]}
    assert role_by_id[after["user_roles"][0]["role_id"]] == "engineer"

    # Fail-closed guard on production URL in seed_rbac
    prod_like_url = f"postgresql+asyncpg://postgres.{PROD_PROJECT_REF}:pw@localhost:5432/postgres"
    monkeypatch.delenv("AGENT_ALLOW_PROD_SEED", raising=False)
    with pytest.raises(PermissionError, match="AGENT_ALLOW_PROD_SEED=1"):
        await seed_rbac(roles_only=True, db_url=prod_like_url, target="production", confirm_prod=True)
