"""Seed the default platform roles, their permissions and grants.

Owner round 2027-01-01, item 1: the default roles (viewer / engineer / admin) were only
created lazily when the first user registered, so a freshly migrated database listed no
roles at all. This revision seeds them idempotently through
``scripts.seed_rbac.seed_default_roles_sync`` (SQLAlchemy Core, SQLite and PostgreSQL).

Safety (incident 2026-12-29, when an automatic migration aborted the production boot on
a live schema): the seed touches nothing unless the three RBAC tables exist, inserts
only rows that are missing and never updates or deletes anything.

Revision ID: 030_seed_platform_roles
Revises: 029_add_tokens_revoked_at_to_users
Create Date: 2027-01-01 00:00:00.000000
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:  # pragma: no cover - typing only
    import sqlalchemy as sa

revision = "030_seed_platform_roles"
down_revision = "029_add_tokens_revoked_at_to_users"
branch_labels = None
depends_on = None

logger = logging.getLogger("migrations.030_seed_platform_roles")


def upgrade() -> None:
    try:
        logger.info("030_seed_platform_roles: %s", seed(op.get_bind()))
    except ImportError as exc:  # pragma: no cover - the Space image ships scripts/
        # The seed is a convenience: registration creates a missing default role lazily,
        # so a missing module must never abort the boot (incident 2026-12-29).
        logger.warning(
            "030_seed_platform_roles skipped, seed module unavailable: %s", exc.__class__.__name__
        )


def seed(connection: sa.engine.Connection) -> dict[str, int]:
    """Run the idempotent seed on an open connection (also used by the tests)."""
    from scripts.seed_rbac import seed_default_roles_sync

    return seed_default_roles_sync(connection)


def downgrade() -> None:
    # Reference data only. Deleting the seeded rows would cascade through
    # user_roles (FK ON DELETE CASCADE) and orphan real bindings, so a downgrade
    # leaves the rows in place; the seed is idempotent and safe to re-apply.
    pass
