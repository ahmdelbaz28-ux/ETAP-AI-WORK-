"""tests/test_migrations_030_031_execution.py — EXECUTION tests for migrations 030/031.

The SonarCloud quality gate measures new-code coverage; migrations 030/031 are
pure orchestration over alembic ops, so their logic is executed HERE against a
mocked alembic layer (belt + suspenders for the operator's manual DB step —
still CODE ONLY: no real database is touched).

Covers: FORCE-RLS emission order, missing-table loud abort, policy verification
via pg_policies with the dialect guard, loud remaining-rows verification,
031 owner-preserving reassignment, quarantine, and the exact-inverse downgrade.
"""

from __future__ import annotations

import types
import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "migrations" / "versions" / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeResult:
    def __init__(self, value, rows=None):
        self._value = value
        self._rows = rows or []

    def scalar(self):
        return self._value

    def __iter__(self):
        return iter(self._rows)


class _FakeBind:
    """Fake alembic bind: records executed SQL, answers dialect/inspector queries."""

    def __init__(self, tables, dialect_name="postgresql", remaining=0, policies_present=True):
        self.executed: list[str] = []
        self.dialect = types.SimpleNamespace(name=dialect_name)
        self._tables = set(tables)
        self._remaining = remaining
        self.policies_present = policies_present

    def execute(self, sql):
        stmt = str(sql)
        self.executed.append(stmt)
        if "SELECT COUNT(*)" in stmt:
            return _FakeResult(self._remaining)
        if "pg_policies" in stmt:
            # Report the 008 policy as present/absent per the scenario under test.
            import re

            m = re.search(r"tablename = '([a-z_]+)'", stmt)
            t = m.group(1) if m else ""
            rows = [(f"tenant_isolation_{t}",)] if self.policies_present else []
            return _FakeResult(None, rows=rows)
        return _FakeResult(None)


def _fake_inspector(tables, policies_by_table=None, columns_by_table=None):
    insp = types.SimpleNamespace()
    insp.get_table_names = lambda: sorted(tables)
    insp.get_policy_definitions = lambda t: [{"policy_name": p} for p in policies_by_table.get(t, [])]

    def get_columns(t):
        cols = [{"name": "id"}, {"name": "tenant_id"}]
        extra = (columns_by_table or {}).get(t, [])
        return cols + [{"name": c} for c in extra]

    insp.get_columns = get_columns
    return insp


_ALEMBIC_STATE = {}


def _install_alembic(bind, inspector):
    """Route alembic.op through the fake bind + fake inspector for this process.

    Uses pytest's monkeypatch-free direct patching with explicit restoration
    via the returned undo callable (the migration modules read alembic.op at
    call time, so direct patching is deterministic here)."""
    import alembic.op as alembic_op

    _ALEMBIC_STATE["orig_get_bind"] = getattr(alembic_op, "get_bind", None)
    _ALEMBIC_STATE["orig_execute"] = getattr(alembic_op, "execute", None)
    _ALEMBIC_STATE["orig_inspect"] = None
    import sqlalchemy

    _ALEMBIC_STATE["orig_inspect"] = sqlalchemy.inspect
    _ALEMBIC_STATE["sqlalchemy"] = sqlalchemy

    alembic_op.get_bind = lambda: bind
    alembic_op.execute = lambda sql: bind.execute(str(sql))
    sqlalchemy.inspect = lambda b: inspector


def _restore_alembic():
    import alembic.op as alembic_op

    import sqlalchemy

    if _ALEMBIC_STATE.get("orig_get_bind") is not None:
        alembic_op.get_bind = _ALEMBIC_STATE["orig_get_bind"]
    if _ALEMBIC_STATE.get("orig_execute") is not None:
        alembic_op.execute = _ALEMBIC_STATE["orig_execute"]
    if _ALEMBIC_STATE.get("orig_inspect") is not None:
        sqlalchemy.inspect = _ALEMBIC_STATE["orig_inspect"]


@pytest.fixture(autouse=True)
def _restore_alembic_after_test():
    yield
    _restore_alembic()


TABLES = [
    "users", "projects", "study_results", "sessions", "audit_log",
    "security_events", "roles", "permissions", "user_roles", "study_jobs", "mfa_credentials",
]


def test_030_upgrade_forces_rls_and_verifies_policies(monkeypatch):
    m030 = _load("m030x", "030_force_rls_tenant_tables.py")
    bind = _FakeBind(TABLES, policies_present=True)
    insp = _fake_inspector(TABLES, {t: [f"tenant_isolation_{t}"] for t in TABLES})
    _install_alembic(bind, insp)
    m030.upgrade()
    forced = [s for s in bind.executed if "FORCE ROW LEVEL SECURITY" in s]
    assert len(forced) == len(TABLES), f"FORCE must be emitted per table: {len(forced)}"
    # No policy creation needed — all policies verified present
    assert not any("CREATE POLICY" in s for s in bind.executed)


def test_030_upgrade_creates_missing_policy_loudly(monkeypatch):
    m030 = _load("m030x2", "030_force_rls_tenant_tables.py")
    bind = _FakeBind(TABLES, policies_present=False)  # NO policies present (008's swallow defect)
    insp = _fake_inspector(TABLES, {})
    _install_alembic(bind, insp)
    m030.upgrade()
    created = [s for s in bind.executed if "CREATE POLICY" in s]
    assert len(created) == len(TABLES), "missing 008 policies must be created, not ignored"


def test_030_upgrade_aborts_loudly_on_missing_tables(monkeypatch):
    m030 = _load("m030x3", "030_force_rls_tenant_tables.py")
    bind = _FakeBind(["users"])
    insp = _fake_inspector(["users"], {})
    _install_alembic(bind, insp)
    with pytest.raises(RuntimeError, match="008 must run first"):
        m030.upgrade()
    assert not any("FORCE" in s for s in bind.executed), "abort before any FORCE statement"


def test_031_upgrade_reassigns_users_and_quarantines_rest(monkeypatch):
    m031 = _load("m031x", "031_quarantine_default_tenant_rows.py")
    bind = _FakeBind(TABLES + ["sessions"], remaining=0)
    insp = _fake_inspector(
        TABLES + ["sessions"],
        columns_by_table={"projects": ["created_by"], "audit_log": ["created_by"]},
    )
    _install_alembic(bind, insp)
    m031.upgrade()
    users_updates = [s for s in bind.executed if s.startswith("UPDATE users") and "t_' || replace(id::text" in s]
    assert users_updates, "users must be re-assigned to per-user tenants"
    quarantine = [s for s in bind.executed if "quarantine_default_tenant_rows" in s]
    assert quarantine, "non-creator rows must move to the explicit quarantine tenant"


def test_031_upgrade_aborts_when_default_rows_remain(monkeypatch):
    m031 = _load("m031x2", "031_quarantine_default_tenant_rows.py")
    bind = _FakeBind(TABLES, remaining=7)  # rows still on default after UPDATE
    insp = _fake_inspector(TABLES, {})
    _install_alembic(bind, insp)
    with pytest.raises(RuntimeError, match="031 quarantine failed"):
        m031.upgrade()


def test_031_downgrade_is_exact_inverse(monkeypatch):
    m031 = _load("m031x3", "031_quarantine_default_tenant_rows.py")
    bind = _FakeBind(TABLES, remaining=0)
    insp = _fake_inspector(TABLES, {}, columns_by_table={"projects": ["created_by"]})
    _install_alembic(bind, insp)
    m031.downgrade()
    # Quarantine rows return to default
    assert any(
        "SET tenant_id = '00000000-0000-0000-0000-000000000000'" in s and "quarantine_default_tenant_rows" in s
        for s in bind.executed
    )
    # Users restored ONLY by 031's own signature (t_<self-id-hex>)
    assert any(
        "WHERE tenant_id = 't_' || replace(id::text, '-', '')" in s and "users" in s
        for s in bind.executed
    )


def test_030_skip_non_postgres_dialect(monkeypatch):
    """SQLite (dev/test) dialects: policy verification skipped with a warning,
    FORCE statements still emitted for inspection parity."""
    m030 = _load("m030x4", "030_force_rls_tenant_tables.py")
    bind = _FakeBind(TABLES, dialect_name="sqlite")
    insp = _fake_inspector(TABLES, {})
    _install_alembic(bind, insp)
    m030.upgrade()
    assert sum(1 for s in bind.executed if "FORCE" in s) == len(TABLES)
    assert not any("pg_policies" in s for s in bind.executed)
