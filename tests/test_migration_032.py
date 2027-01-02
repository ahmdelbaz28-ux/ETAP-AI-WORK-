"""tests/test_migration_032.py — equipment.tenant_id is added additively and backfilled."""
from __future__ import annotations

import importlib

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

migration_032 = importlib.import_module("migrations.versions.032_add_tenant_to_equipment")


def _database():
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36))"))
        conn.execute(
            sa.text(
                """
                CREATE TABLE equipment (
                    id VARCHAR(36) PRIMARY KEY,
                    name VARCHAR(255) NOT NULL,
                    created_by VARCHAR(36) NOT NULL
                )
                """
            )
        )
        conn.execute(sa.text("INSERT INTO users VALUES ('u-a', 't-a'), ('u-b', 't-b'), ('u-none', NULL)"))
        conn.execute(sa.text("INSERT INTO equipment VALUES ('e1', 'A', 'u-a'), ('e2', 'B', 'u-b'), ('e3', 'N', 'u-none')"))
    return engine


def test_migration_032_adds_the_column_and_backfills_each_row_from_its_creator():
    engine = _database()
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        migration_032.op = Operations(ctx)
        migration_032.upgrade()
        columns = {c["name"]: c for c in sa.inspect(conn).get_columns("equipment")}
        assert "tenant_id" in columns and columns["tenant_id"]["nullable"] is True
        rows = dict(conn.execute(sa.text("SELECT id, tenant_id FROM equipment")).fetchall())
        assert rows == {"e1": "t-a", "e2": "t-b", "e3": None}
        # a second run changes nothing (idempotent) and keeps a tenant that was set later
        conn.execute(sa.text("UPDATE equipment SET tenant_id = 't-moved' WHERE id = 'e1'"))
        migration_032.upgrade()
        rows = dict(conn.execute(sa.text("SELECT id, tenant_id FROM equipment")).fetchall())
        assert rows == {"e1": "t-moved", "e2": "t-b", "e3": None}
        migration_032.downgrade()
        assert "tenant_id" not in {c["name"] for c in sa.inspect(conn).get_columns("equipment")}


def test_migration_032_is_a_no_op_before_the_application_created_the_table():
    engine = sa.create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36))"))
        ctx = MigrationContext.configure(conn)
        migration_032.op = Operations(ctx)
        migration_032.upgrade()  # no equipment table: nothing to migrate, no error
        migration_032.downgrade()
        assert not sa.inspect(conn).has_table("equipment")
