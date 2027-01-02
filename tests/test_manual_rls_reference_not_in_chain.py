"""tests/test_manual_rls_reference_not_in_chain.py — incident regression guard.

2026-12-29: migrations 030/031 aborted the PRODUCTION boot because the live schema
lacks five legacy tables. They were moved out of the automatic chain into
scripts/db/manual/rls_hardening_reference/ (operator-applied only).

Guard: the alembic chain must not contain any migration that aborts on the live-schema
drift (RLS FORCE / tenant quarantine DDL). Since 2027-01-01 the head is the idempotent
platform-role seed ``030_seed_platform_roles`` (owner round, item 1) — a data seed that
touches nothing unless the RBAC tables exist.
"""

from __future__ import annotations

import re
from pathlib import Path

from api.database_migrations import get_head_revision

REPO = Path(__file__).resolve().parent.parent
VERSIONS = REPO / "migrations" / "versions"
REFERENCE = REPO / "scripts" / "db" / "manual" / "rls_hardening_reference"


def test_alembic_head_is_the_invitation_revocation_column():
    # 031 (2027-01-02) adds invitations.revoked_at; 030 is the platform-role seed before it
    assert get_head_revision() == "031_add_revoked_at_to_invitations"


def test_no_migration_in_chain_forces_rls_or_quarantines_tenants():
    offenders = []
    for path in sorted(VERSIONS.glob("*.py")):
        src = path.read_text(encoding="utf-8")
        if re.search(r"FORCE ROW LEVEL SECURITY|quarantine_default_tenant_rows|RLS FORCE migration aborted", src):
            offenders.append(path.name)
    assert offenders == [], f"RLS/quarantine DDL must not be auto-applied: {offenders}"


def test_reference_implementations_are_preserved_outside_the_chain():
    names = {p.name for p in REFERENCE.glob("*.py")}
    assert "030_force_rls_tenant_tables.py" in names
    assert "031_quarantine_default_tenant_rows.py" in names
    assert (REFERENCE / "README.md").exists()
    # Not importable as alembic revisions: nothing in versions/ references them.
    for path in VERSIONS.glob("*.py"):
        assert "030_force_rls_tenant_tables" not in path.read_text(encoding="utf-8"), path.name
        assert "031_quarantine_default_tenant_rows" not in path.read_text(encoding="utf-8"), path.name
