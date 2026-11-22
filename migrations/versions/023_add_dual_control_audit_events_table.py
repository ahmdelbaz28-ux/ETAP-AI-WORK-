"""Add dual_control_audit_events table for durable append-only cryptographic audit trail.

Revision ID: 023_add_dual_control_audit_events_table
Revises: 022_add_uq_pilot_entitlements_approval_ref
Create Date: 2026-11-18 09:15:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "023_add_dual_control_audit_events_table"
down_revision = "022_add_uq_pilot_entitlements_approval_ref"
branch_labels = None
depends_on = None

TABLE_NAME = "dual_control_audit_events"


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if TABLE_NAME not in existing_tables:
        op.create_table(
            TABLE_NAME,
            sa.Column("event_id", sa.String(64), primary_key=True),
            sa.Column("request_id", sa.String(64), nullable=False),
            sa.Column("tenant_id", sa.String(64), nullable=True),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("actor_user_id", sa.String(64), nullable=False),
            sa.Column("actor_role", sa.String(32), nullable=True),
            sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("previous_hash", sa.String(64), nullable=False, server_default=""),
            sa.Column("event_hash", sa.String(64), nullable=False),
            sa.Column("details", sa.JSON(), nullable=True),
        )
        op.create_index("ix_dual_control_audit_events_request_id", TABLE_NAME, ["request_id"])
        op.create_index("ix_dual_control_audit_events_tenant_id", TABLE_NAME, ["tenant_id"])
        op.create_index("ix_dual_control_audit_events_event_type", TABLE_NAME, ["event_type"])
        op.create_index("ix_dual_control_audit_events_timestamp", TABLE_NAME, ["timestamp"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if TABLE_NAME in existing_tables:
        op.drop_table(TABLE_NAME)
