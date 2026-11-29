"""Add kill_switch_states table for restart-safe CUA kill-switch persistence.

Revision ID: 026_add_kill_switch_state
Revises: 025_add_cad_bim_artifacts
Create Date: 2026-11-29 10:25:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "026_add_kill_switch_state"
down_revision = "025_add_cad_bim_artifacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "kill_switch_states" not in existing_tables:
        op.create_table(
            "kill_switch_states",
            sa.Column("scope_key", sa.String(256), primary_key=True),
            sa.Column("scope", sa.String(32), nullable=False, index=True),
            sa.Column("session_id", sa.String(256), nullable=True, index=True),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true"), index=True),
            sa.Column("reason", sa.Text(), nullable=True),
            sa.Column("owner_id", sa.String(128), nullable=True),
            sa.Column("tenant_id", sa.String(128), nullable=True),
            sa.Column("target_path", sa.String(512), nullable=True),
            sa.Column("activated_at", sa.String(64), nullable=True),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "kill_switch_states" in existing_tables:
        op.drop_table("kill_switch_states")
