"""Add account_status column to users table.

Revision ID: 024_add_account_status_to_users
Revises: 023_add_dual_control_audit_events_table
Create Date: 2026-11-24 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "024_add_account_status_to_users"
down_revision = "023_add_dual_control_audit_events_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "users" in existing_tables:
        existing_cols = [c.get("name") for c in inspector.get_columns("users")]
        if "account_status" not in existing_cols:
            with op.batch_alter_table("users") as batch_op:
                batch_op.add_column(
                    sa.Column(
                        "account_status",
                        sa.String(32),
                        nullable=False,
                        server_default="active",
                        index=True,
                    )
                )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "users" in existing_tables:
        existing_cols = [c.get("name") for c in inspector.get_columns("users")]
        if "account_status" in existing_cols:
            with op.batch_alter_table("users") as batch_op:
                batch_op.drop_column("account_status")
