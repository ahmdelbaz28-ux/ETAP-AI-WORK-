"""Add revoked_at to invitations: an administrator can cancel a pending invitation.

Owner, closed beta (2027-01-02), item 3: invitations are created and cancelled from the
administration page. Cancellation keeps the record (who was invited, when it was cancelled)
and makes its token useless for registration.
Additive and idempotent: the column is added only when it is missing; nothing else changes.
Revision ID: 031_add_revoked_at_to_invitations
Revises: 030_seed_platform_roles
Create Date: 2027-01-02 00:00:00.000000
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

revision = "031_add_revoked_at_to_invitations"
down_revision = "030_seed_platform_roles"
branch_labels = None
depends_on = None

logger = logging.getLogger("migrations.031_add_revoked_at_to_invitations")


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(col["name"] == "revoked_at" for col in inspector.get_columns("invitations"))


def upgrade() -> None:
    if _has_column():
        logger.info("031: invitations.revoked_at already present — nothing to do")
        return
    op.add_column("invitations", sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column("invitations", "revoked_at")
