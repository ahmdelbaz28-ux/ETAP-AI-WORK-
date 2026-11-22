"""
tests/test_registration_modes.py — Regression tests for BLOCKER-1: Controlled Beta vs Open Beta Registration.

Verifies:
1. When REGISTRATION_MODE is 'INVITE_ONLY', uninvited signup returns 403 Forbidden.
2. When REGISTRATION_MODE is 'OPEN', uninvited signup creates user with role 'viewer'.
"""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from api.csrf import generate_csrf_token

_app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
_spec = importlib.util.spec_from_file_location("hf_space_app_reg", str(_app_path))
_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_mod)
app = _mod.app


@pytest.fixture(autouse=True)
def configure_auth_env(monkeypatch):
    """Ensure strict auth environment."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-secret-platform-api-key-12345")
    monkeypatch.setenv("HF_API_KEY", "test-secret-platform-api-key-12345")


@pytest.mark.asyncio
async def test_registration_invite_only_blocks_uninvited(monkeypatch):
    """When REGISTRATION_MODE is INVITE_ONLY, registering without token returns 403."""
    monkeypatch.setenv("REGISTRATION_MODE", "INVITE_ONLY")
    csrf_token = generate_csrf_token()
    headers = {
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/auth/register",
            json={
                "username": f"uninvited_{int(time.time())}",
                "email": f"uninvited_{int(time.time())}@example.com",
                "password": "SecurePass123!@#",
            },
            headers=headers,
        )
        assert resp.status_code == 403, f"Expected 403, got {resp.status_code}: {resp.text}"
        assert "invited beta customers" in resp.text.lower()


@pytest.mark.asyncio
async def test_registration_open_mode_allows_signup(monkeypatch):
    """When REGISTRATION_MODE is OPEN, registering without token succeeds with role viewer."""
    monkeypatch.setenv("REGISTRATION_MODE", "OPEN")
    csrf_token = generate_csrf_token()
    headers = {
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    uname = f"open_user_{int(time.time())}"
    uemail = f"{uname}@example.com"
    upass = "SecurePass123!@#"

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/auth/register",
            json={
                "username": uname,
                "email": uemail,
                "password": upass,
            },
            headers=headers,
        )
        assert resp.status_code in (200, 201), f"Expected 200/201 in OPEN mode, got {resp.status_code}: {resp.text}"

        # Login and verify viewer role
        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"email": uemail, "password": upass},
            headers=headers,
        )
        assert login_resp.status_code == 200
        token = login_resp.json().get("access_token")
        assert token

        me_resp = await client.get(
            "/api/v1/auth/me",
            headers={**headers, "Authorization": f"Bearer {token}"},
        )
        assert me_resp.status_code == 200
        assert me_resp.json().get("role") == "viewer"
