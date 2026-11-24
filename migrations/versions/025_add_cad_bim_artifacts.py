"""Add cad_bim_artifacts table for CAD and BIM exports.

Revision ID: 025_add_cad_bim_artifacts
Revises: 024_add_account_status_to_users
Create Date: 2026-11-24 12:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "025_add_cad_bim_artifacts"
down_revision = "024_add_account_status_to_users"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "cad_bim_artifacts" not in existing_tables:
        op.create_table(
            "cad_bim_artifacts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
            sa.Column("study_run_id", sa.String(128), nullable=False, index=True),
            sa.Column("artifact_type", sa.String(32), nullable=False, index=True),
            sa.Column("file_key", sa.String(512), nullable=False, index=True),
            sa.Column("file_size", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("file_data", sa.LargeBinary(), nullable=True),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            sa.Column("created_by", sa.String(128), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
                index=True,
            ),
        )
    else:
        # Idempotent column check for existing deployments
        existing_cols = [c["name"] for c in inspector.get_columns("cad_bim_artifacts")]
        if "file_data" not in existing_cols:
            op.add_column("cad_bim_artifacts", sa.Column("file_data", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "cad_bim_artifacts" in existing_tables:
        op.drop_table("cad_bim_artifacts")
