"""tests/test_rls_force_migration.py — P1-H FORCE-RLS migration contract.

Launch remediation P1-H: migration 030 must FORCE RLS on exactly the same
tenant-scoped table set as 008, must fail loudly (no exception swallowing),
and must never silently interpolate identifiers. CODE-ONLY verification —
this test never connects to any database.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
M008 = REPO / "migrations" / "versions" / "008_add_tenant_id_and_rls.py"
M030 = REPO / "migrations" / "versions" / "030_force_rls_tenant_tables.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_030_covers_exactly_the_008_tenant_table_set():
    m008 = _load("m008", M008)
    m030 = _load("m030", M030)
    assert set(m030._TENANT_SCOPED_TABLES) == set(m008._TENANT_SCOPED_TABLES), (
        "030 must FORCE RLS on exactly the 008 tenant-scoped tables — a drift "
        "would silently leave some tables owner-readable"
    )


def test_030_uses_force_row_level_security_and_fails_loud():
    src = M030.read_text()
    assert "FORCE ROW LEVEL SECURITY" in src, "030 must FORCE RLS, not merely ENABLE it"
    # No silent exception swallowing in the upgrade path (P1-H defect in 008).
    upgrade_body = src.split("def upgrade()")[1].split("def downgrade()")[0]
    assert "except Exception:\n                pass" not in upgrade_body, (
        "030 upgrade must fail loudly — the except:pass pattern is the verified defect"
    )
    assert "missing from the" in upgrade_body  # explicit loud abort on missing tables


def test_030_down_revision_is_029_current_head():
    m030 = _load("m030", M030)
    assert m030.down_revision == "029_add_tokens_revoked_at_to_users"


def test_030_never_interpolates_unvalidated_identifiers():
    src = M030.read_text()
    # The quote guard must exist and be strict (plain lowercase identifiers only).
    assert "def _quote_ident" in src
    assert "[a-z_][a-z0-9_]*" in src  # strict identifier allowlist pattern
    # No raw f-string SQL interpolation of anything but the GUARDED variable:
    # the loop binds t = _quote_ident(table_name) before every statement, so
    # SQL f-strings may interpolate {t} (and {expected}, a composed policy name
    # from the validated table name) — nothing else.
    for line in src.splitlines():
        if "ALTER TABLE" in line and 'f"' in line:
            bad = re.findall(r"\{(\w+)\}", line)
            assert set(bad) <= {"t"}, f"unguarded identifier interpolation: {line.strip()}"
