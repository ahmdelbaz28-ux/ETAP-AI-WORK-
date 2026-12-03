"""PostgreSQL Maker-Checker Concurrency and Migration Verification Suite.

Validates:
1. Migration 022 applies unique constraint `uq_pilot_entitlements_approval_ref` on PostgreSQL.
2. Real PostgreSQL constraint verification in pg_constraint.
3. 10 concurrent contenders on real PostgreSQL with independent connections/sessions/stores:
   - Exactly 1 success
   - Exactly 9 rejections with MAKER_CHECKER_VIOLATION
   - Exactly 1 Grant persisted
   - Exactly 1 PendingAction with status='completed'
4. Replay attempt strictly rejected.
5. Transaction rollback atomicity: if Grant insertion fails, PendingAction consumption rolls back.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.approvals import PendingAction, compute_args_hash
from api.dependencies import CurrentUser
from services.pilot_entitlements import PilotEntitlement, PilotEntitlementStore

UTC = timezone.utc

migration_022 = importlib.import_module(
    "migrations.versions.022_add_unique_constraint_to_pilot_entitlements_approval_ref"
)

def _resolve_pg_test_url() -> str:
    explicit = os.environ.get("POSTGRES_TEST_URL", "").strip()
    if explicit:
        return explicit
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if db_url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + db_url[len("postgresql://") :]
    if db_url.startswith("postgresql+asyncpg://"):
        return db_url
    return "postgresql+asyncpg://postgres:postgres@localhost:54329/etap_test"


PG_TEST_URL = _resolve_pg_test_url()


@pytest.fixture
async def pg_engine():
    """Function-scoped real PostgreSQL async engine bound to current event loop."""
    engine = create_async_engine(
        PG_TEST_URL,
        echo=False,
        pool_size=25,
        max_overflow=15,
    )
    yield engine
    await engine.dispose()


def _run_migration_022_upgrade(sync_conn):
    ctx = MigrationContext.configure(sync_conn)
    with Operations.context(ctx):
        migration_022.upgrade()


@pytest.mark.asyncio
async def test_postgresql_migration_and_unique_constraint(pg_engine):
    """Test that schema with unique constraint can be applied and verified on PostgreSQL."""
    async with pg_engine.begin() as conn:
        # Create base tables if not exist
        await conn.run_sync(
            lambda sync_conn: sa.schema.MetaData().create_all(
                sync_conn,
                tables=[PendingAction.__table__, PilotEntitlement.__table__],
                checkfirst=True,
            )
        )

        # Inspect pg_constraint to prove uq_pilot_entitlements_approval_ref exists
        constraint_query = text(
            "SELECT conname, contype FROM pg_constraint "
            "WHERE conrelid = 'pilot_entitlements'::regclass "
            "AND conname = 'uq_pilot_entitlements_approval_ref';"
        )
        res = await conn.execute(constraint_query)
        rows = res.fetchall()
        assert len(rows) == 1, f"Expected constraint uq_pilot_entitlements_approval_ref on PostgreSQL, got {rows}"
        contype_val = rows[0][1].decode("utf-8") if isinstance(rows[0][1], bytes) else str(rows[0][1])
        assert contype_val == "u", f"Expected unique constraint ('u'), got contype='{contype_val}'"


@pytest.mark.asyncio
async def test_alembic_migration_022_real_upgrade_on_postgresql(pg_engine):
    """Test real Alembic upgrade 022 on PostgreSQL from schema without constraint to schema with constraint."""
    async with pg_engine.begin() as conn:
        # Ensure base tables exist
        await conn.run_sync(
            lambda sync_conn: sa.schema.MetaData().create_all(
                sync_conn,
                tables=[PendingAction.__table__, PilotEntitlement.__table__],
                checkfirst=True,
            )
        )
        # Drop constraint to simulate pre-022 state
        await conn.execute(
            text("ALTER TABLE pilot_entitlements DROP CONSTRAINT IF EXISTS uq_pilot_entitlements_approval_ref;")
        )

        # Clean existing test data from table
        await conn.execute(text("DELETE FROM pilot_entitlements;"))

        # Pre-populate rows: 1 non-null distinct ref, and 2 NULL refs
        future = datetime.now(UTC) + timedelta(days=2)
        await conn.execute(
            text(
                "INSERT INTO pilot_entitlements (grant_id, user_id, tenant_id, capability_id, granted_by, created_at, expires_at, approval_ref) "
                "VALUES "
                "('grant_m1', 'user_m1', 'tenant_m', 'scada', 'admin', NOW(), :exp, 'ref_unique_1'), "
                "('grant_m2', 'user_m2', 'tenant_m', 'scada', 'admin', NOW(), :exp, NULL), "
                "('grant_m3', 'user_m3', 'tenant_m', 'scada', 'admin', NOW(), :exp, NULL);"
            ),
            {"exp": future},
        )

        # Run migration 022 upgrade
        await conn.run_sync(_run_migration_022_upgrade)

        # Confirm constraint now exists in pg_constraint
        res = await conn.execute(
            text(
                "SELECT conname, contype FROM pg_constraint "
                "WHERE conrelid = 'pilot_entitlements'::regclass "
                "AND conname = 'uq_pilot_entitlements_approval_ref';"
            )
        )
        rows = res.fetchall()
        assert len(rows) == 1
        contype_val = rows[0][1].decode("utf-8") if isinstance(rows[0][1], bytes) else str(rows[0][1])
        assert contype_val == "u"

        # Verify multiple NULLs are still allowed
        await conn.execute(
            text(
                "INSERT INTO pilot_entitlements (grant_id, user_id, tenant_id, capability_id, granted_by, created_at, expires_at, approval_ref) "
                "VALUES ('grant_m4', 'user_m4', 'tenant_m', 'scada', 'admin', NOW(), :exp, NULL);"
            ),
            {"exp": future},
        )

        # Verify duplicate non-null is strictly rejected by PostgreSQL constraint
        with pytest.raises(IntegrityError):
            await conn.execute(
                text(
                    "INSERT INTO pilot_entitlements (grant_id, user_id, tenant_id, capability_id, granted_by, created_at, expires_at, approval_ref) "
                    "VALUES ('grant_m5', 'user_m5', 'tenant_m', 'scada', 'admin', NOW(), :exp, 'ref_unique_1');"
                ),
                {"exp": future},
            )

    # Verify idempotency by running upgrade again on separate connection
    async with pg_engine.begin() as conn2:
        await conn2.run_sync(_run_migration_022_upgrade)


@pytest.mark.asyncio
async def test_alembic_migration_022_duplicate_preflight_fails_closed(pg_engine):
    """Test that pre-flight check halts migration if duplicate non-null approval_refs exist."""
    async with pg_engine.begin() as conn:
        # Drop constraint to simulate pre-022 state with dirty data
        await conn.execute(
            text("ALTER TABLE pilot_entitlements DROP CONSTRAINT IF EXISTS uq_pilot_entitlements_approval_ref;")
        )
        await conn.execute(text("DELETE FROM pilot_entitlements;"))

        future = datetime.now(UTC) + timedelta(days=2)
        # Insert two duplicate approval_refs
        await conn.execute(
            text(
                "INSERT INTO pilot_entitlements (grant_id, user_id, tenant_id, capability_id, granted_by, created_at, expires_at, approval_ref) "
                "VALUES "
                "('grant_d1', 'user_d1', 'tenant_d', 'scada', 'admin', NOW(), :exp, 'conflict_ref_99'), "
                "('grant_d2', 'user_d2', 'tenant_d', 'scada', 'admin', NOW(), :exp, 'conflict_ref_99');"
            ),
            {"exp": future},
        )

        with pytest.raises(RuntimeError) as excinfo:
            await conn.run_sync(_run_migration_022_upgrade)

        assert "MIGRATION_HALTED" in str(excinfo.value)
        assert "duplicate non-null" in str(excinfo.value)

        # Cleanup dirty data and re-apply constraint so database is clean for subsequent tests
        await conn.execute(text("DELETE FROM pilot_entitlements;"))
        await conn.run_sync(_run_migration_022_upgrade)


@pytest.mark.asyncio
async def test_alembic_migration_022_missing_table_fails_closed(pg_engine):
    """Test that migration halts if pilot_entitlements table is missing entirely."""
    async with pg_engine.begin() as conn:
        await conn.execute(text("CREATE SCHEMA IF NOT EXISTS test_isolated_schema;"))
        await conn.execute(text("SET search_path TO test_isolated_schema;"))

        with pytest.raises(RuntimeError) as excinfo:
            await conn.run_sync(_run_migration_022_upgrade)

        assert "MIGRATION_HALTED" in str(excinfo.value)
        assert "Table 'pilot_entitlements' does not exist" in str(excinfo.value)

        # Reset search_path
        await conn.execute(text("SET search_path TO public;"))
        await conn.execute(text("DROP SCHEMA test_isolated_schema CASCADE;"))


@pytest.mark.asyncio
async def test_postgresql_10_concurrent_contenders_maker_checker(pg_engine):
    """Test 10 concurrent contenders against real PostgreSQL with independent stores and connections."""
    session_factory = async_sessionmaker(pg_engine, expire_on_commit=False)

    tenant_id = f"tenant_pg_{uuid.uuid4().hex[:8]}"
    act_id = f"appr_pg_{uuid.uuid4().hex[:10]}"
    target_user_id = f"user_pg_{uuid.uuid4().hex[:8]}"
    future = datetime.now(UTC) + timedelta(days=2)

    action_args = {
        "purpose": "pilot_entitlement_grant",
        "capability_id": "scada",
        "target_user_id": target_user_id,
        "expires_at": future.isoformat(),
    }
    args_hash = compute_args_hash(action_args)

    # 1. Insert approved PendingAction
    async with session_factory() as session:
        async with session.begin():
            action = PendingAction(
                id=act_id,
                tool="pilot_entitlement_grant",
                tenant_id=tenant_id,
                session_id=f"sess_{uuid.uuid4().hex[:8]}",
                risk_class="critical",
                requested_by_user_id="requester_admin",
                requested_by_role="admin",
                decided_by_user_id="approver_admin",
                decided_by_role="admin",
                status="approved",
                args=action_args,
                args_hash=args_hash,
                expires_at=future,
            )
            session.add(action)

    # 2. Spawn 10 independent PilotEntitlementStore instances
    stores = [
        PilotEntitlementStore(engine=pg_engine, session_factory=session_factory)
        for _ in range(10)
    ]
    admin_user = CurrentUser(
        user_id="approver_admin",
        username="approver_admin",
        email="admin@example.com",
        role="admin",
        tenant_id=tenant_id,
    )

    async def attempt_grant(store_instance: PilotEntitlementStore):
        try:
            grant = await store_instance.issue_grant_async(
                admin_user=admin_user,
                user_id=target_user_id,
                tenant_id=tenant_id,
                capability_id="scada",
                expires_at=future,
                approval_ref=act_id,
            )
            return "SUCCESS", grant
        except Exception as exc:
            return "FAILED", str(exc)

    # Execute all 10 simultaneously
    results = await asyncio.gather(*(attempt_grant(s) for s in stores))

    successes = [r for r in results if r[0] == "SUCCESS"]
    failures = [r for r in results if r[0] == "FAILED"]

    assert len(successes) == 1, f"Expected exactly 1 success, got {len(successes)}: {results}"
    assert len(failures) == 9, f"Expected exactly 9 failures, got {len(failures)}: {results}"

    for _, err in failures:
        assert "MAKER_CHECKER_VIOLATION" in err, f"Expected MAKER_CHECKER_VIOLATION in failure, got: {err}"
        assert act_id in err

    # 3. Verify exactly 1 grant persisted in PostgreSQL
    async with session_factory() as session:
        grants_res = await session.execute(
            select(PilotEntitlement).where(PilotEntitlement.approval_ref == act_id)
        )
        persisted_grants = grants_res.scalars().all()
        assert len(persisted_grants) == 1
        assert persisted_grants[0].grant_id == successes[0][1].grant_id
        assert persisted_grants[0].approval_ref == act_id

        # Verify PendingAction is marked completed
        action_res = await session.execute(
            select(PendingAction).where(PendingAction.id == act_id)
        )
        final_action = action_res.scalar_one()
        assert final_action.status == "completed"

    # 4. Verify subsequent replay attempt is strictly rejected
    replay_store = PilotEntitlementStore(engine=pg_engine, session_factory=session_factory)
    with pytest.raises(PermissionError) as replay_exc:
        await replay_store.issue_grant_async(
            admin_user=admin_user,
            user_id=target_user_id,
            tenant_id=tenant_id,
            capability_id="digital_twin",
            expires_at=future,
            approval_ref=act_id,
        )
    assert "MAKER_CHECKER_VIOLATION" in str(replay_exc.value)
    assert "already been consumed" in str(replay_exc.value)


@pytest.mark.asyncio
async def test_postgresql_maker_checker_rollback_atomicity(pg_engine):
    """Test that if an error occurs during grant persistence, the PendingAction status change rolls back."""
    session_factory = async_sessionmaker(pg_engine, expire_on_commit=False)

    tenant_id = f"tenant_rb_{uuid.uuid4().hex[:8]}"
    act_id = f"appr_rb_{uuid.uuid4().hex[:10]}"
    target_user_id = f"user_rb_{uuid.uuid4().hex[:8]}"
    future = datetime.now(UTC) + timedelta(days=2)

    action_args = {
        "purpose": "pilot_entitlement_grant",
        "capability_id": "scada",
        "target_user_id": target_user_id,
        "expires_at": future.isoformat(),
    }
    args_hash = compute_args_hash(action_args)

    async with session_factory() as session:
        async with session.begin():
            action = PendingAction(
                id=act_id,
                tool="pilot_entitlement_grant",
                tenant_id=tenant_id,
                session_id=f"sess_{uuid.uuid4().hex[:8]}",
                risk_class="critical",
                requested_by_user_id="requester_admin",
                requested_by_role="admin",
                decided_by_user_id="approver_admin",
                decided_by_role="admin",
                status="approved",
                args=action_args,
                args_hash=args_hash,
                expires_at=future,
            )
            session.add(action)

    store = PilotEntitlementStore(engine=pg_engine, session_factory=session_factory)
    admin_user = CurrentUser(
        user_id="approver_admin",
        username="approver_admin",
        email="admin@example.com",
        role="admin",
        tenant_id=tenant_id,
    )

    from unittest.mock import patch

    # Trigger a fault right after update has run inside the transaction
    with patch("services.pilot_entitlements.PilotEntitlement", side_effect=RuntimeError("Simulated ORM persistence fault")):
        with pytest.raises(RuntimeError) as excinfo:
            await store.issue_grant_async(
                admin_user=admin_user,
                user_id=target_user_id,
                tenant_id=tenant_id,
                capability_id="scada",
                expires_at=future,
                approval_ref=act_id,
            )
        assert "Simulated ORM persistence fault" in str(excinfo.value)

    # Verify that PendingAction status was rolled back to 'approved' and NOT left as 'completed'
    async with session_factory() as session:
        action_res = await session.execute(
            select(PendingAction).where(PendingAction.id == act_id)
        )
        action_after = action_res.scalar_one()
        assert action_after.status == "approved", (
            f"Expected status to remain 'approved' after transaction rollback, got '{action_after.status}'"
        )
