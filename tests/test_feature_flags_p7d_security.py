"""P7d — backend-authoritative security tests for api/feature_flags.py.

Complements tests/test_feature_flags.py with the P7d security contract:

* Safe defaults      — every registry flag fails closed; chat_first_ui is NOT
                       in the registry (P10 rollout stays backend-controlled).
* Authorization      — unauthenticated reads/mutations are rejected in
                       production mode.
* Contract           — unknown flags are rejected (404) and malformed values
                       are rejected (422) on GET and PATCH.
* Audit              — security-sensitive PATCH emits a feature_flag_toggled
                       audit record and never leaks the API key / secrets.
* Precedence         — ENV overrides behave as documented (dev forces
                       effective ON; production honours the persisted value).
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.feature_flags import DEFAULT_FEATURE_FLAGS

# ---------------------------------------------------------------------------
# Fixtures (same deployment mode as tests/test_feature_flags.py: API-key auth
# with api.rbac unavailable so the router falls back to get_api_key).
# ---------------------------------------------------------------------------


@pytest.fixture
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / ".feature-flags.json"
    monkeypatch.setenv("FEATURE_FLAGS_PATH", str(db))
    return db


@pytest.fixture
def api_key(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-secret-key-for-pytest")
    import api.dependencies as deps

    monkeypatch.setattr(deps, "API_KEY", "test-secret-key-for-pytest")

    import sys

    class _BrokenRbac:
        def __getattr__(self, name):
            raise ImportError(f"api.rbac.{name} blocked in test fixture")

    monkeypatch.setitem(sys.modules, "api.rbac", _BrokenRbac())
    return "test-secret-key-for-pytest"


@pytest.fixture
def client(temp_db: Path, api_key: str) -> TestClient:
    import importlib

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    import api.feature_flags as ff
    from api.dependencies import CurrentUser, get_current_user_from_header

    importlib.reload(ff)
    flags_engine = create_async_engine(f"sqlite+aiosqlite:///{temp_db.parent / 'p7d_flags.db'}")
    session_factory = async_sessionmaker(flags_engine, expire_on_commit=False, class_=AsyncSession)
    initialized = False

    async def _override_get_db():
        nonlocal initialized
        if not initialized:
            async with flags_engine.begin() as conn:
                await conn.run_sync(lambda c: ff.FeatureFlagRecord.__table__.create(c, checkfirst=True))
            initialized = True
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app = FastAPI()
    app.dependency_overrides[ff.get_db] = _override_get_db
    app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
        user_id="test-admin",
        username="admin",
        email="admin@example.com",
        role="admin",
    )
    app.include_router(ff.router)
    try:
        yield TestClient(app)
    finally:
        ff._FLAGS_INITIALIZED_FROM_DB = False
        ff._RUNTIME_FLAGS_SNAPSHOT.clear()
        flags_engine.sync_engine.dispose()


@pytest.fixture
def auth_headers(api_key: str) -> dict[str, str]:
    return {"X-API-Key": api_key}


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)


def _production_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
    monkeypatch.setattr("api.dependencies.API_KEY", "test-secret-key")


# ---------------------------------------------------------------------------
# Safe defaults
# ---------------------------------------------------------------------------


class TestSafeDefaults:
    # Owner-authorized enabled-beta flags (2026-12-23, commit 0193a0157):
    # the SQL StudyResult persistence preconditions were verified green
    # (122 persist/export tests), so runtime availability is enabled WITHIN
    # their declared BETA stage. Every other non-GA flag must stay fail-closed.
    OWNER_APPROVED_ENABLED_BETA = frozenset({"data_import", "data_export", "data_export_cim"})

    def test_every_registry_flag_fails_closed(self):
        """All non-GA defaults must be disabled (fail closed) unless explicitly
        owner-approved enabled-beta."""
        for key, cfg in DEFAULT_FEATURE_FLAGS.items():
            if cfg.get("status") == "ga":
                # GA flags default to enabled
                assert cfg.get("enabled") is True
                continue
            if key in self.OWNER_APPROVED_ENABLED_BETA:
                assert cfg.get("enabled") is True
                assert cfg.get("rollout_percentage") == 100
                continue
            assert cfg.get("enabled", True) is False, (
                f"Flag '{key}' must default to disabled (fail closed)"
            )

    def test_chat_first_ui_is_in_registry(self):
        """chat_first_ui is GA in registry."""
        assert "chat_first_ui" in DEFAULT_FEATURE_FLAGS
        assert DEFAULT_FEATURE_FLAGS["chat_first_ui"]["status"] == "ga"
        assert DEFAULT_FEATURE_FLAGS["chat_first_ui"]["enabled"] is True

    def test_get_chat_first_ui_enabled(self, client: TestClient, auth_headers: dict):
        """chat_first_ui is GA → GET returns effective_enabled True."""
        resp = client.get("/api/v1/feature-flags/chat_first_ui", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["data"]["effective_enabled"] is True


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


class TestAuthorization:
    def test_unauthenticated_get_rejected_in_production(self, client: TestClient, monkeypatch):
        _production_env(monkeypatch)
        resp = client.get("/api/v1/feature-flags")
        assert resp.status_code in (401, 403)

    def test_unauthenticated_patch_rejected_in_production(self, client: TestClient, monkeypatch):
        _production_env(monkeypatch)
        resp = client.patch(
            "/api/v1/feature-flags/harmonic_analysis",
            json={"enabled": True},
        )
        assert resp.status_code in (401, 403)

    def test_wrong_api_key_patch_rejected_in_production(self, client: TestClient, monkeypatch):
        _production_env(monkeypatch)
        resp = client.patch(
            "/api/v1/feature-flags/harmonic_analysis",
            json={"enabled": True},
            headers={"X-API-Key": "wrong-key"},
        )
        assert resp.status_code in (401, 403)

    def test_authorized_patch_accepted(self, client: TestClient, auth_headers: dict):
        resp = client.patch(
            "/api/v1/feature-flags/harmonic_analysis",
            json={"enabled": True},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["enabled"] is True

    def test_non_admin_patch_forbidden(self, client: TestClient, auth_headers: dict):
        from api.dependencies import CurrentUser, get_current_user_from_header

        client.app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
            user_id="test-viewer",
            username="viewer",
            email="viewer@example.com",
            role="viewer",
        )
        try:
            resp = client.patch(
                "/api/v1/feature-flags/harmonic_analysis",
                json={"enabled": True},
                headers=auth_headers,
            )
            assert resp.status_code == 403
            assert "MAKER_CHECKER_VIOLATION" in resp.json()["detail"]
        finally:
            client.app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
                user_id="test-admin",
                username="admin",
                email="admin@example.com",
                role="admin",
            )


# ---------------------------------------------------------------------------
# Contract (registry allowlist + validation)
# ---------------------------------------------------------------------------


class TestContract:
    def test_get_unknown_flag_rejected(self, client: TestClient, auth_headers: dict):
        resp = client.get("/api/v1/feature-flags/totally_unknown_flag", headers=auth_headers)
        assert resp.status_code == 404

    def test_patch_unknown_flag_rejected(self, client: TestClient, auth_headers: dict):
        """The browser can never introduce arbitrary flag names."""
        resp = client.patch(
            "/api/v1/feature-flags/totally_unknown_flag",
            json={"enabled": True},
            headers=auth_headers,
        )
        assert resp.status_code == 404

    def test_patch_malformed_value_rejected(self, client: TestClient, auth_headers: dict):
        resp = client.patch(
            "/api/v1/feature-flags/harmonic_analysis",
            json={"enabled": "yes-please"},
            headers=auth_headers,
        )
        assert resp.status_code == 422

    def test_patch_missing_field_rejected(self, client: TestClient, auth_headers: dict):
        resp = client.patch(
            "/api/v1/feature-flags/harmonic_analysis",
            json={},
            headers=auth_headers,
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------


class TestAudit:
    def test_patch_emits_audit_record(
        self, client: TestClient, auth_headers: dict, caplog: pytest.LogCaptureFixture
    ):
        # Establish a known pre-state first: GA flags (optimal_power_flow included)
        # default to enabled=True, so a direct PATCH {enabled: True} would be a
        # no-op toggle (old=True new=True). Toggling off outside the capture window
        # guarantees the audited transition below is old=False -> new=True.
        pre = client.patch(
            "/api/v1/feature-flags/optimal_power_flow",
            json={"enabled": False},
            headers=auth_headers,
        )
        assert pre.status_code == 200
        with caplog.at_level(logging.INFO, logger="audit"):
            resp = client.patch(
                "/api/v1/feature-flags/optimal_power_flow",
                json={"enabled": True},
                headers=auth_headers,
            )
        assert resp.status_code == 200
        audit_records = [
            r
            for r in caplog.records
            if r.name == "audit" and "feature_flag_toggled" in r.getMessage()
        ]
        assert audit_records, "PATCH must emit a feature_flag_toggled audit record"
        message = audit_records[-1].getMessage()
        assert "optimal_power_flow" in message
        assert "old=False" in message
        assert "new=True" in message

    def test_audit_record_contains_no_secrets(
        self, client: TestClient, auth_headers: dict, caplog: pytest.LogCaptureFixture
    ):
        """The API key / any credential must never appear in audit output."""
        with caplog.at_level(logging.INFO):
            client.patch(
                "/api/v1/feature-flags/motor_starting",
                json={"enabled": True},
                headers=auth_headers,
            )
        assert "test-secret-key-for-pytest" not in caplog.text


# ---------------------------------------------------------------------------
# Environment precedence
# ---------------------------------------------------------------------------


class TestPrecedence:
    def test_production_honours_persisted_enabled_state(
        self, client: TestClient, monkeypatch, auth_headers: dict
    ):
        # Enable the flag (persisted), then evaluate in production env.
        client.patch(
            "/api/v1/feature-flags/optimal_power_flow",
            json={"enabled": True},
            headers=auth_headers,
        )
        monkeypatch.setenv("ENV", "production")
        monkeypatch.setenv("ENVIRONMENT", "production")
        resp = client.get("/api/v1/feature-flags/optimal_power_flow", headers=auth_headers)
        data = resp.json()["data"]
        assert data["enabled"] is True
        assert data["effective_enabled"] is True

    def test_production_honours_persisted_disabled_state(
        self, client: TestClient, monkeypatch, auth_headers: dict
    ):
        client.patch(
            "/api/v1/feature-flags/optimal_power_flow",
            json={"enabled": False},
            headers=auth_headers,
        )
        monkeypatch.setenv("ENV", "production")
        monkeypatch.setenv("ENVIRONMENT", "production")
        resp = client.get("/api/v1/feature-flags/optimal_power_flow", headers=auth_headers)
        data = resp.json()["data"]
        assert data["enabled"] is False
        assert data["effective_enabled"] is False

    def test_patch_persists_across_reload(self, client: TestClient, auth_headers: dict):
        """Toggles survive process restarts (JSON persistence contract)."""
        client.patch(
            "/api/v1/feature-flags/transient_stability",
            json={"enabled": True},
            headers=auth_headers,
        )
        from api.feature_flags import _load_flags

        assert _load_flags()["transient_stability"]["enabled"] is True
