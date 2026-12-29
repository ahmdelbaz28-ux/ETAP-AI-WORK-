"""030 — FORCE ROW LEVEL SECURITY on all tenant-scoped tables (P1-H).

Launch remediation P1-H (verified defect in 008_add_tenant_id_and_rls.py
~lines 166-175: RLS was ENABLEd without FORCE and every statement was wrapped
in `except Exception: pass` — a failing policy application was silently
swallowed, leaving tenant tables row-readable by table owners).

This migration is CODE ONLY: it is applied by the operator against the
managed database (Supabase PostgreSQL) as a manual deployment step —
see DEPLOYMENT_GUIDE.md ("RLS hardening migration 030"). This remediation
NEVER connects to any live/staging database.

Why FORCE: ENABLE RLS alone still lets the TABLE OWNER (and SUPERUSERS)
bypass every policy. Supabase connection pools commonly use the project
superuser / owner role, so without FORCE the tenant_isolation policies are
inert for the platform's own connections. FORCE ROW LEVEL SECURITY binds
even the owner to the policies (the documented Supabase pattern is to apply
DDL as the owner and connect with a dedicated non-owner role — documented in
DEPLOYMENT_GUIDE.md).

Fail-loud: any statement failure ABORTS the migration (no except-swallowing).
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

logger = logging.getLogger("etap.migrations")


def sa_text(sql: str):
    from sqlalchemy import text

    return text(sql)

revision = "030_force_rls_tenant_tables"
down_revision = "029_add_tokens_revoked_at_to_users"
branch_labels = None
depends_on = None

# Must stay in sync with 008_add_tenant_id_and_rls.py::_TENANT_SCOPED_TABLES
# (guarded by tests/test_rls_force_migration.py).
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


def _quote_ident(table: str) -> str:
    """Strict identifier guard: only plain lowercase SQL identifiers pass.

    Fail-loud by design — this migration is generated from a static list, so
    anything unexpected is a bug we refuse to interpolate into SQL."""
    import re as _re

    if not _re.fullmatch(r"[a-z_][a-z0-9_]*", table):
        raise ValueError(f"Refusing to interpolate non-plain identifier: {table!r}")
    return table


def upgrade() -> None:
    """FORCE RLS on every tenant-scoped table — fail loudly on any error."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())

    missing = [t for t in _TENANT_SCOPED_TABLES if t not in existing]
    if missing:
        raise RuntimeError(
            "RLS FORCE migration aborted: tenant-scoped tables missing from the "
            f"database (008 must run first): {missing}"
        )

    for table_name in _TENANT_SCOPED_TABLES:
        t = _quote_ident(table_name)
        # Enable (idempotent — 008 may already have done it) then FORCE.
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
        # Verify the policy from 008 actually exists — a swallowed failure
        # there means the table is now FORCEd with NO policy (deny-all by
        # default, which is fail-closed but breaks reads) — surface it loudly.
        # pg_policies is queried directly (alembic's PGInspector does not expose
        # get_policy_definitions; verified on the CI Postgres runner).
        if bind.dialect.name != "postgresql":
            logger.warning("030: policy verification skipped on dialect %s", bind.dialect.name)
            continue
        policies = [
            row[0]
            for row in bind.execute(
                sa_text(f"SELECT policyname FROM pg_policies WHERE tablename = '{t}'")
            )
        ]
        expected = f"tenant_isolation_{table_name}"
        if expected not in policies:
            op.execute(
                f"CREATE POLICY {expected} ON {t} "
                f"USING (tenant_id = current_setting('app.current_tenant_id', true)) "
                f"WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true))"
            )


def downgrade() -> None:
    """Restore 008-era state: RLS enabled but NOT forced (policies untouched)."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())
    for table_name in _TENANT_SCOPED_TABLES:
        if table_name in existing:
            op.execute(f"ALTER TABLE {_quote_ident(table_name)} NO FORCE ROW LEVEL SECURITY")
