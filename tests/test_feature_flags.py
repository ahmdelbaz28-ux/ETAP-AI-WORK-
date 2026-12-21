"""Tests for api/feature_flags.py — TASK-9 backend router.

Verifies:
- GET /api/v1/feature-flags returns all 4 default flags
- GET /api/v1/feature-flags/{key} returns single flag
- GET /api/v1/feature-flags/{unknown} returns 404
- PATCH /api/v1/feature-flags/{key} toggles enabled state
- PATCH persists to a JSON file so changes survive re-instantiation
- In development env, effective_enabled is always True (dev override)
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.feature_flags import (
    DEFAULT_FEATURE_FLAGS,
    GATED_CAPABILITY_KEYS,
    _db_path,
    _load_flags,
    _save_flags,
)
from api.feature_flags import (
    router as feature_flags_router,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point FEATURE_FLAGS_PATH at a temp file so tests don't clobber real config."""
    db = tmp_path / ".feature-flags.json"
    monkeypatch.setenv("FEATURE_FLAGS_PATH", str(db))
    return db


@pytest.fixture
def api_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """Set ENGINEERING_SERVICE_API_KEY so get_api_key accepts the test header.

    Also forces ``api.rbac.require_permission`` to be unavailable so the
    feature_flags router falls back to ``get_api_key`` (API-key auth) —
    this matches the deployment mode where RBAC DB is not configured and
    the platform relies on API keys for admin endpoints. In production
    with RBAC enabled, the router uses ``require_permission`` instead.
    """
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-secret-key-for-pytest")
    # Also patch the module-level API_KEY (read at import time in
    # api/dependencies.py) so production-mode tests see the configured key.
    import api.dependencies as deps

    monkeypatch.setattr(deps, "API_KEY", "test-secret-key-for-pytest")

    # Block import of api.rbac.require_permission so _require_permission()
    # falls back to get_api_key. We do this by injecting a broken module
    # into sys.modules BEFORE the router is imported.
    import sys

    class _BrokenRbac:
        def __getattr__(self, name):
            raise ImportError(f"api.rbac.{name} blocked in test fixture")

    monkeypatch.setitem(sys.modules, "api.rbac", _BrokenRbac())

    return "test-secret-key-for-pytest"


@pytest.fixture
def client(temp_db: Path, api_key: str) -> TestClient:
    """Build a minimal FastAPI app with only the feature_flags router.

    The fixture sets ENGINEERING_SERVICE_API_KEY=api_key so the get_api_key
    fallback (used when rbac.require_permission cannot bind a DB session)
    accepts requests carrying ``X-API-Key: <api_key>``.
    """
    # Re-import feature_flags so _require_permission picks up the
    # blocked api.rbac module and falls back to get_api_key.
    import importlib

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    import api.feature_flags as ff
    from api.dependencies import CurrentUser, get_current_user_from_header

    importlib.reload(ff)
    flags_engine = create_async_engine(f"sqlite+aiosqlite:///{temp_db.parent / 'flags_unit.db'}")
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
    """Return headers carrying the test API key for authenticated requests."""
    return {"X-API-Key": api_key}


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch: pytest.MonkeyPatch):
    """Ensure ENVIRONMENT/ENV/APP_ENV, FEATURE_FLAG_* overrides, and DB flag snapshot are reset per test."""
    import api.feature_flags as ff

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    for key in list(os.environ):
        if key.startswith("FEATURE_FLAG_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)
    monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {})


# ---------------------------------------------------------------------------
# GET /api/v1/feature-flags
# ---------------------------------------------------------------------------


class TestListFeatureFlags:
    def test_returns_all_default_flags(self, client: TestClient, auth_headers: dict):
        # P7d fix: derive the expected count from the registry itself. The
        # original hard-coded `== 4` broke when mock_gis_provider was added
        # to DEFAULT_FEATURE_FLAGS (pre-existing baseline failure).
        resp = client.get("/api/v1/feature-flags", headers=auth_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["total"] == len(DEFAULT_FEATURE_FLAGS)
        keys = {f["key"] for f in body["data"]}
        assert keys == set(DEFAULT_FEATURE_FLAGS.keys())

    def test_unauthenticated_request_rejected(self, client: TestClient, monkeypatch):
        """Endpoints MUST require auth in production — no X-API-Key header → 401.

        In development env, get_api_key() allows requests without a key (legacy
        behaviour for local dev). We test the production path by setting
        ENV=production so the dev bypass is disabled.
        """
        monkeypatch.setenv("ENV", "production")
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
        monkeypatch.setattr("api.dependencies.API_KEY", "test-secret-key")
        resp = client.get("/api/v1/feature-flags")
        assert resp.status_code in (401, 403), (
            f"Expected 401/403 without auth in production, got {resp.status_code}. "
            "Feature-flags endpoints MUST require authentication in production."
        )

    def test_invalid_api_key_rejected(self, client: TestClient, monkeypatch):
        """Wrong X-API-Key value → 401 in production."""
        monkeypatch.setenv("ENV", "production")
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
        monkeypatch.setattr("api.dependencies.API_KEY", "test-secret-key")
        resp = client.get(
            "/api/v1/feature-flags",
            headers={"X-API-Key": "wrong-key"},
        )
        assert resp.status_code in (401, 403)

    def test_includes_effective_enabled_field(self, client: TestClient, auth_headers: dict):
        resp = client.get("/api/v1/feature-flags", headers=auth_headers)
        for flag in resp.json()["data"]:
            assert "effective_enabled" in flag
            assert isinstance(flag["effective_enabled"], bool)

    def test_dev_env_forces_effective_true(
        self, client: TestClient, monkeypatch, auth_headers: dict
    ):
        monkeypatch.setenv("ENV", "development")
        resp = client.get("/api/v1/feature-flags", headers=auth_headers)
        for flag in resp.json()["data"]:
            if flag["key"] in GATED_CAPABILITY_KEYS:
                assert flag["effective_enabled"] is False, (
                    f"Gated capability {flag['key']} must stay False even in dev"
                )
            else:
                assert flag["effective_enabled"] is True, (
                    f"Dev env should force effective_enabled=True for {flag['key']}"
                )

    def test_prod_env_respects_disabled_state(
        self, client: TestClient, monkeypatch, auth_headers: dict
    ):
        import api.feature_flags as ff

        monkeypatch.setenv("ENV", "production")
        resp = client.get("/api/v1/feature-flags", headers=auth_headers)
        for flag in resp.json()["data"]:
            expected = (
                bool(DEFAULT_FEATURE_FLAGS.get(flag["key"], {}).get("enabled", False))
                and flag["key"] not in GATED_CAPABILITY_KEYS
            )
            assert flag["effective_enabled"] is expected, f"Mismatch for {flag['key']}"

        # Also verify fail-closed guard when DB snapshot is uninitialized in production
        monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)
        assert ff.is_strict_feature_enabled("harmonic_analysis", default=True) is False


# ---------------------------------------------------------------------------
# GET /api/v1/feature-flags/{key}
# ---------------------------------------------------------------------------


class TestGetSingleFlag:
    def test_returns_single_flag(self, client: TestClient, auth_headers: dict):
        resp = client.get("/api/v1/feature-flags/transient_stability", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["key"] == "transient_stability"
        # GA Phase 2 (Round 14): transient_stability default lifecycle is now "ga".
        assert data["status"] == "ga"

    def test_unknown_flag_returns_404(self, client: TestClient, auth_headers: dict):
        resp = client.get("/api/v1/feature-flags/nonexistent_flag", headers=auth_headers)
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# PATCH /api/v1/feature-flags/{key}
# ---------------------------------------------------------------------------


class TestPatchFeatureFlag:
    def test_toggle_persists_to_disk(self, client: TestClient, temp_db: Path, auth_headers: dict):
        # GA Phase 2 (Round 14): transient_stability defaults to enabled=True,
        # so the toggle flips it OFF to exercise a real state change while
        # still verifying previous-state tracking and disk persistence.
        resp = client.patch(
            "/api/v1/feature-flags/transient_stability",
            json={"enabled": False},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["enabled"] is False
        assert data["previous_enabled"] is True

        # File on disk should now reflect the new state
        assert temp_db.exists(), "PATCH did not persist to disk"
        saved = json.loads(temp_db.read_text())
        assert saved["transient_stability"]["enabled"] is False

    def test_toggle_survives_reload(self, client: TestClient, temp_db: Path, auth_headers: dict):
        # Toggle ON
        client.patch(
            "/api/v1/feature-flags/motor_starting",
            json={"enabled": True},
            headers=auth_headers,
        )
        # Reload from disk via _load_flags
        flags = _load_flags()
        assert flags["motor_starting"]["enabled"] is True

    def test_patch_unknown_flag_returns_404(self, client: TestClient, auth_headers: dict):
        resp = client.patch(
            "/api/v1/feature-flags/nonexistent_flag",
            json={"enabled": True},
            headers=auth_headers,
        )
        assert resp.status_code == 404

    def test_patch_in_dev_env_reports_effective_true_even_if_disabled(
        self, client: TestClient, monkeypatch, auth_headers: dict
    ):
        monkeypatch.setenv("ENV", "development")
        # Disable the flag (persisted)
        resp = client.patch(
            "/api/v1/feature-flags/transient_stability",
            json={"enabled": False},
            headers=auth_headers,
        )
        data = resp.json()["data"]
        assert data["enabled"] is False  # persisted value
        assert data["effective_enabled"] is True  # dev override

    def test_patch_by_non_admin_returns_403_maker_checker_violation(
        self, client: TestClient, auth_headers: dict
    ):
        from api.dependencies import CurrentUser, get_current_user_from_header

        client.app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
            user_id="test-engineer",
            username="engineer",
            email="engineer@example.com",
            role="engineer",
        )
        try:
            resp = client.patch(
                "/api/v1/feature-flags/harmonic_analysis",
                json={"enabled": True},
                headers=auth_headers,
            )
            assert resp.status_code == 403
            assert "MAKER_CHECKER_VIOLATION" in resp.json().get("detail", "")
        finally:
            client.app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
                user_id="test-admin",
                username="admin",
                email="admin@example.com",
                role="admin",
            )

    def test_put_by_non_admin_returns_403_maker_checker_violation(
        self, client: TestClient, auth_headers: dict
    ):
        from api.dependencies import CurrentUser, get_current_user_from_header

        client.app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
            user_id="test-operator",
            username="operator",
            email="operator@example.com",
            role="operator",
        )
        try:
            resp = client.put(
                "/api/v1/feature-flags/harmonic_analysis",
                json={"enabled": True},
                headers=auth_headers,
            )
            assert resp.status_code == 403
            assert "MAKER_CHECKER_VIOLATION" in resp.json().get("detail", "")
        finally:
            client.app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
                user_id="test-admin",
                username="admin",
                email="admin@example.com",
                role="admin",
            )

    def test_put_by_admin_returns_200(self, client: TestClient, auth_headers: dict):
        resp = client.put(
            "/api/v1/feature-flags/harmonic_analysis",
            json={"enabled": True},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["data"]["enabled"] is True


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_is_feature_enabled_dev_env_always_true(self, monkeypatch):
        monkeypatch.setenv("ENV", "development")
        from api.feature_flags import is_feature_enabled

        # Even an unknown flag is True in dev
        assert is_feature_enabled("unknown_thing") is True

    def test_is_feature_enabled_prod_unknown_flag_fails_closed(self, monkeypatch):
        # Production fails closed on unknown / unseeded flags
        monkeypatch.setenv("ENV", "production")
        from api.feature_flags import is_feature_enabled

        assert is_feature_enabled("not_in_dict") is False

    def test_get_disabled_studies_dev_returns_empty(self, monkeypatch):
        monkeypatch.setenv("ENV", "test")
        from api.feature_flags import get_disabled_studies

        assert get_disabled_studies() == []

    def test_save_and_load_round_trip(self, temp_db: Path):
        flags = _load_flags()
        flags["transient_stability"]["enabled"] = True
        _save_flags(flags)
        reloaded = _load_flags()
        assert reloaded["transient_stability"]["enabled"] is True

    def test_load_flags_handles_missing_file(self, tmp_path: Path, monkeypatch):
        # Point at a non-existent file — should fall back to defaults
        monkeypatch.setenv("FEATURE_FLAGS_PATH", str(tmp_path / "missing.json"))
        flags = _load_flags()
        assert set(flags.keys()) == set(DEFAULT_FEATURE_FLAGS.keys())

    def test_load_flags_handles_corrupt_json(self, tmp_path: Path, monkeypatch):
        bad = tmp_path / "bad.json"
        bad.write_text("not valid json {{{")
        monkeypatch.setenv("FEATURE_FLAGS_PATH", str(bad))
        flags = _load_flags()
        # Should fall back to defaults, not raise
        assert set(flags.keys()) == set(DEFAULT_FEATURE_FLAGS.keys())


# ---------------------------------------------------------------------------
# evaluate_flag_with_rollout
# ---------------------------------------------------------------------------


class TestEvaluateFlagWithRollout:
    """Unit tests for per-user gradual rollout evaluation (chat_first_ui)."""

    def _flags(self, **cfg) -> dict:
        return {"chat_first_ui": cfg}

    def _patch(self, monkeypatch, **cfg):
        """Point _load_flags at a synthetic chat_first_ui flag + import fcn."""
        import api.feature_flags as ff

        monkeypatch.setattr(ff, "_load_flags", lambda: self._flags(**cfg))
        from api.feature_flags import evaluate_flag_with_rollout

        return evaluate_flag_with_rollout

    def test_enabled_true_returns_true_regardless_of_rollout(self, monkeypatch):
        evaluate = self._patch(monkeypatch, enabled=True, rollout_percentage=0, allow_list=[])
        assert evaluate("chat_first_ui", user_id="alice") is True
        assert evaluate("chat_first_ui", user_id="anyone", roles=["user"]) is True
        assert evaluate("chat_first_ui") is True

    def test_enabled_false_no_rollout_returns_false(self, monkeypatch):
        evaluate = self._patch(monkeypatch, enabled=False)
        assert evaluate("chat_first_ui", user_id="alice") is False
        assert evaluate("chat_first_ui") is False

    def test_allow_list_user_id_returns_true_even_when_disabled(self, monkeypatch):
        evaluate = self._patch(monkeypatch, enabled=False, allow_list=["alice", "bob"])
        assert evaluate("chat_first_ui", user_id="bob") is True
        # Same config, user NOT in allow_list, no rollout → False
        assert evaluate("chat_first_ui", user_id="carol") is False

    def test_allow_list_role_returns_true(self, monkeypatch):
        evaluate = self._patch(monkeypatch, enabled=False, allow_list=["admin", "ops"])
        assert evaluate("chat_first_ui", user_id="nobody", roles=["user", "ops"]) is True
        # No intersecting role → False
        assert evaluate("chat_first_ui", user_id="nobody", roles=["user"]) is False

    def test_rollout_100_true_for_any_user(self, monkeypatch):
        evaluate = self._patch(monkeypatch, enabled=False, rollout_percentage=100)
        for uid in ["a", "b", "c", "user_1", "admin", "some@example.com"]:
            assert evaluate("chat_first_ui", user_id=uid) is True, uid

    def test_rollout_0_false(self, monkeypatch):
        evaluate = self._patch(monkeypatch, enabled=False, rollout_percentage=0)
        for uid in ["a", "b", "c", "user_1"]:
            assert evaluate("chat_first_ui", user_id=uid) is False, uid

    def test_rollout_50_deterministic_and_distributed(self, monkeypatch):
        evaluate = self._patch(monkeypatch, enabled=False, rollout_percentage=50)
        uids = [f"user_{i}" for i in range(200)]
        first = [evaluate("chat_first_ui", user_id=uid) for uid in uids]
        second = [evaluate("chat_first_ui", user_id=uid) for uid in uids]
        assert first == second, "rollout bucket must be stable for the same user_id"
        enabled_count = sum(first)
        assert 0 < enabled_count < len(uids), "rollout=50 must be a real split"
        fraction = enabled_count / len(uids)
        # MD5 buckets distribute near-uniformly; allow generous band.
        assert 0.25 <= fraction <= 0.75, f"unexpected split: {fraction:.1%}"

    def test_rollout_without_user_id_returns_false(self, monkeypatch):
        evaluate = self._patch(monkeypatch, enabled=False, rollout_percentage=50)
        assert evaluate("chat_first_ui") is False
        assert evaluate("chat_first_ui", user_id="") is False

    def test_unknown_flag_returns_false(self, monkeypatch):
        evaluate = self._patch(monkeypatch)
        assert evaluate("chat_first_ui") is False
        assert evaluate("chat_first_ui", user_id="alice") is False

    def test_invalid_rollout_percentage_returns_false(self, monkeypatch):
        evaluate = self._patch(monkeypatch, enabled=False, rollout_percentage="oops")
        assert evaluate("chat_first_ui", user_id="alice") is False
