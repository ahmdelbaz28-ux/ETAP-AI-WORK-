"""Add unique constraint to pilot_entitlements.approval_ref for atomic maker-checker guarantee.

Revision ID: 022_add_uq_pilot_entitlements_approval_ref
Revises: 021_add_task_ownership
Create Date: 2026-11-15 13:30:00.000000
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

logger = logging.getLogger("alembic.runtime.migration")

revision = "022_add_uq_pilot_entitlements_approval_ref"
down_revision = "021_add_task_ownership"
branch_labels = None
depends_on = None

CONSTRAINT_NAME = "uq_pilot_entitlements_approval_ref"
TABLE_NAME = "pilot_entitlements"
COLUMN_NAME = "approval_ref"


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    # 0. Ensure alembic_version.version_num is at least VARCHAR(64) before Alembic stamps this revision.
    # Revision ID '022_add_uq_pilot_entitlements_approval_ref' is 42 chars; default Alembic column is VARCHAR(32).
    # Check table existence first so querying a clean isolated schema without alembic_version does not abort PG tx.
    if "alembic_version" in existing_tables:
        if conn.dialect.name == "postgresql":
            conn.execute(sa.text("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(64)"))
        elif conn.dialect.name != "sqlite":
            conn.execute(sa.text("ALTER TABLE alembic_version MODIFY version_num VARCHAR(64)"))

    if TABLE_NAME not in existing_tables:
        msg = f"MIGRATION_HALTED: Table '{TABLE_NAME}' does not exist. Cannot apply unique constraint '{CONSTRAINT_NAME}'."
        logger.critical(msg)
        raise RuntimeError(msg)

    # 1. Pre-flight check: scan for duplicate non-null approval references (including empty strings).
    # Fail-closed without auto-modifying or deleting conflicting data.
    dup_check_sql = sa.text(
        f"SELECT {COLUMN_NAME}, count(*) as cnt "
        f"FROM {TABLE_NAME} "
        f"WHERE {COLUMN_NAME} IS NOT NULL "
        f"GROUP BY {COLUMN_NAME} "
        f"HAVING count(*) > 1"
    )
    duplicates = conn.execute(dup_check_sql).fetchall()
    if duplicates:
        sanitized_details = [
            f"ref='{str(row[0])[:8]}...' count={row[1]}" if row[0] else f"ref='' count={row[1]}"
            for row in duplicates
        ]
        msg = (
            f"MIGRATION_HALTED: Found {len(duplicates)} duplicate non-null '{COLUMN_NAME}' values "
            f"in table '{TABLE_NAME}'. Cannot safely apply unique constraint '{CONSTRAINT_NAME}'. "
            f"Conflicting records (sanitized): {', '.join(sanitized_details)}. "
            f"Manual investigation and resolution strictly required."
        )
        logger.critical(msg)
        raise RuntimeError(msg)

    # 2. Check if constraint or index already exists with strict attribute validation
    has_valid_unique = False

    # 2a. Check existing unique constraints
    for uc in inspector.get_unique_constraints(TABLE_NAME):
        uc_name = uc.get("name")
        uc_cols = uc.get("column_names") or []
        if uc_name == CONSTRAINT_NAME or uc_cols == [COLUMN_NAME]:
            if uc_cols == [COLUMN_NAME]:
                logger.info("Unique constraint '%s' on column '%s' already exists on '%s'.", uc_name, COLUMN_NAME, TABLE_NAME)
                has_valid_unique = True
                break
            else:
                msg = (
                    f"MIGRATION_HALTED: Existing unique constraint '{uc_name}' on '{TABLE_NAME}' "
                    f"covers columns {uc_cols}, expected strictly ['{COLUMN_NAME}']."
                )
                logger.critical(msg)
                raise RuntimeError(msg)

    # 2b. Check existing indexes for name collision or matching uniqueness
    if not has_valid_unique:
        for idx in inspector.get_indexes(TABLE_NAME):
            idx_name = idx.get("name")
            idx_unique = bool(idx.get("unique"))
            idx_cols = idx.get("column_names") or []
            if idx_name == CONSTRAINT_NAME:
                if idx_unique and idx_cols == [COLUMN_NAME]:
                    logger.info("Unique index '%s' on column '%s' already exists on '%s'.", idx_name, COLUMN_NAME, TABLE_NAME)
                    has_valid_unique = True
                    break
                else:
                    msg = (
                        f"MIGRATION_HALTED: An index named '{idx_name}' already exists on '{TABLE_NAME}' "
                        f"but is invalid: unique={idx_unique} (expected True), columns={idx_cols} (expected ['{COLUMN_NAME}']). "
                        f"Cannot safely create unique constraint '{CONSTRAINT_NAME}'."
                    )
                    logger.critical(msg)
                    raise RuntimeError(msg)
            elif idx_unique and idx_cols == [COLUMN_NAME]:
                logger.info("Unique index '%s' covering column '%s' already exists on '%s'.", idx_name, COLUMN_NAME, TABLE_NAME)
                has_valid_unique = True
                break

    if has_valid_unique:
        return

    # 3. Create unique constraint (dialect-aware: SQLite requires batch mode, PostgreSQL uses native DDL)
    logger.info("Applying unique constraint '%s' to '%s'.", CONSTRAINT_NAME, TABLE_NAME)
    is_sqlite = (conn.dialect.name == "sqlite")
    try:
        if is_sqlite:
            with op.batch_alter_table(TABLE_NAME) as batch_op:
                batch_op.create_unique_constraint(CONSTRAINT_NAME, [COLUMN_NAME])
        else:
            op.create_unique_constraint(CONSTRAINT_NAME, TABLE_NAME, [COLUMN_NAME])
        logger.info("Successfully applied unique constraint '%s' to '%s'.", CONSTRAINT_NAME, TABLE_NAME)
    except Exception as exc:
        logger.critical(
            "MIGRATION_HALTED: Failed to apply unique constraint '%s' to '%s': %s",
            CONSTRAINT_NAME,
            TABLE_NAME,
            exc,
        )
        raise


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if TABLE_NAME in existing_tables:
        existing_unique_constraints = {
            c.get("name") for c in inspector.get_unique_constraints(TABLE_NAME) if c.get("name")
        }
        if CONSTRAINT_NAME in existing_unique_constraints:
            logger.info("Dropping unique constraint '%s' from '%s'.", CONSTRAINT_NAME, TABLE_NAME)
            is_sqlite = (conn.dialect.name == "sqlite")
            if is_sqlite:
                with op.batch_alter_table(TABLE_NAME) as batch_op:
                    batch_op.drop_constraint(CONSTRAINT_NAME, type_="unique")
            else:
                op.drop_constraint(CONSTRAINT_NAME, TABLE_NAME, type_="unique")

