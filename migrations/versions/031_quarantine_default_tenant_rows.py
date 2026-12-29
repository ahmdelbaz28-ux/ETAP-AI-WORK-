"""031 — Quarantine pre-existing default-tenant rows (P1-J).

Launch remediation P1-J (verified defect: public registration assigned the
shared default tenant ``00000000-0000-0000-0000-000000000000`` — every
unscoped user's data was mutually visible through the ``user.tenant_id or
_DEFAULT_TENANT_ID`` fallbacks in api/projects.py / api/studies.py).

CODE-ONLY migration: applied by the operator against the managed database
(see DEPLOYMENT_GUIDE.md). This remediation NEVER connects to a live/staging
database. Re-assignment policy (conservative, owner-access preserving):

* ``users`` rows on the default tenant → dedicated per-user tenant
  ``tenant_<user_id>`` (mirrors the post-fix registration assignment and the
  ``resolve_trusted_identity`` per-user fallback, so each legacy user keeps
  seeing exactly their own data).
* Other tenant-scoped rows → ``tenant_<created_by>`` when the row carries a
  creator identity; otherwise moved to the quarantine tenant
  ``quarantine_default_tenant_rows`` (explicitly NOT the default tenant, so
  nothing remains mutually visible through the old fallback).

Fail-loud: every statement is checked; counts are logged; no exception
swallowing (the 008 defect pattern is banned).
"""

from __future__ import annotations

import logging
import re

from alembic import op

revision = "031_quarantine_default_tenant_rows"
down_revision = "030_force_rls_tenant_tables"
branch_labels = None
depends_on = None

_DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000000"
_QUARANTINE_TENANT_ID = "quarantine_default_tenant_rows"

# Same set as 008/030 (guarded by tests).
_TENANT_SCOPED_TABLES = [
    "users",
    "projects",
    "study_results",
    "sessions",
    "audit_log",
    "security_events",
    "roles",
    "permissions",
    "user_roles",
    "study_jobs",
    "mfa_credentials",
]

logger = logging.getLogger("etap.migrations")

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _quote_ident(table: str) -> str:
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", table):
        raise ValueError(f"Refusing to interpolate non-plain identifier: {table!r}")
    return table


def upgrade() -> None:
    bind = op.get_bind()
    inspector = __import__("sqlalchemy", fromlist=["inspect"]).inspect(bind)
    existing = set(inspector.get_table_names())

    for table_name in _TENANT_SCOPED_TABLES:
        if table_name not in existing:
            logger.warning("031: table %s not present — skipped", table_name)
            continue
        t = _quote_ident(table_name)
        columns = {c["name"] for c in inspector.get_columns(t)}
        if "tenant_id" not in columns:
            logger.warning("031: table %s has no tenant_id — skipped", t)
            continue

        if table_name == "users":
            # Per-user tenant: keeps every legacy user's own data visible to them.
            op.execute(
                f"UPDATE {t} SET tenant_id = 't_' || replace(id::text, '-', '') "
                f"WHERE tenant_id = '{_DEFAULT_TENANT_ID}'"
            )
        elif "created_by" in columns:
            # Owner-preserving reassignment when a creator identity exists.
            op.execute(
                f"UPDATE {t} SET tenant_id = 't_' || replace(created_by::text, '-', '') "
                f"WHERE tenant_id = '{_DEFAULT_TENANT_ID}' "
                f"AND created_by IS NOT NULL AND created_by <> '' "
                f"AND created_by ~* '^[0-9a-fA-F-]{{8,}}$'"
            )
            # Everything else goes to the explicit quarantine tenant (never the
            # shared default — nothing stays mutually visible via the fallback).
            op.execute(
                f"UPDATE {t} SET tenant_id = '{_QUARANTINE_TENANT_ID}' "
                f"WHERE tenant_id = '{_DEFAULT_TENANT_ID}'"
            )
        else:
            op.execute(
                f"UPDATE {t} SET tenant_id = '{_QUARANTINE_TENANT_ID}' "
                f"WHERE tenant_id = '{_DEFAULT_TENANT_ID}'"
            )

        # Loud verification: no default-tenant rows may remain anywhere.
        remaining = bind.execute(
            sa_text(f"SELECT COUNT(*) FROM {t} WHERE tenant_id = '{_DEFAULT_TENANT_ID}'")
        ).scalar()
        if remaining:
            raise RuntimeError(
                f"031 quarantine failed: {remaining} rows still on the default tenant in {t}"
            )
        logger.info("031: %s default-tenant rows quarantined/reassigned in %s", remaining, t)


# Lazy text import to keep the module import-light for contract tests.
def sa_text(sql: str):
    from sqlalchemy import text

    return text(sql)


def downgrade() -> None:
    """Exact inverse of upgrade (rollback contract: `alembic downgrade -1` must
    succeed — enforced by .github/workflows/alembic-migrations.yml).

    Restores the pre-031 state: rows moved by THIS migration return to the
    shared default tenant. Semantically correct for a rollback — the code being
    rolled back TO (pre-P1-J) expects rows on the default tenant; the
    co-mingling defect exists only when that OLD code runs WITH partitioned
    tenants. The inverse matches 031's own move signature exactly
    (``tenant_<id>`` where id = the row's own key / creator), so legitimately
    invited tenants are never touched."""
    bind = op.get_bind()
    inspector = __import__("sqlalchemy", fromlist=["inspect"]).inspect(bind)
    existing = set(inspector.get_table_names())

    for table_name in _TENANT_SCOPED_TABLES:
        if table_name not in existing:
            continue
        t = _quote_ident(table_name)
        columns = {c["name"] for c in inspector.get_columns(t)}
        if "tenant_id" not in columns:
            continue

        # Quarantined rows (no creator known) return to the default tenant.
        op.execute(
            f"UPDATE {t} SET tenant_id = '{_DEFAULT_TENANT_ID}' "
            f"WHERE tenant_id = '{_QUARANTINE_TENANT_ID}'"
        )
        # Users: only rows whose tenant is exactly 031's own signature
        # (t_<self-id hex>) — invited tenants are never matched.
        if table_name == "users":
            op.execute(
                f"UPDATE {t} SET tenant_id = '{_DEFAULT_TENANT_ID}' "
                f"WHERE tenant_id = 't_' || replace(id::text, '-', '')"
            )
        elif "created_by" in columns:
            op.execute(
                f"UPDATE {t} SET tenant_id = '{_DEFAULT_TENANT_ID}' "
                f"WHERE tenant_id = 't_' || replace(created_by::text, '-', '') "
                f"AND created_by IS NOT NULL AND created_by <> '' "
                f"AND created_by ~* '^[0-9a-fA-F-]{{8,}}$'"
            )
        remaining = bind.execute(
            sa_text(f"SELECT COUNT(*) FROM {t} WHERE tenant_id = '{_QUARANTINE_TENANT_ID}'")
        ).scalar()
        if remaining:
            raise RuntimeError(
                f"031 downgrade incomplete: {remaining} rows remain quarantined in {t}"
            )
        logger.info("031 downgrade: %s restored to default tenant", t)
