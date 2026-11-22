"""Add invitations and revoked_tokens tables.

Revision ID: 018_invitations_revoked
Revises: 017_feature_flags
Create Date: 2026-11-03 08:30:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "018_invitations_revoked"
down_revision = "017_feature_flags"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "revoked_tokens" not in existing_tables:
        op.create_table(
            "revoked_tokens",
            sa.Column("jti", sa.String(64), primary_key=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_revoked_tokens_expires_at", "revoked_tokens", ["expires_at"])

    if "invitations" not in existing_tables:
        op.create_table(
            "invitations",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("token", sa.String(64), unique=True, nullable=False),
            sa.Column("email", sa.String(255), nullable=False),
            sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
            sa.Column("role", sa.String(32), nullable=False, server_default="engineer"),
            sa.Column("created_by", sa.String(36), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_invitations_token", "invitations", ["token"], unique=True)
        op.create_index("ix_invitations_email", "invitations", ["email"])
        op.create_index("ix_invitations_tenant_id", "invitations", ["tenant_id"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "invitations" in existing_tables:
        op.drop_table("invitations")
    if "revoked_tokens" in existing_tables:
        op.drop_table("revoked_tokens")
