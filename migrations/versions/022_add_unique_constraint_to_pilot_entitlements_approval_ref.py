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

    if TABLE_NAME not in existing_tables:
        logger.info("Table '%s' does not exist yet; skipping constraint addition.", TABLE_NAME)
        return

    # 1. Pre-flight check: scan for duplicate non-null approval references.
    # Fail-closed without auto-modifying or deleting conflicting data.
    dup_check_sql = sa.text(
        f"SELECT {COLUMN_NAME}, count(*) as cnt "
        f"FROM {TABLE_NAME} "
        f"WHERE {COLUMN_NAME} IS NOT NULL AND {COLUMN_NAME} != '' "
        f"GROUP BY {COLUMN_NAME} "
        f"HAVING count(*) > 1"
    )
    duplicates = conn.execute(dup_check_sql).fetchall()
    if duplicates:
        details = [f"ref='{row[0]}' count={row[1]}" for row in duplicates]
        msg = (
            f"MIGRATION_HALTED: Found {len(duplicates)} duplicate non-null '{COLUMN_NAME}' values "
            f"in table '{TABLE_NAME}'. Cannot safely apply unique constraint '{CONSTRAINT_NAME}'. "
            f"Conflicting records: {', '.join(details)}. "
            f"Manual investigation and resolution strictly required."
        )
        logger.critical(msg)
        raise RuntimeError(msg)

    # 2. Check if constraint already exists
    existing_constraints = [c["name"] for c in inspector.get_unique_constraints(TABLE_NAME)]
    if CONSTRAINT_NAME in existing_constraints:
        logger.info("Unique constraint '%s' already exists on '%s'.", CONSTRAINT_NAME, TABLE_NAME)
        return

    # 3. Create unique constraint
    logger.info("Applying unique constraint '%s' to '%s'.", CONSTRAINT_NAME, TABLE_NAME)
    with op.batch_alter_table(TABLE_NAME) as batch_op:
        batch_op.create_unique_constraint(CONSTRAINT_NAME, [COLUMN_NAME])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if TABLE_NAME in existing_tables:
        existing_constraints = [c["name"] for c in inspector.get_unique_constraints(TABLE_NAME)]
        if CONSTRAINT_NAME in existing_constraints:
            logger.info("Dropping unique constraint '%s' from '%s'.", CONSTRAINT_NAME, TABLE_NAME)
            with op.batch_alter_table(TABLE_NAME) as batch_op:
                batch_op.drop_constraint(CONSTRAINT_NAME, type_="unique")

