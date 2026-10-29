"""Add feature_flags table for durable runtime flag persistence.

Revision ID: 017_feature_flags
Revises: 016_snapshot_components
Create Date: 2026-10-29 16:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "017_feature_flags"
down_revision = "016_snapshot_components"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "feature_flags" not in existing_tables:
        op.create_table(
            "feature_flags",
            sa.Column("key", sa.String(64), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, default=False),
            sa.Column("status", sa.String(32), nullable=False, default="beta"),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("rollout_percentage", sa.Integer(), nullable=False, default=0),
            sa.Column("allow_list", sa.JSON(), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_by", sa.String(64), nullable=True),
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "feature_flags" in existing_tables:
        op.drop_table("feature_flags")
