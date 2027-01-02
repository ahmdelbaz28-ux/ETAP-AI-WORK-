"""tests/test_migration_031.py — invitations.revoked_at is added additively and idempotently."""
from __future__ import annotations

import importlib

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

migration_031 = importlib.import_module("migrations.versions.031_add_revoked_at_to_invitations")


def test_migration_031_upgrade_adds_the_column_once_and_downgrade_removes_it():
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                """
                CREATE TABLE invitations (
                    id VARCHAR(36) PRIMARY KEY,
                    token_hash VARCHAR(64) NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    tenant_id VARCHAR(36) NOT NULL,
                    role VARCHAR(32) NOT NULL,
                    created_by VARCHAR(36) NOT NULL,
                    expires_at DATETIME NOT NULL,
                    used_at DATETIME,
                    created_at DATETIME NOT NULL
                )
                """
            )
        )
        conn.execute(sa.text("INSERT INTO invitations VALUES ('i1', 'h', 'a@b.org', 't', 'engineer', 'admin', '2099-01-01', NULL, '2027-01-01')"))
        ctx = MigrationContext.configure(conn)
        migration_031.op = Operations(ctx)
        migration_031.upgrade()
        columns = {c["name"]: c for c in sa.inspect(conn).get_columns("invitations")}
        assert "revoked_at" in columns and columns["revoked_at"]["nullable"] is True
        # a second run (a database that already has the column) changes nothing
        migration_031.upgrade()
        assert [c["name"] for c in sa.inspect(conn).get_columns("invitations")].count("revoked_at") == 1
        # the existing row is untouched and reads back as not revoked
        row = conn.execute(sa.text("SELECT email, revoked_at FROM invitations WHERE id = 'i1'")).fetchone()
        assert tuple(row) == ("a@b.org", None)
        migration_031.downgrade()
        assert "revoked_at" not in {c["name"] for c in sa.inspect(conn).get_columns("invitations")}
