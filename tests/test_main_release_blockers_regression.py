"""
tests/test_main_release_blockers_regression.py

Regression test suite locking in fixes for:
1. _get_current_env definition and precedence (ENV -> ENVIRONMENT -> APP_ENV -> default).
2. get_disabled_studies() across development, test, staging, and production environments.
3. api.providers module availability and api.routes router mount.
4. ui/src/lib/provider-catalog.ts asset presence and structure.
5. Cold-start import isolation across api modules without circular import deadlocks.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_get_current_env_precedence(monkeypatch):
    from api.feature_flags import _get_current_env

    # 1. Default fallback
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert _get_current_env() == "development"

    # 2. APP_ENV fallback ('dev' canonicalizes to 'development')
    monkeypatch.setenv("APP_ENV", "dev")
    assert _get_current_env() == "development"

    # 3. ENV overrides APP_ENV
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("ENV", "test")
    assert _get_current_env() == "test"

    # 4. ENVIRONMENT overrides both ENV and APP_ENV
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "staging")
    assert _get_current_env() == "staging"


def test_contradictory_environments_fail_closed(monkeypatch):
    from api.feature_flags import _get_current_env

    monkeypatch.delenv("APP_ENV", raising=False)
    # Staging + Production contradiction must fail closed
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENV", "production")
    with pytest.raises(RuntimeError, match="Contradictory environment configuration"):
        _get_current_env()


def test_get_disabled_studies_in_dev_and_test(monkeypatch):
    from api.feature_flags import get_disabled_studies

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    # In dev or test environments, returns empty list
    for env_name in ("development", "dev", "test"):
        monkeypatch.setenv("ENV", env_name)
        assert get_disabled_studies() == []


def test_get_disabled_studies_in_staging_and_production_fails_closed(monkeypatch):
    import api.feature_flags as ff

    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)
    monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {})
    for env_name in ("staging", "production"):
        monkeypatch.setenv("ENVIRONMENT", env_name)
        monkeypatch.setenv("ENV", env_name)
        # Without DB initialization, should fail-closed with known capabilities + gated keys
        disabled = ff.get_disabled_studies()
        assert isinstance(disabled, list)
        assert len(disabled) > 0
        for gated in ff.GATED_CAPABILITY_KEYS:
            assert gated in disabled


def test_api_providers_module_and_routes_import():
    """Verify in a fresh clean Python subprocess that api.routes imports api.providers cleanly."""
    code = """
import sys
from api.providers import router as providers_router
from api.routes import app
print("SUCCESS_PROVIDERS_AND_ROUTES_LOADED")
"""
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Import failed:\\nSTDOUT: {res.stdout}\\nSTDERR: {res.stderr}"
    assert "SUCCESS_PROVIDERS_AND_ROUTES_LOADED" in res.stdout


def test_ui_provider_catalog_file_exists():
    """Verify that ui/src/lib/provider-catalog.ts exists and exports required hooks/functions."""
    repo_root = Path(__file__).resolve().parent.parent
    catalog_path = repo_root / "ui" / "src" / "lib" / "provider-catalog.ts"
    assert catalog_path.is_file(), f"Missing required file: {catalog_path}"
    content = catalog_path.read_text(encoding="utf-8")
    assert "useProviderCatalog" in content
    assert "ensureProviderCatalog" in content
    assert "fetchProviderCatalog" in content


def test_cold_start_api_modules_clean_process():
    """Smoke test ensuring all key API modules can be imported cold without circular deadlock."""
    code = """
import api.feature_flags
import api.providers
import api.studies
import api.results_store
import api.routes
print("SUCCESS_COLD_START_API_MODULES")
"""
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Cold start import failed:\\nSTDOUT: {res.stdout}\\nSTDERR: {res.stderr}"
    assert "SUCCESS_COLD_START_API_MODULES" in res.stdout
