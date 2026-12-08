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
from scripts.backup_rbac_tables import (
    PROD_PROJECT_REF,
    export_rbac_tables,
    verify_rbac_state,
    write_backup_file,
)
from scripts.backup_rbac_tables import (
    main as backup_cli_main,
)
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

    # 1. Backup pre-seed empty RBAC state & verify pre-backfill orphan count
    pre_verify = await verify_rbac_state(db_url, target="staging")
    assert pre_verify["counts"]["users_total"] == 2
    assert pre_verify["counts"]["orphan_users"] == 2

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

    post_verify = await verify_rbac_state(db_url, target="staging")
    assert post_verify["counts"]["orphan_users"] == 0
    assert post_verify["counts"]["roles"] == 4
    assert post_verify["counts"]["permissions"] == 96

    await engine.dispose()


def test_backup_cli_verify_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import asyncio as _asyncio

    db_file = tmp_path / "rbac_cli.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"

    async def _init() -> None:
        eng = create_async_engine(db_url, future=True)
        try:
            async with eng.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        finally:
            await eng.dispose()

    _asyncio.run(_init())
    rc = backup_cli_main(["--target", "staging", "--database-url", db_url, "--verify-only"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["target"] == "staging"
    assert payload["counts"]["orphan_users"] == 0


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
async def test_export_and_verify_pre_028_schema_without_orm_columns(tmp_path: Path) -> None:
    """Verify backup & verify-only succeed on pre-028 schemas missing created_at/is_system/updated_at."""
    from sqlalchemy import text

    db_file = tmp_path / "rbac_pre028.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    eng = create_async_engine(db_url, future=True)
    try:
        async with eng.begin() as conn:
            await conn.execute(text("CREATE TABLE alembic_version (version_num TEXT PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO alembic_version VALUES ('026_prior')"))
            await conn.execute(
                text("CREATE TABLE permissions (id TEXT PRIMARY KEY, tenant_id TEXT, resource TEXT, action TEXT, description TEXT)")
            )
            await conn.execute(
                text("CREATE TABLE roles (id TEXT PRIMARY KEY, tenant_id TEXT, name TEXT, description TEXT, created_at TEXT)")
            )
            await conn.execute(text("CREATE TABLE role_permissions (role_id TEXT, permission_id TEXT)"))
            await conn.execute(
                text("CREATE TABLE user_roles (id TEXT PRIMARY KEY, tenant_id TEXT, user_id TEXT, role_id TEXT, assigned_by TEXT, assigned_at TEXT)")
            )
            await conn.execute(text("CREATE TABLE users (id TEXT PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO permissions VALUES ('p1', 't1', 'studies', 'read', 'read studies')"))
            await conn.execute(text("INSERT INTO roles VALUES ('r1', 't1', 'engineer', 'eng', '2026-01-01T00:00:00Z')"))
            await conn.execute(text("INSERT INTO role_permissions VALUES ('r1', 'p1')"))
            await conn.execute(text("INSERT INTO users VALUES ('u1'), ('u2')"))
            await conn.execute(text("INSERT INTO user_roles VALUES ('ur1', 't1', 'u1', 'r1', 'seed', '2026-01-01T00:00:00Z')"))

        exported = await export_rbac_tables(db_url, target="production")
        assert exported["metadata"]["counts"] == {
            "permissions": 1,
            "roles": 1,
            "role_permissions": 1,
            "user_roles": 1,
        }
        assert exported["permissions"][0]["created_at"] is None
        assert exported["roles"][0]["is_system"] is False

        summary = await verify_rbac_state(db_url, target="production")
        assert summary["alembic_version"] == "026_prior"
        assert summary["counts"]["orphan_users"] == 1
        assert summary["counts"]["users_total"] == 2
    finally:
        await eng.dispose()
