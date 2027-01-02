"""Scope equipment library items to the tenant of their creator.

Owner decision, closed beta (2027-01-02), item 2: every route the UI calls gets an explicit
permission rule WITH tenant isolation. The equipment library had none: any permitted user could
read, change or delete every row. This migration adds ``equipment.tenant_id`` and backfills it
from the tenant of the creating user; rows whose creator has no tenant stay NULL and are visible
to administrators only (api/equipment.py).

Additive and idempotent: the column is added only when it is missing; the backfill is a plain
UPDATE ... FROM that is safe to re-run.
Revision ID: 032_add_tenant_to_equipment
Revises: 031_add_revoked_at_to_invitations
Create Date: 2027-01-02 08:00:00.000000
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

revision = "032_add_tenant_to_equipment"
down_revision = "031_add_revoked_at_to_invitations"
branch_labels = None
depends_on = None

logger = logging.getLogger("migrations.032_add_tenant_to_equipment")


def _inspector():
    return sa.inspect(op.get_bind())


def _table_exists() -> bool:
    return _inspector().has_table("equipment")


def _has_column() -> bool:
    return any(col["name"] == "tenant_id" for col in _inspector().get_columns("equipment"))


def upgrade() -> None:
    if not _table_exists():
        # the application creates the equipment table from the model (which already carries
        # tenant_id); a database that has not started the application yet has nothing to migrate
        logger.info("032: equipment table does not exist yet — nothing to migrate")
        return
    if not _has_column():
        op.add_column("equipment", sa.Column("tenant_id", sa.String(length=36), nullable=True))
        op.create_index("ix_equipment_tenant_id", "equipment", ["tenant_id"])
    else:
        logger.info("032: equipment.tenant_id already present — backfill only")
    op.execute(
        "UPDATE equipment SET tenant_id = users.tenant_id FROM users "
        "WHERE equipment.created_by = users.id AND equipment.tenant_id IS NULL"
    )


def downgrade() -> None:
    if _table_exists() and _has_column():
        op.drop_index("ix_equipment_tenant_id", table_name="equipment")
        op.drop_column("equipment", "tenant_id")
