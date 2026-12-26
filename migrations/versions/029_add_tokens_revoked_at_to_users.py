"""Add tokens_revoked_at to users table (refresh-token revocation epoch).

SECURITY (audit 2026-12 HIGH): password change/reset must invalidate every
outstanding refresh token. The new nullable timestamp records the revocation
epoch; /refresh rejects any refresh token whose ``iat`` precedes it.

Revision ID: 029_add_tokens_revoked_at_to_users
Revises: 028_sync_rbac_orm_columns
Create Date: 2026-12-26 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "029_add_tokens_revoked_at_to_users"
down_revision = "028_sync_rbac_orm_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "users" in existing_tables:
        existing_cols = [c.get("name") for c in inspector.get_columns("users")]
        if "tokens_revoked_at" not in existing_cols:
            with op.batch_alter_table("users") as batch_op:
                batch_op.add_column(
                    sa.Column("tokens_revoked_at", sa.DateTime(timezone=True), nullable=True)
                )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "users" in existing_tables:
        existing_cols = [c.get("name") for c in inspector.get_columns("users")]
        if "tokens_revoked_at" in existing_cols:
            with op.batch_alter_table("users") as batch_op:
                batch_op.drop_column("tokens_revoked_at")
