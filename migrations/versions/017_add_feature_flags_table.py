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
            sa.Column("enabled", sa.Boolean(), nullable=False, default=False, server_default=sa.text("false")),
            sa.Column("status", sa.String(32), nullable=False, default="beta", server_default="beta"),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("rollout_percentage", sa.Integer(), nullable=False, default=0, server_default="0"),
            sa.Column("allow_list", sa.JSON(), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_by", sa.String(64), nullable=True),
        )
    else:
        existing_cols = {col["name"] for col in inspector.get_columns("feature_flags")}
        pk_constraint = inspector.get_pk_constraint("feature_flags")
        pk_cols = set(pk_constraint.get("constrained_columns") or [])

        # Check row count safely
        try:
            row_count = conn.execute(sa.text("SELECT count(*) FROM feature_flags")).scalar() or 0
        except Exception:
            row_count = 0

        # Validate required primary key structure
        has_key_col = "key" in existing_cols
        has_key_pk = "key" in pk_cols

        if not has_key_col or not has_key_pk:
            if row_count > 0:
                raise RuntimeError(
                    f"Migration 017 failed: existing 'feature_flags' table contains {row_count} rows but lacks "
                    f"required 'key' primary-key structure (key_col={has_key_col}, key_pk={has_key_pk}). "
                    f"Refusing destructive drop/recreate to prevent data loss."
                )
            # Empty table without required key column/PK constraint: drop and recreate with proper structure
            op.drop_table("feature_flags")
            op.create_table(
                "feature_flags",
                sa.Column("key", sa.String(64), primary_key=True),
                sa.Column("enabled", sa.Boolean(), nullable=False, default=False, server_default=sa.text("false")),
                sa.Column("status", sa.String(32), nullable=False, default="beta", server_default="beta"),
                sa.Column("description", sa.Text(), nullable=True),
                sa.Column("rollout_percentage", sa.Integer(), nullable=False, default=0, server_default="0"),
                sa.Column("allow_list", sa.JSON(), nullable=True),
                sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
                sa.Column("updated_by", sa.String(64), nullable=True),
            )
            return

        # Add missing columns safely if key and PK exist
        if "enabled" not in existing_cols:
            op.add_column("feature_flags", sa.Column("enabled", sa.Boolean(), nullable=False, default=False, server_default=sa.text("false")))
        if "status" not in existing_cols:
            op.add_column("feature_flags", sa.Column("status", sa.String(32), nullable=False, default="beta", server_default="beta"))
        if "description" not in existing_cols:
            op.add_column("feature_flags", sa.Column("description", sa.Text(), nullable=True))
        if "rollout_percentage" not in existing_cols:
            op.add_column("feature_flags", sa.Column("rollout_percentage", sa.Integer(), nullable=False, default=0, server_default="0"))
        if "allow_list" not in existing_cols:
            op.add_column("feature_flags", sa.Column("allow_list", sa.JSON(), nullable=True))
        if "updated_at" not in existing_cols:
            op.add_column("feature_flags", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
        if "updated_by" not in existing_cols:
            op.add_column("feature_flags", sa.Column("updated_by", sa.String(64), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "feature_flags" in existing_tables:
        op.drop_table("feature_flags")
