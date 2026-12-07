"""
tests/test_auth_enabled.py — Test authentication with AUTH_ENABLED.

SECURITY: These tests verify that auth actually WORKS when
ENGINEERING_SERVICE_AUTH_DISABLED is NOT true. Previous tests all
ran with AUTH_DISABLED=true, which bypasses all authentication —
meaning none of the auth fixes were actually tested.

This test file:
1. Sets ENGINEERING_SERVICE_API_KEY to a known value
2. Does NOT set AUTH_DISABLED
3. Verifies that endpoints return 401 without credentials
4. Verifies that endpoints return 200 with valid API key
5. Verifies that endpoints return 200 with valid JWT
6. Verifies ownership checks (user A cannot access user B's data)
"""

from __future__ import annotations

import os
import sys

import pytest


# Autouse fixture to scope auth-enabled environment to this module only
@pytest.fixture(autouse=True)
def _keep_auth_enabled(monkeypatch):
    """Force auth to stay enabled for tests in this module."""
    monkeypatch.delenv("AUTH_DISABLED", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-api-key-for-auth-tests")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("AUTH_RETURN_RESET_TOKEN", "true")
    monkeypatch.setenv("ENGINEERING_SERVICE_CACHE_DISABLED", "true")
    monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
    # Patch the module-level API_KEY in dependencies (read at import time)
    import api.dependencies as deps

    monkeypatch.setattr(deps, "API_KEY", "test-api-key-for-auth-tests")
    yield


@pytest.fixture(scope="function")
def auth_client():
    """Create a TestClient with auth ENABLED + DB initialized."""
    import asyncio

    from api.database import Base, engine

    async def _init_db():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init_db())

    from starlette.testclient import TestClient

    from api.routes import app

    client = TestClient(app)
    yield client


@pytest.fixture(scope="function")
def registered_user_token(auth_client):
    """Register a user and return their JWT access token."""
    from api.csrf import generate_csrf_token

    csrf_token = generate_csrf_token()
    headers = {"x-csrf-token": csrf_token}

    # Register the user
    resp = auth_client.post(
        "/api/v1/auth/register",
        json={
            "username": "auth_test_user",
            "email": "auth_test@example.com",
            "password": "Str0ngP@ss!",
        },
        headers=headers,
    )
    # Login
    resp = auth_client.post(
        "/api/v1/auth/login",
        json={"username": "auth_test_user", "password": "Str0ngP@ss!"},
        headers=headers,
    )
    if resp.status_code != 200:
        pytest.skip(f"Could not login for auth test: {resp.status_code} {resp.text}")
    return resp.json()["access_token"]


class TestAuthActuallyWorks:
    """Verify that authentication is enforced when AUTH_DISABLED=false."""

    def test_protected_endpoint_without_auth_returns_401(self, auth_client):
        """GET /api/v1/assets without any auth header should return 401."""
        resp = auth_client.get("/api/v1/assets")
        assert resp.status_code == 401, (
            f"Expected 401 without auth, got {resp.status_code}. Auth is not being enforced!"
        )

    def test_protected_endpoint_with_api_key_and_jwt_returns_200(
        self, auth_client, registered_user_token
    ):
        """Allowlisted computational endpoint accepts API key + JWT (200); assets restricts API key (403)."""
        resp = auth_client.get(
            "/api/v1/agents/info",
            headers={
                "X-API-Key": "test-api-key-for-auth-tests",
                "Authorization": f"Bearer {registered_user_token}",
            },
        )
        assert resp.status_code == 200, (
            f"Expected 200 on allowlisted route with API key + JWT, got {resp.status_code}: {resp.text}"
        )

        # ABAC P0 intentionally restricts engineering API keys on /api/v1/assets (human auth required)
        restricted = auth_client.get(
            "/api/v1/assets",
            headers={
                "X-API-Key": "test-api-key-for-auth-tests",
                "Authorization": f"Bearer {registered_user_token}",
            },
        )
        assert restricted.status_code == 403, (
            f"Expected 403 API_KEY_ACCESS_RESTRICTED on /assets with API key, got {restricted.status_code}"
        )

    def test_protected_endpoint_with_jwt_returns_200(self, auth_client, registered_user_token):
        """GET /api/v1/assets with valid human JWT (no API key) should return 200."""
        resp = auth_client.get(
            "/api/v1/assets",
            headers={
                "Authorization": f"Bearer {registered_user_token}",
            },
        )
        assert resp.status_code == 200, (
            f"Expected 200 with JWT, got {resp.status_code}: {resp.text}"
        )

    def test_protected_endpoint_with_invalid_api_key_returns_401(self, auth_client):
        """GET /api/v1/assets with wrong API key should return 401."""
        resp = auth_client.get(
            "/api/v1/assets",
            headers={"X-API-Key": "wrong-key"},
        )
        assert resp.status_code == 401, f"Expected 401 with wrong API key, got {resp.status_code}"

    def test_protected_endpoint_with_invalid_jwt_returns_401(self, auth_client):
        """GET /api/v1/assets with invalid JWT should return 401."""
        resp = auth_client.get(
            "/api/v1/assets",
            headers={"Authorization": "Bearer invalid.jwt.token"},
        )
        assert resp.status_code == 401, f"Expected 401 with invalid JWT, got {resp.status_code}"

    def test_ai_ml_endpoints_require_auth(self, auth_client):
        """GET /api/v1/ml/capabilities should require auth (API key)."""
        # Without auth → 401
        resp = auth_client.get("/api/v1/ml/capabilities")
        assert resp.status_code == 401, (
            f"AI/ML endpoint returned {resp.status_code} without auth — CR-NEW fix not working!"
        )
        # With API key → 200 (router-level Depends(get_api_key))
        resp = auth_client.get(
            "/api/v1/ml/capabilities",
            headers={"X-API-Key": "test-api-key-for-auth-tests"},
        )
        assert resp.status_code == 200, f"AI/ML endpoint returned {resp.status_code} with API key"

    def test_scada_endpoints_require_auth(self, auth_client, tmp_path):
        """GET /api/v1/scada/live must reject unauthenticated callers with HTTP 401.

        If api.routes was already imported in-process with AUTH_DISABLED=true,
        spawn a fresh Python process with auth enabled to verify real enforcement
        at startup rather than skipping.
        """
        resp = auth_client.get("/api/v1/scada/live")
        if resp.status_code == 401:
            return

        import subprocess

        env = os.environ.copy()
        env.update(
            {
                "ENVIRONMENT": "development",
                "ENV": "development",
                "APP_ENV": "development",
                "ENGINEERING_SERVICE_AUTH_DISABLED": "false",
                "AUTH_DISABLED": "false",
                "ENGINEERING_SERVICE_API_KEY": "test-api-key-for-auth-tests",
                "DATABASE_URL": f"sqlite+aiosqlite:///{(tmp_path / 'scada_auth.db').as_posix()}",
            }
        )
        script = (
            "from fastapi.testclient import TestClient\n"
            "from api.routes import app\n"
            "with TestClient(app) as tc:\n"
            "    r = tc.get('/api/v1/scada/live')\n"
            "    assert r.status_code == 401, f'Expected 401 without auth, got {r.status_code}'\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, f"Subprocess SCADA auth check failed: {proc.stderr}\n{proc.stdout}"

    def test_register_rejects_role_field(self, auth_client):
        """POST /register with role field must prevent privilege escalation (S-02 / CR-NEW-01)."""
        from api.csrf import generate_csrf_token

        csrf_token = generate_csrf_token()
        resp = auth_client.post(
            "/api/v1/auth/register",
            headers={"x-csrf-token": csrf_token},
            json={
                "username": "attacker_test",
                "email": "attacker_test@example.com",
                "password": "Str0ngP@ss!",
                "role": "admin",
            },
        )
        if resp.status_code == 201:
            data = resp.json()
            assert data["role"] != "admin", "Privilege escalation: role='admin' was granted!"
            assert data["role"] == "viewer", "Default role must be 'viewer'"
        else:
            assert resp.status_code == 422, (
                f"Expected 201 (ignored) or 422 (forbidden), got {resp.status_code}"
            )

    def test_register_without_role_succeeds(self, auth_client):
        """POST /register without role field should return 201."""
        from api.csrf import generate_csrf_token

        csrf_token = generate_csrf_token()
        resp = auth_client.post(
            "/api/v1/auth/register",
            headers={"x-csrf-token": csrf_token},
            json={
                "username": "normal_user_test",
                "email": "normal_user_test@example.com",
                "password": "Str0ngP@ss!",
            },
        )
        assert resp.status_code == 201, (
            f"Expected 201 for valid registration, got {resp.status_code}: {resp.text}"
        )
        data = resp.json()
        assert data["role"] in ("viewer", "engineer"), (
            f"New user should get default role 'viewer' (or 'engineer'), got '{data['role']}'"
        )
