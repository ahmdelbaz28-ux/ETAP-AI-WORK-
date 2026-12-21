"""Coverage tests for the round-15 Sonar triage fixes (PR #783).

Covers the new/changed runtime units introduced by the security triage:
- core/verify_agents.py (moved from scripts/maintenance/ so it ships in images)
- scripts/maintenance/verify_agents.py compatibility shim
- api/cad_bim_routes._log_safe (S5145 log-injection sanitizer)
- api/database._tmp_data_dir_is_safe (S5443 publicly-writable-dir guard)
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

# core/__init__ pulls structlog; minimal sandboxes without it skip this suite
# (documented environment baseline), while CI always provides it.
pytest.importorskip("structlog")

from core.verify_agents import (  # noqa: E402
    REPO_ROOT,
    _verification_credentials,
    _verify_agent_registry_static,
    configure_verification_environment,
    verify_agent_registry,
)

# ---------------------------------------------------------------- verify_agents


def test_shim_reexports_canonical_verifier():
    """The shim must expose the canonical verifier without importing core/__init__.

    Identity (same object) is intentionally NOT asserted: the shim loads the canonical
    file standalone so minimal environments stay free of core/__init__ dependencies.
    """
    import importlib.util

    shim_path = Path("scripts/maintenance/verify_agents.py").resolve()
    spec = importlib.util.spec_from_file_location("_shim_probe", shim_path)
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    assert shim.verify_agent_registry.__name__ == "verify_agent_registry"
    assert shim.main.__name__ == "main"
    assert shim.verify_agent_registry.__module__ == "_etap_canonical_verify_agents"


def test_verification_credentials_are_derived_not_literal():
    jwt_value, engineering_value = _verification_credentials()
    assert jwt_value == hashlib.sha256(b"etap-agent-contract-verifier-jwt").hexdigest()
    assert engineering_value == hashlib.sha256(
        b"etap-agent-contract-verifier-engineering"
    ).hexdigest()


def test_configure_verification_environment_uses_setdefault(monkeypatch):
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    monkeypatch.delenv("ENGINEERING_SERVICE_API_KEY", raising=False)
    configure_verification_environment()
    first = os.environ["JWT_SECRET_KEY"]
    assert first == _verification_credentials()[0]
    # An explicitly exported value always wins: setdefault must not override.
    monkeypatch.setenv("JWT_SECRET_KEY", "explicit-owner-value")
    configure_verification_environment()
    assert os.environ["JWT_SECRET_KEY"] == "explicit-owner-value"


def test_repo_root_detection_after_move():
    """REPO_ROOT must point at the checkout root after the move from scripts/maintenance/."""
    assert (REPO_ROOT / "prompts.json").exists(), f"REPO_ROOT wrong: {REPO_ROOT}"
    assert (REPO_ROOT / "agents" / "registry.py").exists()


def test_static_verification_passes_on_real_repo():
    """The checked-out repository must satisfy all static registry invariants."""
    errors: list[str] = []
    assert _verify_agent_registry_static(REPO_ROOT, errors) is True
    assert errors == []


def test_static_verification_fails_on_broken_root(tmp_path):
    errors: list[str] = []
    assert _verify_agent_registry_static(tmp_path, errors) is False
    joined = "\n".join(errors)
    assert "prompts.json not found" in joined
    assert "agents/registry.py not found" in joined


def test_static_verification_flags_empty_prompts(tmp_path):
    (tmp_path / "prompts.json").write_text("{}", encoding="utf-8")
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "registry.py").write_text("CANONICAL_AGENT_KEYS: set[str] = set()\n", encoding="utf-8")
    errors: list[str] = []
    assert _verify_agent_registry_static(tmp_path, errors) is False
    assert any("zero prompt handles" in e for e in errors)


def test_verify_agent_registry_static_fallback_on_missing_runtime(monkeypatch):
    """Without agents.base the verifier must fall back to static AST verification."""
    monkeypatch.setitem(__import__("sys").modules, "agents.base", None)
    assert verify_agent_registry(fail_loudly=False) is True


# ------------------------------------------------------------- sonar fix units


def test_log_safe_neutralizes_c0_controls():
    pytest.importorskip("fastapi")  # module import requires the API stack
    from api.cad_bim_routes import _log_safe

    injected = "id=1\r\n[2026-01-01] ERROR fake\rline\x00end"
    out = _log_safe(injected)
    for ch in map(chr, range(32)):
        assert ch not in out
    assert "fake" in out  # printable payload preserved for forensics


def test_tmp_data_dir_is_safe_matrix(tmp_path, monkeypatch):
    pytest.importorskip("sqlalchemy")  # api.database import requires the DB stack
    from api import database as dbmod

    safe_dir = tmp_path / "data"
    safe_dir.mkdir()
    real_uid = safe_dir.stat().st_uid

    monkeypatch.setattr(dbmod.os, "geteuid", lambda: real_uid)
    safe_dir.chmod(0o700)
    assert dbmod._tmp_data_dir_is_safe(str(safe_dir)) is True

    # group/world writable -> unsafe
    safe_dir.chmod(0o757)
    assert dbmod._tmp_data_dir_is_safe(str(safe_dir)) is False

    # foreign owner -> unsafe even with tight mode
    safe_dir.chmod(0o700)
    monkeypatch.setattr(dbmod.os, "geteuid", lambda: real_uid + 1)
    assert dbmod._tmp_data_dir_is_safe(str(safe_dir)) is False

    # missing path -> False (no exception)
    monkeypatch.setattr(dbmod.os, "geteuid", lambda: real_uid)
    assert dbmod._tmp_data_dir_is_safe(str(tmp_path / "nope")) is False


def test_default_db_url_helper_exists():
    """Guard against accidental removal of the S5443 hardening helper."""
    import inspect

    pytest.importorskip("sqlalchemy")
    from api import database as dbmod

    src = inspect.getsource(dbmod._tmp_data_dir_is_safe)
    assert "S_IWGRP" in src
    assert "S_IWOTH" in src
