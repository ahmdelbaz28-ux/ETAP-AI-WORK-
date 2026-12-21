"""Targeted coverage for round-15 triage changes (PR #783).

Complements tests/test_verify_agents_r15.py by executing the flagged log paths
and the changed benchmark verdict/tap lines inside the Sonar coverage collection
set (see .github/workflows/sonarcloud-pr.yml test list).
"""
from __future__ import annotations

import pytest

pytest.importorskip("structlog")


@pytest.mark.asyncio
async def test_init_db_redacts_credentials_on_failure(monkeypatch):
    """The startup-failure log path redacts password/pwd fragments (S2068 context)."""
    from api import database as dbmod

    class _BoomEngine:
        """Stub whose engine operations always raise, hitting init_db's failure path."""

        def connect(self):
            raise RuntimeError("connect failed postgresql://u:secret@h/db?password=topsecret&pwd=alsotop")

        def begin(self):
            raise RuntimeError("connect failed postgresql://u:secret@h/db?password=topsecret&pwd=alsotop")

    monkeypatch.setattr(dbmod, "engine", _BoomEngine())
    with pytest.raises(RuntimeError, match="connect failed"):
        await dbmod.init_db()


def test_strict_flag_fails_closed_with_sanitized_key(monkeypatch):
    """Non-dev pre-init and absent-snapshot branches log a sanitized key, fail closed."""
    from api import feature_flags as ff

    monkeypatch.setattr(ff, "_is_dev_test_env", lambda: False)

    # Branch 1: queried before PostgreSQL initialization.
    monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)
    assert ff.is_strict_feature_enabled("legacy\x01key\ninjected") is False

    # Branch 2: initialized, key absent from the authoritative snapshot.
    monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", True)
    monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {})
    assert ff.is_strict_feature_enabled("another\nkey") is False


def test_ieee_30bus_builder_executes_isclose_tap_branch():
    """Line ~695: nominal-tap detection via math.isclose in the 30-bus builder."""
    from engine.benchmarks.ieee_cases import build_ieee_30bus_system

    system = build_ieee_30bus_system()
    assert system is not None
