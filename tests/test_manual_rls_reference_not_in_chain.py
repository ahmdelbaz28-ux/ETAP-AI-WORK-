"""tests/test_manual_rls_reference_not_in_chain.py — incident regression guard.

2026-12-29: migrations 030/031 aborted the PRODUCTION boot because the live schema
lacks five legacy tables. They were moved out of the automatic chain into
scripts/db/manual/rls_hardening_reference/ (operator-applied only).

Guard: the alembic chain must stay at head 029 and must not contain any migration
that aborts on the live-schema drift.
"""

from __future__ import annotations

import re
from pathlib import Path

from api.database_migrations import get_head_revision

REPO = Path(__file__).resolve().parent.parent
VERSIONS = REPO / "migrations" / "versions"
REFERENCE = REPO / "scripts" / "db" / "manual" / "rls_hardening_reference"


def test_alembic_head_is_029_after_incident_rollback():
    assert get_head_revision() == "029_add_tokens_revoked_at_to_users"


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
