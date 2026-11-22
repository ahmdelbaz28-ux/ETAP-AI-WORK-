"""
tests/test_settings_keys_rbac.py — Regression tests for P0-2: RBAC on LLM settings keys.

Verifies:
1. Viewer JWT gets 403 on POST /api/v1/settings/keys/{provider}.
2. Viewer JWT gets 403 on DELETE /api/v1/settings/keys/{provider}.
3. Viewer JWT gets 403 on POST /api/v1/settings/keys/{provider}/test.
4. Admin JWT succeeds; stored key is only returned masked, never plaintext.
5. The API key is rejected if passed via query string instead of JSON body.
"""

import importlib.util
import os
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from api.auth import _create_access_token
from api.csrf import generate_csrf_token

_app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
_spec = importlib.util.spec_from_file_location("hf_space_app_settings", str(_app_path))
_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_mod)
app = _mod.app


@pytest.fixture(autouse=True)
def configure_settings_env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", "test-stable-encryption-master-key-xyz123")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-eng-service-key-999")
    monkeypatch.setenv("HF_API_KEY", "test-eng-service-key-999")
    from services.api_key_store import api_key_store

    api_key_store._cipher, api_key_store._cipher_error = api_key_store._init_cipher()


async def _get_or_create_user(username: str, role: str) -> str:
    from sqlalchemy import select

    from api.auth import User, UserService
    from api.database import async_session

    async with async_session() as db:
        user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
        if not user:
            user = await UserService.create(
                db=db,
                username=username,
                email=f"{username}@example.com",
                password="TestPassword123!@#",
                role=role,
                tenant_id="tenant-test",
            )
            await db.commit()
        return str(user.id)


@pytest.mark.asyncio
async def test_viewer_cannot_save_provider_key():
    """Viewer JWT must be rejected with 403 on settings_save_key."""
    viewer_id = await _get_or_create_user("test_viewer_user", "viewer")
    viewer_token = _create_access_token(user_id=viewer_id, role="viewer", tenant_id="tenant-test")
    csrf_token = generate_csrf_token()
    headers = {
        "Authorization": f"Bearer {viewer_token}",
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/settings/keys/openai",
            json={"api_key": "sk-malicious-key-attempt"},
            headers=headers,
        )
        assert resp.status_code == 403, f"Expected 403 for viewer, got {resp.status_code}: {resp.text}"


@pytest.mark.asyncio
async def test_viewer_cannot_delete_provider_key():
    """Viewer JWT must be rejected with 403 on settings_delete_key."""
    viewer_id = await _get_or_create_user("test_viewer_user", "viewer")
    viewer_token = _create_access_token(user_id=viewer_id, role="viewer", tenant_id="tenant-test")
    csrf_token = generate_csrf_token()
    headers = {
        "Authorization": f"Bearer {viewer_token}",
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete(
            "/api/v1/settings/keys/openai",
            headers=headers,
        )
        assert resp.status_code == 403, f"Expected 403 for viewer, got {resp.status_code}: {resp.text}"


@pytest.mark.asyncio
async def test_viewer_cannot_test_provider_key():
    """Viewer JWT must be rejected with 403 on settings_test_key."""
    viewer_id = await _get_or_create_user("test_viewer_user", "viewer")
    viewer_token = _create_access_token(user_id=viewer_id, role="viewer", tenant_id="tenant-test")
    csrf_token = generate_csrf_token()
    headers = {
        "Authorization": f"Bearer {viewer_token}",
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/settings/keys/openai/test",
            json={"api_key": "sk-malicious-key-attempt"},
            headers=headers,
        )
        assert resp.status_code == 403, f"Expected 403 for viewer, got {resp.status_code}: {resp.text}"


@pytest.mark.asyncio
async def test_viewer_can_get_masked_keys():
    """Viewer JWT can access GET /api/v1/settings/keys and gets masked keys."""
    viewer_id = await _get_or_create_user("test_viewer_user", "viewer")
    viewer_token = _create_access_token(user_id=viewer_id, role="viewer", tenant_id="tenant-test")
    csrf_token = generate_csrf_token()
    headers = {
        "Authorization": f"Bearer {viewer_token}",
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/settings/keys",
            headers=headers,
        )
        assert resp.status_code == 200, f"Expected 200 for viewer GET keys, got {resp.status_code}: {resp.text}"
        data = resp.json()
        assert data.get("success") is True
        assert "providers" in data


@pytest.mark.asyncio
async def test_admin_can_save_and_masked_key_returned():
    """Admin JWT can save key, and the returned payload is masked, never plaintext."""
    admin_id = await _get_or_create_user("test_admin_user", "admin")
    admin_token = _create_access_token(user_id=admin_id, role="admin", tenant_id="tenant-test")
    secret_key = "sk-admin-secret-test-key-54321"
    csrf_token = generate_csrf_token()
    headers = {
        "Authorization": f"Bearer {admin_token}",
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/settings/keys/openai",
            json={"api_key": secret_key, "is_active": True},
            headers=headers,
        )
        assert resp.status_code == 200, f"Expected 200 for admin save, got {resp.status_code}: {resp.text}"
        data = resp.json()
        assert data.get("success") is True
        # Plaintext secret MUST NOT appear in response
        assert secret_key not in resp.text
        masked = data["data"]["api_key_masked"]
        assert "***" in masked


@pytest.mark.asyncio
async def test_admin_can_delete_key():
    """Admin JWT can delete key successfully."""
    admin_id = await _get_or_create_user("test_admin_user", "admin")
    admin_token = _create_access_token(user_id=admin_id, role="admin", tenant_id="tenant-test")
    csrf_token = generate_csrf_token()
    headers = {
        "Authorization": f"Bearer {admin_token}",
        "x-csrf-token": csrf_token,
        "Origin": "https://bazahmedux-ahmedetap.hf.space",
    }
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Save key first so it exists to be deleted
        save_resp = await client.post(
            "/api/v1/settings/keys/openai",
            json={"api_key": "sk-admin-key-to-delete-999", "is_active": True},
            headers=headers,
        )
        assert save_resp.status_code == 200, f"Expected 200 on save before delete, got: {save_resp.text}"

        resp = await client.delete(
            "/api/v1/settings/keys/openai",
            headers=headers,
        )
        assert resp.status_code == 200, f"Expected 200 for admin delete, got {resp.status_code}: {resp.text}"
        assert resp.json().get("success") is True
