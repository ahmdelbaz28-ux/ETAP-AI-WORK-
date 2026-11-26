"""
test_info_endpoint_auth_restriction.py
=======================================
Tests for C.3 — /info and /api/v1/info endpoint auth restriction.

Design contract:
- /api/v1/info is a PUBLIC endpoint (listed in _public_api_paths).
- Unauthenticated requests always get HTTP 200 with restricted payload:
    {"name": ..., "version": ..., "status": "healthy"}
- Authenticated requests get the full payload (name, version, agents, standards, etc.)

Track C.3 — Round 13 Master Closure (meta/honesty-metadata)
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

HF_SPACE_DIR = str(Path(__file__).resolve().parent.parent / "hf-space")
REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)
if HF_SPACE_DIR not in sys.path:
    sys.path.insert(0, HF_SPACE_DIR)

_HF_APP = None
_HF_APP_ERROR = None
try:
    import app as hf_app_module

    _HF_APP = hf_app_module.app
except Exception as exc:
    _HF_APP_ERROR = str(exc)


@pytest.fixture(scope="module")
def hf_client():
    """Lightweight test client for hf-space/app.py."""
    if _HF_APP is None:
        pytest.skip(f"hf-space/app.py not importable: {_HF_APP_ERROR}")
    from fastapi.testclient import TestClient

    return TestClient(_HF_APP, raise_server_exceptions=False)


@pytest.fixture(scope="module")
def eng_client():
    """Lightweight test client for api/health.py router mounted on FastAPI."""
    try:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api.health import router

        app = FastAPI()

        @app.middleware("http")
        async def _inject_trace_id(request, call_next):
            request.state.trace_id = "test-trace-c3"
            return await call_next(request)

        app.include_router(router)
        return TestClient(app)
    except Exception as exc:
        pytest.skip(f"api/health.py not importable in this env: {exc}")


class TestInfoEndpointAlwaysPublic:
    """The endpoint must always return 200 (public route — backward compat)."""

    def test_info_returns_200_no_auth(self, hf_client):
        resp = hf_client.get("/api/v1/info")
        assert resp.status_code == 200, f"/api/v1/info without auth returned {resp.status_code}"

    def test_info_root_returns_200_no_auth(self, hf_client):
        resp = hf_client.get("/info")
        assert resp.status_code == 200, f"/info without auth returned {resp.status_code}"

    def test_info_always_has_name_and_version(self, hf_client):
        resp = hf_client.get("/api/v1/info")
        assert resp.status_code == 200
        body = resp.json()
        assert "name" in body, "Response must always include 'name'"
        assert "version" in body, "Response must always include 'version'"

    def test_info_health_router_200(self, eng_client):
        resp = eng_client.get("/api/v1/info")
        assert resp.status_code == 200


class TestInfoEndpointPayloadContract:
    """The public (unauthenticated) payload must NOT expose sensitive enumeration data."""

    def test_info_payload_has_name_and_restricts_agents(self, hf_client):
        body = hf_client.get("/api/v1/info").json()
        assert isinstance(body.get("name"), str) and len(body["name"]) > 0
        assert isinstance(body.get("version"), str) and len(body["version"]) > 0
        assert "agents" not in body, "Unauthenticated /info must not expose 'agents'"
        assert "standards" not in body, "Unauthenticated /info must not expose 'standards'"

    def test_info_authenticated_returns_full_payload(self, hf_client):
        body = hf_client.get(
            "/api/v1/info", headers={"Authorization": "Bearer test-token"}
        ).json()
        assert "agents" in body
        assert "standards" in body


class TestInfoEndpointHealthRouter:
    """Tests for the api/health.py router's /info endpoint."""

    def test_health_router_info_restricted_without_auth(self, eng_client):
        body = eng_client.get("/api/v1/info").json()
        assert "name" in body
        assert "version" in body
        assert "status" in body
        assert "agent_count" not in body
        assert "modules" not in body

    def test_health_router_info_full_with_auth(self, eng_client):
        body = eng_client.get(
            "/api/v1/info", headers={"Authorization": "Bearer test-token"}
        ).json()
        assert "agent_count" in body
        assert "modules" in body
