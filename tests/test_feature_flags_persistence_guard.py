"""
tests/test_feature_flags_persistence_guard.py — Feature Flags Persistence Failure Guards.

Verifies that when disk persistence fails in _save_flags:
1. _save_flags raises RuntimeError.
2. update_feature_flag returns HTTP 500 and never reports success: True.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.feature_flags as ff
from api.database import get_db
from api.dependencies import CurrentUser, get_current_user_from_header


@pytest.fixture
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / ".feature-flags.json"
    monkeypatch.setenv("FEATURE_FLAGS_PATH", str(db))
    return db


@pytest.fixture
def client(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-secret-key-for-pytest")
    import api.dependencies as deps

    monkeypatch.setattr(deps, "API_KEY", "test-secret-key-for-pytest")

    class _BrokenRbac:
        def __getattr__(self, name):
            raise ImportError(f"api.rbac.{name} blocked in test fixture")

    monkeypatch.setitem(sys.modules, "api.rbac", _BrokenRbac())

    app = FastAPI()
    app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
        user_id="test-admin",
        username="admin",
        email="admin@example.com",
        role="admin",
    )
    app.include_router(ff.router)
    return TestClient(app)


def test_save_flags_raises_on_ioerror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """_save_flags must raise RuntimeError when filesystem write fails."""
    monkeypatch.setenv("FEATURE_FLAGS_PATH", str(tmp_path / "read_only" / "flags.json"))
    with patch("builtins.open", side_effect=OSError("Disk write simulated failure")):
        with pytest.raises(RuntimeError, match="Failed to persist feature flags"):
            ff._save_flags({"test_flag": {"enabled": True}})


def test_update_feature_flag_fails_closed_on_persistence_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """PUT/PATCH /api/v1/feature-flags/{key} must return HTTP 500 when durable persistence fails."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("APP_ENV", "production")

    failing_session = MagicMock()
    failing_session.execute = AsyncMock(
        side_effect=RuntimeError("Simulated database persistence failure")
    )
    failing_session.rollback = AsyncMock()

    async def _failing_get_db():
        yield failing_session

    client.app.dependency_overrides[get_db] = _failing_get_db
    try:
        resp = client.put(
            "/api/v1/feature-flags/harmonic_analysis",
            json={"enabled": True},
            headers={"X-API-Key": "test-secret-key-for-pytest"},
        )
        assert resp.status_code == 500
        data = resp.json()
        assert "Failed to persist feature flag update" in data["detail"]
    finally:
        client.app.dependency_overrides.pop(get_db, None)
