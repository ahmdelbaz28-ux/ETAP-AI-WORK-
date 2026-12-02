"""Add nullable indexed result_id column to study_results.

Revision ID: 027_study_result_result_id
Revises: 026_add_kill_switch_state
Create Date: 2026-12-02 11:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "027_study_result_result_id"
down_revision = "026_add_kill_switch_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "study_results" not in existing_tables:
        return

    existing_cols = {c["name"] for c in inspector.get_columns("study_results")}
    if "result_id" not in existing_cols:
        op.add_column("study_results", sa.Column("result_id", sa.String(36), nullable=True))

    existing_indexes = {idx["name"] for idx in inspector.get_indexes("study_results")}
    if "ix_study_results_result_id" not in existing_indexes:
        op.create_index("ix_study_results_result_id", "study_results", ["result_id"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "study_results" not in existing_tables:
        return

    existing_indexes = {idx["name"] for idx in inspector.get_indexes("study_results")}
    if "ix_study_results_result_id" in existing_indexes:
        op.drop_index("ix_study_results_result_id", table_name="study_results")

    existing_cols = {c["name"] for c in inspector.get_columns("study_results")}
    if "result_id" in existing_cols:
        with op.batch_alter_table("study_results") as batch_op:
            batch_op.drop_column("result_id")
