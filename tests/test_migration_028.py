"""Targeted verification tests for migration 028 (sync RBAC ORM columns) and 022 hardening."""

from __future__ import annotations

import importlib

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

migration_022 = importlib.import_module(
    "migrations.versions.022_add_unique_constraint_to_pilot_entitlements_approval_ref"
)
migration_028 = importlib.import_module("migrations.versions.028_sync_rbac_orm_columns")


def test_migration_028_upgrade_idempotent_and_downgrade():
    """Verify migration 028 adds missing RBAC ORM columns, is idempotent, and downgrades cleanly."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE roles (
                    id VARCHAR(36) PRIMARY KEY,
                    name VARCHAR(64) NOT NULL,
                    description VARCHAR(255),
                    created_at DATETIME
                )
                """
            )
        )
        conn.execute(
            sa.text(
                """
                CREATE TABLE permissions (
                    id VARCHAR(36) PRIMARY KEY,
                    resource VARCHAR(64) NOT NULL,
                    action VARCHAR(64) NOT NULL,
                    description VARCHAR(255)
                )
                """
            )
        )

        ctx = MigrationContext.configure(conn)
        orig_op = migration_028.op
        migration_028.op = Operations(ctx)
        try:
            migration_028.upgrade()
            insp = sa.inspect(conn)
            role_cols = {c["name"] for c in insp.get_columns("roles")}
            perm_cols = {c["name"] for c in insp.get_columns("permissions")}
            assert {"is_system", "updated_at"}.issubset(role_cols)
            assert "created_at" in perm_cols

            # Re-running upgrade when all columns already exist must be a safe no-op
            migration_028.upgrade()

            # Downgrade must remove added columns cleanly
            migration_028.downgrade()
            insp_after = sa.inspect(conn)
            role_cols_after = {c["name"] for c in insp_after.get_columns("roles")}
            perm_cols_after = {c["name"] for c in insp_after.get_columns("permissions")}
            assert "is_system" not in role_cols_after
            assert "updated_at" not in role_cols_after
            assert "created_at" not in perm_cols_after

            # Re-running downgrade when already absent must also be a safe no-op
            migration_028.downgrade()
        finally:
            migration_028.op = orig_op


def test_migration_028_noop_when_rbac_tables_absent():
    """Verify migration 028 upgrade/downgrade do not error when RBAC tables do not exist."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        orig_op = migration_028.op
        migration_028.op = Operations(ctx)
        try:
            migration_028.upgrade()
            migration_028.downgrade()
        finally:
            migration_028.op = orig_op


def test_migration_022_adds_constraint_on_valid_sqlite_table_without_alembic_version():
    """Verify migration 022 runs preflight and upgrades cleanly even when alembic_version is absent."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                f"""
                CREATE TABLE {migration_022.TABLE_NAME} (
                    grant_id VARCHAR(36) PRIMARY KEY,
                    tenant_id VARCHAR(64) NOT NULL,
                    user_id VARCHAR(64) NOT NULL,
                    capability_id VARCHAR(64) NOT NULL,
                    granted_by VARCHAR(64) NOT NULL,
                    granted_at DATETIME NOT NULL,
                    expires_at DATETIME NOT NULL,
                    revoked_at DATETIME,
                    revoked_by VARCHAR(64),
                    revocation_reason TEXT,
                    approval_ref VARCHAR(128)
                )
                """
            )
        )
        ctx = MigrationContext.configure(conn)
        orig_op = migration_022.op
        migration_022.op = Operations(ctx)
        try:
            migration_022.upgrade()
        finally:
            migration_022.op = orig_op
