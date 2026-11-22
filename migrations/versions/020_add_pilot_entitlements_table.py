"""Add pilot_entitlements table for authoritative server-side pilot grants.

Revision ID: 020_add_pilot_entitlements
Revises: 019_hash_invitation_tokens
Create Date: 2026-11-11 11:55:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "020_add_pilot_entitlements"
down_revision = "019_hash_invitation_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "pilot_entitlements" not in existing_tables:
        op.create_table(
            "pilot_entitlements",
            sa.Column("grant_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("capability_id", sa.String(64), nullable=False),
            sa.Column("granted_by", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("approval_ref", sa.String(128), nullable=True),
            sa.Column("audit_metadata", sa.Text(), nullable=True),
            sa.CheckConstraint("expires_at > created_at", name="chk_pilot_grant_expiry"),
            sa.CheckConstraint("length(user_id) > 0", name="chk_pilot_grant_user_nonempty"),
            sa.CheckConstraint("length(tenant_id) > 0", name="chk_pilot_grant_tenant_nonempty"),
            sa.CheckConstraint("length(capability_id) > 0", name="chk_pilot_grant_cap_nonempty"),
        )
        op.create_index(
            "ix_pilot_entitlements_lookup",
            "pilot_entitlements",
            ["tenant_id", "user_id", "capability_id"],
        )
        op.create_index(
            "ix_pilot_entitlements_expires_at",
            "pilot_entitlements",
            ["expires_at"],
        )
        op.create_index(
            "ix_pilot_entitlements_revoked_at",
            "pilot_entitlements",
            ["revoked_at"],
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "pilot_entitlements" in existing_tables:
        op.drop_index("ix_pilot_entitlements_revoked_at", table_name="pilot_entitlements")
        op.drop_index("ix_pilot_entitlements_expires_at", table_name="pilot_entitlements")
        op.drop_index("ix_pilot_entitlements_lookup", table_name="pilot_entitlements")
        op.drop_table("pilot_entitlements")
