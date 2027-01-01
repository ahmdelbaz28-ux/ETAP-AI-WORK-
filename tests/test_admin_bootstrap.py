"""
tests/test_admin_bootstrap.py — Regression tests for P0-4: First registrant privilege escalation prevention.

Verifies:
1. First user registration without INITIAL_ADMIN_EMAIL/INITIAL_ADMIN_TOKEN receives role 'viewer' (never 'admin').
2. Registration matching INITIAL_ADMIN_EMAIL and presenting valid X-Initial-Admin-Token receives role 'admin'.
"""

import importlib.util
import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from api.csrf import generate_csrf_token

_app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
_spec = importlib.util.spec_from_file_location("hf_space_app_bootstrap", str(_app_path))
_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_mod)
app = _mod.app


@pytest.mark.asyncio
async def test_first_user_registration_is_viewer_not_admin(monkeypatch):
    """First registration on fresh DB without admin bootstrap config receives 'viewer' role."""
    monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "")
    monkeypatch.setenv("INITIAL_ADMIN_TOKEN", "")
    monkeypatch.setenv("RESEND_WELCOME_EMAIL_ENABLED", "false")

    unique = uuid.uuid4().hex[:8]
    email = f"user_{unique}@example.com"
    username = f"user_{unique}"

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
                "username": username,
                "email": email,
                "password": "SecurePassword123!@#",
            },
            headers=headers,
        )
        assert resp.status_code in (200, 201), f"Registration failed: {resp.text}"
        data = resp.json()
        assert data.get("role") == "viewer", f"Expected role 'viewer', got {data.get('role')}"


@pytest.fixture(autouse=True)
async def _preserve_users():
    """Every test here may wipe the admins (to simulate a fresh database); the seeded
    test admin is put back afterwards (tests/conftest.py::preserve_users)."""
    from tests.conftest import preserve_users

    async with preserve_users():
        yield


@pytest.mark.asyncio
async def test_admin_bootstrap_with_matching_email_and_token(monkeypatch):
    """Registration matching INITIAL_ADMIN_EMAIL and valid X-Initial-Admin-Token receives 'admin'."""
    from sqlalchemy import delete

    from api.auth import User
    from api.database import async_session

    # Clean existing admins from DB to simulate fresh DB bootstrap
    async with async_session() as db:
        await db.execute(delete(User).where(User.role == "admin"))
        await db.commit()

    admin_token = "secret-bootstrap-token-998877"
    unique = uuid.uuid4().hex[:8]
    admin_email = f"bootstrap_admin_{unique}@example.com"
    admin_username = f"admin_{unique}"

    monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", admin_email)
    monkeypatch.setenv("INITIAL_ADMIN_TOKEN", admin_token)
    monkeypatch.setenv("RESEND_WELCOME_EMAIL_ENABLED", "false")

    csrf_token = generate_csrf_token()
    headers = {
        "x-csrf-token": csrf_token,
        "x-initial-admin-token": admin_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/auth/register",
            json={
                "username": admin_username,
                "email": admin_email,
                "password": "AdminSecurePassword123!@#",
            },
            headers=headers,
        )
        assert resp.status_code in (200, 201), f"Admin registration failed: {resp.text}"
        data = resp.json()
        assert data.get("role") == "admin", f"Expected role 'admin', got {data.get('role')}"
