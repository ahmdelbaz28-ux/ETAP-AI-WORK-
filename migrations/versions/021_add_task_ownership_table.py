"""Add engineering_task_ownership table for durable Celery task ownership.

Revision ID: 021_add_task_ownership
Revises: 020_add_pilot_entitlements
Create Date: 2026-11-11 14:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "021_add_task_ownership"
down_revision = "020_add_pilot_entitlements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "engineering_task_ownership" not in existing_tables:
        op.create_table(
            "engineering_task_ownership",
            sa.Column("task_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("user_role", sa.String(64), nullable=False, server_default=""),
            sa.Column("study_type", sa.String(64), nullable=False, server_default="unknown"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="accepted"),
            sa.Column("trace_id", sa.String(64), nullable=True),
            sa.Column("task_metadata", sa.Text(), nullable=True),
            sa.CheckConstraint("length(task_id) > 0", name="chk_task_ownership_id_nonempty"),
            sa.CheckConstraint("length(user_id) > 0", name="chk_task_ownership_user_nonempty"),
            sa.CheckConstraint("length(tenant_id) > 0", name="chk_task_ownership_tenant_nonempty"),
            sa.CheckConstraint("expires_at > created_at", name="chk_task_ownership_expiry"),
        )
        op.create_index(
            "ix_task_ownership_tenant_user",
            "engineering_task_ownership",
            ["tenant_id", "user_id"],
        )
        op.create_index(
            "ix_task_ownership_expires_at",
            "engineering_task_ownership",
            ["expires_at"],
        )
        op.create_index(
            "ix_task_ownership_status",
            "engineering_task_ownership",
            ["status"],
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "engineering_task_ownership" in existing_tables:
        op.drop_index("ix_task_ownership_status", table_name="engineering_task_ownership")
        op.drop_index("ix_task_ownership_expires_at", table_name="engineering_task_ownership")
        op.drop_index("ix_task_ownership_tenant_user", table_name="engineering_task_ownership")
        op.drop_table("engineering_task_ownership")

