"""
tests/test_auth_public_paths.py — Regression tests for P0-1: Anonymous Auth Public Paths.

Verifies that password recovery and OTP flows are reachable for anonymous users without API key,
while rate limiting is preserved and protected endpoints remain 401.
"""

import importlib.util
import os
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from api.csrf import generate_csrf_token
from api.shared_handlers import AUTH_PUBLIC_PATHS, PUBLIC_PATHS

_app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
_spec = importlib.util.spec_from_file_location("hf_space_app_auth_paths", str(_app_path))
_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_mod)
app = _mod.app


@pytest.fixture(autouse=True)
def configure_auth_env(monkeypatch):
    """Ensure API key auth is enabled and environment is staging/prod."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-secret-platform-api-key-12345")
    monkeypatch.setenv("HF_API_KEY", "test-secret-platform-api-key-12345")
    monkeypatch.setenv("RATE_LIMIT_WINDOW", "60")
    monkeypatch.setenv("RATE_LIMIT_MAX", "120")


@pytest.mark.asyncio
async def test_auth_public_paths_defined():
    """Verify AUTH_PUBLIC_PATHS contains all expected recovery and OTP routes."""
    expected = {
        "/api/v1/auth/forgot-password",
        "/api/v1/auth/reset-password",
        "/api/v1/auth/email-otp/send",
        "/api/v1/auth/email-otp/verify",
        "/api/v1/auth/email-otp/invalidate",
        "/api/v1/auth/magic-link/request",
        "/api/v1/auth/magic-link/verify",
        "/api/v1/auth/magic-link/invalidate",
        "/api/v1/auth/logout",
    }
    for path in expected:
        assert path in AUTH_PUBLIC_PATHS, f"Expected {path} in AUTH_PUBLIC_PATHS"
        assert path not in PUBLIC_PATHS, f"Path {path} should NOT be in PUBLIC_PATHS (must remain rate limited)"


@pytest.mark.asyncio
async def test_anonymous_forgot_password_not_401():
    """Anonymous callers to forgot-password must not receive 401."""
    csrf_token = generate_csrf_token()
    headers = {
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Call without X-API-Key and without Authorization header
        resp = await client.post(
            "/api/v1/auth/forgot-password",
            json={"email": "nonexistent.user@example.com"},
            headers=headers,
        )
        # Should reach the route handler (200 enumeration-safe or 429), NEVER 401
        assert resp.status_code in (200, 429), f"Unexpected status: {resp.status_code}, body: {resp.text}"
        if resp.status_code == 200:
            data = resp.json()
            assert data.get("success") is True or "sent" in str(data).lower() or "if your email is registered" in str(data).lower()


@pytest.mark.asyncio
async def test_anonymous_email_otp_send_not_401():
    """Anonymous callers to email-otp/send must not receive 401."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/auth/email-otp/send",
            json={"email": "user@example.com", "purpose": "login"},
        )
        assert resp.status_code != 401, f"Expected non-401, got {resp.status_code}: {resp.text}"


@pytest.mark.asyncio
async def test_anonymous_magic_link_request_not_401():
    """Anonymous callers to magic-link/request must not receive 401."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/auth/magic-link/request",
            json={"email": "user@example.com"},
        )
        assert resp.status_code != 401, f"Expected non-401, got {resp.status_code}: {resp.text}"


@pytest.mark.asyncio
async def test_protected_endpoint_still_requires_auth():
    """Endpoints not in AUTH_PUBLIC_PATHS must still return 401 for anonymous callers."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/projects")
        assert resp.status_code == 401, f"Expected 401 for protected /api/v1/projects, got {resp.status_code}"
