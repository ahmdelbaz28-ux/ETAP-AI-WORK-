"""
tests/test_migration_022.py

Targeted tests for migration 022 (uq_pilot_entitlements_approval_ref) verification:
- Preflight failure on duplicates (including empty strings)
- Constraint verification on SQLite and PostgreSQL
- Fail-closed behavior on index collision
"""

from __future__ import annotations

import importlib
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa

migration_022 = importlib.import_module(
    "migrations.versions.022_add_unique_constraint_to_pilot_entitlements_approval_ref"
)

CONSTRAINT_NAME = migration_022.CONSTRAINT_NAME
TABLE_NAME = migration_022.TABLE_NAME
COLUMN_NAME = migration_022.COLUMN_NAME
upgrade = migration_022.upgrade


def test_migration_022_fails_closed_on_duplicate_approval_refs():
    """Verify migration 022 raises RuntimeError when duplicate approval_ref values exist."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                f"""
                CREATE TABLE {TABLE_NAME} (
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
        # Insert duplicate approval_ref
        conn.execute(
            sa.text(
                f"""
                INSERT INTO {TABLE_NAME} (grant_id, tenant_id, user_id, capability_id, granted_by, granted_at, expires_at, approval_ref)
                VALUES
                ('g1', 't1', 'u1', 'cap1', 'admin', '2026-01-01', '2026-01-02', 'APR_REF_DUP'),
                ('g2', 't1', 'u2', 'cap1', 'admin', '2026-01-01', '2026-01-02', 'APR_REF_DUP')
                """
            )
        )

        mock_op = MagicMock()
        mock_op.get_bind.return_value = conn

        with patch.object(migration_022, "op", mock_op):
            with pytest.raises(RuntimeError) as exc_info:
                upgrade()
            assert "MIGRATION_HALTED: Found 1 duplicate non-null 'approval_ref' values" in str(exc_info.value)


def test_migration_022_fails_closed_on_duplicate_empty_string_approval_refs():
    """Verify migration 022 raises RuntimeError when duplicate empty string approval_ref values exist."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                f"""
                CREATE TABLE {TABLE_NAME} (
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
        conn.execute(
            sa.text(
                f"""
                INSERT INTO {TABLE_NAME} (grant_id, tenant_id, user_id, capability_id, granted_by, granted_at, expires_at, approval_ref)
                VALUES
                ('g1', 't1', 'u1', 'cap1', 'admin', '2026-01-01', '2026-01-02', ''),
                ('g2', 't1', 'u2', 'cap1', 'admin', '2026-01-01', '2026-01-02', '')
                """
            )
        )

        mock_op = MagicMock()
        mock_op.get_bind.return_value = conn

        with patch.object(migration_022, "op", mock_op):
            with pytest.raises(RuntimeError) as exc_info:
                upgrade()
            assert "MIGRATION_HALTED: Found 1 duplicate non-null 'approval_ref' values" in str(exc_info.value)
            assert "ref='' count=2" in str(exc_info.value)


def test_migration_022_fails_closed_on_colliding_nonunique_index():
    """Verify migration 022 raises RuntimeError when a non-unique index with the same name exists."""
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                f"""
                CREATE TABLE {TABLE_NAME} (
                    grant_id VARCHAR(36) PRIMARY KEY,
                    tenant_id VARCHAR(64) NOT NULL,
                    user_id VARCHAR(64) NOT NULL,
                    capability_id VARCHAR(64) NOT NULL,
                    granted_by VARCHAR(64) NOT NULL,
                    granted_at TIMESTAMP NOT NULL,
                    expires_at TIMESTAMP NOT NULL,
                    approval_ref VARCHAR(128)
                )
                """
            )
        )
        # Create non-unique index with same name
        conn.execute(
            sa.text(
                f"CREATE INDEX {CONSTRAINT_NAME} ON {TABLE_NAME} ({COLUMN_NAME})"
            )
        )

        mock_op = MagicMock()
        mock_op.get_bind.return_value = conn

        with patch.object(migration_022, "op", mock_op):
            with pytest.raises(RuntimeError) as exc_info:
                upgrade()
            assert "MIGRATION_HALTED: An index named 'uq_pilot_entitlements_approval_ref' already exists" in str(exc_info.value)
