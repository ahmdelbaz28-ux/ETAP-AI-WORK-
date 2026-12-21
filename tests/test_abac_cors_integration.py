"""ABAC and CORS Integration Verification Suite on Hugging Face Space App.

Tests required by Section 1:
- OPTIONS preflight for /api/v1/studies/run
- OPTIONS preflight for /api/v1/chat/stream
- Origin: https://etap-ai-work-staging.vercel.app
- Request headers: Authorization, Content-Type, X-User-LLM-Key
- Correct CORS preflight response headers (Allow-Origin, Allow-Methods, Allow-Headers)
- Absence of JWT on actual request is strictly rejected with 401 (with CORS headers attached)
- Valid customer JWT permits authorized route
- Internal service key does NOT grant access to customer routes
- verify_security_wiring() runtime assertion proves CORS is outermost layer wrapping ABAC and RASP
"""

from __future__ import annotations

import os
import sys

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

# Ensure hf-space is accessible
_HF_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "hf-space"))
if _HF_DIR not in sys.path:
    sys.path.insert(0, _HF_DIR)

import app as hf_module

from api.auth import AuthService, User, _hash_password
from api.csrf import generate_csrf_token
from api.database import async_session_factory, init_db
from security.wiring import verify_security_wiring

STAGING_ORIGIN = "https://etap-ai-work-staging.vercel.app"

MINI_SYSTEM = {
    "base_mva": 100.0,
    "buses": [
        {
            "bus_id": 1,
            "voltage_magnitude": 1.0,
            "voltage_angle": 0.0,
            "bus_type": "slack",
            "base_kv": 20.0,
        },
        {
            "bus_id": 2,
            "voltage_magnitude": 1.0,
            "voltage_angle": 0.0,
            "bus_type": "pq",
            "base_kv": 20.0,
        },
        {
            "bus_id": 3,
            "voltage_magnitude": 1.0,
            "voltage_angle": 0.0,
            "bus_type": "pv",
            "base_kv": 20.0,
        },
    ],
    "lines": [
        {"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.02, "x1": 0.08, "bshunt1": 0.0},
        {"line_id": 2, "from_bus_id": 2, "to_bus_id": 3, "r1": 0.02, "x1": 0.08, "bshunt1": 0.0},
    ],
    "generators": [
        {"generator_id": 1, "bus_id": 1, "internal_voltage_mag": 1.0},
        {"generator_id": 2, "bus_id": 3, "internal_voltage_mag": 1.0},
    ],
    "loads": [
        {"load_id": 1, "bus_id": 2, "p_mw": 0.8, "q_mvar": 0.6},
    ],
    "transformers": [],
}


@pytest.fixture(autouse=True)
def configure_security_environment(monkeypatch):
    """Enforce security auth policies across all integration tests in this module."""
    monkeypatch.delenv("AUTH_DISABLED", raising=False)
    monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENV", "staging")
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test_canonical_key_9999")
    monkeypatch.setenv("INTERNAL_SERVICE_KEY", "test_dedicated_internal_key_5555")


@pytest.fixture(scope="module")
def hf_app():
    return hf_module.app


@pytest.fixture
async def seed_engineer_user():
    """Ensure engineer_01 exists in database for valid JWT test."""
    await init_db()
    async with async_session_factory() as session:
        u = (await session.execute(select(User).where(User.id == "engineer_01"))).scalar_one_or_none()
        if not u:
            u = User(
                id="engineer_01",
                username="engineer_01",
                email="engineer01@staging.local",
                password_hash=_hash_password("Password123!"),
                role="engineer",
                tenant_id="tenant_staging_01",
                is_active=True,
            )
            session.add(u)
            await session.commit()
    return "engineer_01"


@pytest.mark.asyncio
async def test_security_wiring_verification_assertion(hf_app):
    """Verify runtime security wiring assertion: CORS is outermost layer wrapping ABAC and RASP."""
    wiring = verify_security_wiring(hf_app)
    assert wiring["CORSMiddleware"] is True, f"CORSMiddleware must be present: {wiring}"
    assert wiring["ABACMiddleware"] is True, f"ABACMiddleware must be present: {wiring}"
    assert wiring["RASPMiddleware"] is True, f"RASPMiddleware must be present: {wiring}"
    assert wiring["cors_outermost"] is True, (
        f"CORSMiddleware must be the outermost layer wrapping ABAC/RASP: {wiring}"
    )


@pytest.mark.asyncio
async def test_cors_preflight_studies_run(hf_app):
    """OPTIONS preflight for /api/v1/studies/run with Origin https://etap-ai-work-staging.vercel.app."""
    transport = ASGITransport(app=hf_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.options(
            "/api/v1/studies/run",
            headers={
                "Origin": STAGING_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type, X-User-LLM-Key",
            },
        )
        assert resp.status_code == 200, f"Expected 200 for preflight, got {resp.status_code}: {resp.text}"
        allow_origin = resp.headers.get("access-control-allow-origin")
        assert allow_origin == STAGING_ORIGIN or allow_origin == "*", (
            f"Expected Allow-Origin {STAGING_ORIGIN}, got {allow_origin}"
        )
        allow_methods = resp.headers.get("access-control-allow-methods", "").upper()
        assert "POST" in allow_methods, f"Expected POST in allow-methods: {allow_methods}"
        allow_headers = resp.headers.get("access-control-allow-headers", "").lower()
        for h in ("authorization", "content-type", "x-user-llm-key"):
            assert h in allow_headers or "*" in allow_headers, (
                f"Expected header '{h}' in access-control-allow-headers: {allow_headers}"
            )


@pytest.mark.asyncio
async def test_cors_preflight_chat_stream(hf_app):
    """OPTIONS preflight for /api/v1/chat/stream with Origin https://etap-ai-work-staging.vercel.app."""
    transport = ASGITransport(app=hf_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.options(
            "/api/v1/chat/stream",
            headers={
                "Origin": STAGING_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Authorization, Content-Type, X-User-LLM-Key",
            },
        )
        assert resp.status_code == 200, f"Expected 200 for preflight, got {resp.status_code}: {resp.text}"
        allow_origin = resp.headers.get("access-control-allow-origin")
        assert allow_origin == STAGING_ORIGIN or allow_origin == "*", (
            f"Expected Allow-Origin {STAGING_ORIGIN}, got {allow_origin}"
        )


@pytest.mark.asyncio
async def test_actual_request_without_jwt_rejected_with_cors_headers(hf_app):
    """Verify that unauthenticated POST /api/v1/studies/run returns 401 WITH CORS headers attached."""
    transport = ASGITransport(app=hf_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/studies/run",
            headers={
                "Origin": STAGING_ORIGIN,
                "Content-Type": "application/json",
            },
            json={
                "study_type": "load_flow",
                "system": MINI_SYSTEM,
            },
        )
        # Unauthenticated request MUST be rejected
        assert resp.status_code in (401, 403), f"Expected 401/403 for missing auth, got {resp.status_code}: {resp.text}"
        # Response MUST carry CORS header so frontend can read it
        allow_origin = resp.headers.get("access-control-allow-origin")
        assert allow_origin == STAGING_ORIGIN or allow_origin == "*", (
            f"Expected CORS header on 401 response for {STAGING_ORIGIN}, got: {allow_origin}"
        )


@pytest.mark.asyncio
async def test_internal_key_cannot_access_customer_routes(hf_app):
    """Verify that dedicated internal key does NOT grant access to customer studies endpoint."""
    transport = ASGITransport(app=hf_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/studies/run",
            headers={
                "Origin": STAGING_ORIGIN,
                "X-Internal-Service-Key": "test_dedicated_internal_key_5555",
                "Content-Type": "application/json",
            },
            json={
                "study_type": "load_flow",
                "system": MINI_SYSTEM,
            },
        )
        # Internal service key must be rejected on customer study routes
        assert resp.status_code in (401, 403), (
            f"Expected 401/403 when calling customer route with internal key, got: {resp.status_code}"
        )
        allow_origin = resp.headers.get("access-control-allow-origin")
        assert allow_origin == STAGING_ORIGIN or allow_origin == "*", (
            f"Expected CORS header on rejection response for {STAGING_ORIGIN}, got: {allow_origin}"
        )


@pytest.mark.asyncio
async def test_valid_jwt_permits_authorized_route(hf_app, seed_engineer_user):
    """Verify that a valid customer JWT allows the request to pass ABAC and reach the application handler."""
    token = AuthService.create_access_token(
        user_id=seed_engineer_user,
        role="engineer",
        tenant_id="tenant_staging_01",
    )
    csrf_token = generate_csrf_token()
    transport = ASGITransport(app=hf_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/studies/run",
            headers={
                "Origin": STAGING_ORIGIN,
                "Authorization": f"Bearer {token}",
                "X-CSRF-Token": csrf_token,
                "Content-Type": "application/json",
            },
            json={
                "study_type": "load_flow",
                "system": MINI_SYSTEM,
            },
        )
        # Should not be rejected by ABAC or CORS (status 200)
        assert resp.status_code in (200, 201), (
            f"Expected successful study execution with valid JWT, got {resp.status_code}: {resp.text}"
        )
        data = resp.json()
        assert data.get("success") is True, f"Study execution should succeed: {data}"
        allow_origin = resp.headers.get("access-control-allow-origin")
        assert allow_origin == STAGING_ORIGIN or allow_origin == "*", (
            f"Expected CORS header on successful response for {STAGING_ORIGIN}, got: {allow_origin}"
        )
