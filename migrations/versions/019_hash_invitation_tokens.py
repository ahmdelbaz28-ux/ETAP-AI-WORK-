"""Hash invitation tokens for secure storage.

Revision ID: 019_hash_invitation_tokens
Revises: 018_invitations_revoked
Create Date: 2026-11-03 11:45:00.000000
"""

from __future__ import annotations

import hashlib

import sqlalchemy as sa
from alembic import op

revision = "019_hash_invitation_tokens"
down_revision = "018_invitations_revoked"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "invitations" in existing_tables:
        columns = [c["name"] for c in inspector.get_columns("invitations")]

        # 1. Add token_hash column if not present
        if "token_hash" not in columns:
            op.add_column("invitations", sa.Column("token_hash", sa.String(64), nullable=True))

            # 2. Migrate existing raw tokens to sha256 digests
            if "token" in columns:
                res = conn.execute(sa.text("SELECT id, token FROM invitations WHERE token IS NOT NULL"))
                rows = res.fetchall()
                for row_id, raw_tok in rows:
                    if raw_tok:
                        digest = hashlib.sha256(raw_tok.encode("utf-8")).hexdigest()
                        conn.execute(
                            sa.text("UPDATE invitations SET token_hash = :digest WHERE id = :row_id"),
                            {"digest": digest, "row_id": row_id},
                        )

            # 3. Create unique index on token_hash
            op.create_index("ix_invitations_token_hash", "invitations", ["token_hash"], unique=True)

        # 4. Drop legacy token column & index if present (batch mode handles SQLite inline UNIQUE)
        if "token" in columns:
            indexes = [idx["name"] for idx in inspector.get_indexes("invitations")]
            if "ix_invitations_token" in indexes:
                op.drop_index("ix_invitations_token", table_name="invitations")
            with op.batch_alter_table("invitations") as batch_op:
                batch_op.drop_column("token")


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "invitations" in existing_tables:
        columns = [c["name"] for c in inspector.get_columns("invitations")]
        if "token" not in columns:
            op.add_column("invitations", sa.Column("token", sa.String(64), nullable=True))
            op.create_index("ix_invitations_token", "invitations", ["token"], unique=True)
        if "token_hash" in columns:
            indexes = [idx["name"] for idx in inspector.get_indexes("invitations")]
            if "ix_invitations_token_hash" in indexes:
                op.drop_index("ix_invitations_token_hash", table_name="invitations")
            with op.batch_alter_table("invitations") as batch_op:
                batch_op.drop_column("token_hash")
