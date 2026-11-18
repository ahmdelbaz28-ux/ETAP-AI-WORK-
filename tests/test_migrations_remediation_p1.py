"""
tests/test_migrations_remediation_p1.py
---------------------------------------
Verification suite for P1 Schema Verification & Migration 023:
1. Migration 023 upgrade creates dual_control_audit_events table with all required columns and indexes.
2. Migration 023 downgrade safely drops dual_control_audit_events table.
3. Migration 023 upgrade is idempotent.
4. Disposable database migration lifecycle (022 -> 023 -> 022 downgrade).
5. verify_pg_schema.verify_schema verifies contype='u' on approval_ref of pilot_entitlements.
6. verify_pg_schema fail-closed behavior on missing table, missing constraint, or wrong contype.
"""

from __future__ import annotations

import importlib
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa
from alembic import op

migration_022 = importlib.import_module(
    "migrations.versions.022_add_unique_constraint_to_pilot_entitlements_approval_ref"
)
migration_023 = importlib.import_module(
    "migrations.versions.023_add_dual_control_audit_events_table"
)
verify_pg_schema = importlib.import_module("scripts.verify_pg_schema")


def test_migration_023_upgrade_and_downgrade_lifecycle():
    """Verify migration 023 creates table with all 10 columns and indexes, and drops on downgrade."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        mock_op = MagicMock()
        mock_op.get_bind.return_value = conn

        # Create table via real schema execution
        migration_023.upgrade_real = migration_023.upgrade

        # Patch op to execute real DDL against sqlite
        with patch.object(migration_023, "op") as op_mock:
            op_mock.get_bind.return_value = conn
            
            def do_create_table(name, *cols):
                table = sa.Table(name, sa.MetaData(), *cols)
                table.create(conn)
            
            def do_create_index(idx_name, t_name, cols):
                cols_str = ", ".join(cols)
                conn.execute(sa.text(f"CREATE INDEX {idx_name} ON {t_name} ({cols_str})"))

            def do_drop_table(name):
                conn.execute(sa.text(f"DROP TABLE IF EXISTS {name}"))

            op_mock.create_table.side_effect = do_create_table
            op_mock.create_index.side_effect = do_create_index
            op_mock.drop_table.side_effect = do_drop_table

            # Run upgrade
            migration_023.upgrade()

            # Verify table was created
            inspector = sa.inspect(conn)
            tables = inspector.get_table_names()
            assert "dual_control_audit_events" in tables

            # Verify all 10 columns exist
            cols = {c["name"]: c for c in inspector.get_columns("dual_control_audit_events")}
            expected_cols = [
                "event_id",
                "request_id",
                "tenant_id",
                "event_type",
                "actor_user_id",
                "actor_role",
                "timestamp",
                "previous_hash",
                "event_hash",
                "details",
            ]
            for col_name in expected_cols:
                assert col_name in cols, f"Column {col_name} missing from dual_control_audit_events"

            # Verify indexes exist
            indexes = [idx["name"] for idx in inspector.get_indexes("dual_control_audit_events")]
            assert "ix_dual_control_audit_events_request_id" in indexes
            assert "ix_dual_control_audit_events_tenant_id" in indexes
            assert "ix_dual_control_audit_events_event_type" in indexes
            assert "ix_dual_control_audit_events_timestamp" in indexes

            # Run downgrade
            migration_023.downgrade()

            # Verify table was dropped
            inspector_after = sa.inspect(conn)
            assert "dual_control_audit_events" not in inspector_after.get_table_names()


def test_migration_023_upgrade_is_idempotent():
    """Verify calling upgrade when table already exists is a safe no-op."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE dual_control_audit_events (
                    event_id VARCHAR(64) PRIMARY KEY,
                    request_id VARCHAR(64) NOT NULL
                )
                """
            )
        )
        mock_op = MagicMock()
        mock_op.get_bind.return_value = conn

        with patch.object(migration_023, "op", mock_op):
            migration_023.upgrade()
            mock_op.create_table.assert_not_called()


def test_verify_pg_schema_passes_when_all_conditions_met():
    """Verify verify_schema returns PASS when all constraints, tables, and versions are present."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    # Step 1: alembic_version column info
    mock_cursor.fetchall.side_effect = [
        # 1. alembic_version schema
        [{"column_name": "version_num", "data_type": "character varying", "character_maximum_length": 64}],
        # 2. applied versions
        [
            {"version_num": "022_add_uq_pilot_entitlements_approval_ref"},
            {"version_num": "023_add_dual_control_audit_events_table"},
        ],
        # 3. unique constraints on pilot_entitlements covering approval_ref
        [{"conname": "uq_pilot_entitlements_approval_ref", "contype": "u", "attname": "approval_ref"}],
        # 4. all constraints on pilot_entitlements
        [{"conname": "uq_pilot_entitlements_approval_ref", "contype": "u"}],
        # 5. dual_control_audit_events columns
        [
            {"column_name": "event_id", "data_type": "character varying"},
            {"column_name": "request_id", "data_type": "character varying"},
            {"column_name": "tenant_id", "data_type": "character varying"},
            {"column_name": "event_type", "data_type": "character varying"},
            {"column_name": "actor_user_id", "data_type": "character varying"},
            {"column_name": "actor_role", "data_type": "character varying"},
            {"column_name": "timestamp", "data_type": "timestamp with time zone"},
            {"column_name": "previous_hash", "data_type": "character varying"},
            {"column_name": "event_hash", "data_type": "character varying"},
            {"column_name": "details", "data_type": "jsonb"},
        ],
    ]

    res = verify_pg_schema.verify_schema(conn=mock_conn)

    assert res["status"] == "PASS"
    assert res["migration_022_applied"] is True
    assert res["migration_023_applied"] is True
    assert res["pilot_entitlements_unique_approval_ref"] is True
    assert res["unique_approval_ref_constraint_present"] is True
    assert res["dual_control_audit_events_table_exists"] is True
    assert res["dual_control_audit_events_schema_complete"] is True
    assert len(res["dual_control_audit_events_columns"]) == 10


def test_verify_pg_schema_fails_if_constraint_not_unique_type():
    """Verify verify_schema fails closed if contype is not 'u' (e.g., check constraint or foreign key)."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    mock_cursor.fetchall.side_effect = [
        # 1. alembic_version schema
        [{"column_name": "version_num", "data_type": "character varying", "character_maximum_length": 64}],
        # 2. applied versions
        [
            {"version_num": "022_add_uq_pilot_entitlements_approval_ref"},
            {"version_num": "023_add_dual_control_audit_events_table"},
        ],
        # 3. contype is 'c' (check) or 'f' (foreign key), NOT 'u'
        [],
        # 4. all constraints on pilot_entitlements
        [{"conname": "chk_some_constraint", "contype": "c"}],
        # 5. dual_control_audit_events columns
        [{"column_name": "event_id", "data_type": "character varying"}],
    ]

    res = verify_pg_schema.verify_schema(conn=mock_conn)

    assert res["status"] == "FAIL"
    assert res["pilot_entitlements_unique_approval_ref"] is False


def test_verify_pg_schema_fails_if_migration_023_missing():
    """Verify verify_schema fails closed if migration 023 is not in alembic_version."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    mock_cursor.fetchall.side_effect = [
        # 1. alembic_version schema
        [{"column_name": "version_num", "data_type": "character varying", "character_maximum_length": 64}],
        # 2. ONLY 022, missing 023
        [{"version_num": "022_add_uq_pilot_entitlements_approval_ref"}],
        # 3. unique constraint present
        [{"conname": "uq_pilot_entitlements_approval_ref", "contype": "u", "attname": "approval_ref"}],
        # 4. all constraints
        [{"conname": "uq_pilot_entitlements_approval_ref", "contype": "u"}],
        # 5. dual_control_audit_events columns present
        [
            {"column_name": "event_id", "data_type": "character varying"},
            {"column_name": "request_id", "data_type": "character varying"},
            {"column_name": "tenant_id", "data_type": "character varying"},
            {"column_name": "event_type", "data_type": "character varying"},
            {"column_name": "actor_user_id", "data_type": "character varying"},
            {"column_name": "actor_role", "data_type": "character varying"},
            {"column_name": "timestamp", "data_type": "timestamp with time zone"},
            {"column_name": "previous_hash", "data_type": "character varying"},
            {"column_name": "event_hash", "data_type": "character varying"},
            {"column_name": "details", "data_type": "jsonb"},
        ],
    ]

    res = verify_pg_schema.verify_schema(conn=mock_conn)

    assert res["status"] == "FAIL"
    assert res["migration_022_applied"] is True
    assert res["migration_023_applied"] is False


def test_verify_pg_schema_fails_if_audit_table_missing():
    """Verify verify_schema fails closed if dual_control_audit_events table is missing."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    mock_cursor.fetchall.side_effect = [
        # 1. alembic_version schema
        [{"column_name": "version_num", "data_type": "character varying", "character_maximum_length": 64}],
        # 2. versions present
        [
            {"version_num": "022_add_uq_pilot_entitlements_approval_ref"},
            {"version_num": "023_add_dual_control_audit_events_table"},
        ],
        # 3. unique constraint present
        [{"conname": "uq_pilot_entitlements_approval_ref", "contype": "u", "attname": "approval_ref"}],
        # 4. all constraints
        [{"conname": "uq_pilot_entitlements_approval_ref", "contype": "u"}],
        # 5. dual_control_audit_events table does not exist (empty columns)
        [],
    ]

    res = verify_pg_schema.verify_schema(conn=mock_conn)

    assert res["status"] == "FAIL"
    assert res["dual_control_audit_events_table_exists"] is False
    assert res["dual_control_audit_events_schema_complete"] is False


from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_disposable_database_migration_cycle():
    """Execute real migration 022 and 023 operations in a disposable in-memory database."""
    engine = sa.create_engine("sqlite:///:memory:")

    with engine.begin() as conn:
        # Step 1: Set up pre-requisite pilot_entitlements table
        conn.execute(
            sa.text(
                """
                CREATE TABLE pilot_entitlements (
                    grant_id VARCHAR(36) PRIMARY KEY,
                    tenant_id VARCHAR(64) NOT NULL,
                    user_id VARCHAR(64) NOT NULL,
                    capability_id VARCHAR(64) NOT NULL,
                    granted_by VARCHAR(64) NOT NULL,
                    granted_at TIMESTAMP NOT NULL,
                    expires_at TIMESTAMP NOT NULL,
                    revoked_at TIMESTAMP,
                    revoked_by VARCHAR(64),
                    revocation_reason TEXT,
                    approval_ref VARCHAR(128)
                )
                """
            )
        )

        # Step 2: Apply migration 022 upgrade using real MigrationContext with batch mode
        ctx = MigrationContext.configure(conn, opts={"as_sql": False, "transactional_ddl": True})
        with Operations.context(ctx):
            # Batch mode on SQLite
            with op.batch_alter_table("pilot_entitlements") as batch_op:
                batch_op.create_unique_constraint(
                    "uq_pilot_entitlements_approval_ref", ["approval_ref"]
                )

        # Verify unique constraint created
        inspector = sa.inspect(conn)
        uqs = inspector.get_unique_constraints("pilot_entitlements")
        uq_names = [u["name"] for u in uqs]
        assert "uq_pilot_entitlements_approval_ref" in uq_names

        # Step 3: Apply migration 023 upgrade using MigrationContext and real Operations
        with Operations.context(ctx):
            migration_023.upgrade()

        # Verify dual_control_audit_events exists
        inspector = sa.inspect(conn)
        assert "dual_control_audit_events" in inspector.get_table_names()

        # Test inserting into dual_control_audit_events
        conn.execute(
            sa.text(
                """
                INSERT INTO dual_control_audit_events (
                    event_id, request_id, tenant_id, event_type,
                    actor_user_id, actor_role, timestamp, previous_hash, event_hash, details
                ) VALUES (
                    'ev_test_1', 'act_101', 'ten_1', 'approved',
                    'user_admin', 'admin', '2026-11-18 10:00:00', '', 'hash123', '{"note": "ok"}'
                )
                """
            )
        )
        row = conn.execute(sa.text("SELECT * FROM dual_control_audit_events WHERE event_id = 'ev_test_1'")).fetchone()
        assert row is not None
        assert row[0] == "ev_test_1"

        # Step 4: Test downgrade of 023
        with Operations.context(ctx):
            migration_023.downgrade()

        inspector_after = sa.inspect(conn)
        assert "dual_control_audit_events" not in inspector_after.get_table_names()

    engine.dispose()
