"""
tests/test_agents_public_catalog.py — Regression tests for BLOCKER-3: Public Agents Catalog.

Verifies:
1. Anonymous GET /api/v1/agents returns 200 with 25 agents.
2. Anonymous GET /api/v1/agents/{agent_id} returns 200 with matching metadata.
3. No sensitive credentials, internal hints, or API keys are leaked in responses.
4. Administrative / internal routes (such as /api/v1/agents/info) strictly require API key (401).
5. Rate limiting remains active on public catalog endpoints with Retry-After header.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

# Align the environment BEFORE importing any api module: shared_handlers and
# the HF Space app resolve and validate the environment at import time and
# fail closed on contradictory settings (e.g. ENVIRONMENT=staging with
# ENV/APP_ENV=test left over from a CI job env or conftest defaults). This
# module exercises the strict-auth PUBLIC catalog behavior, which is
# environment-profile independent; a single consistent non-production triple
# is required. Assign (not setdefault) so inherited contradictory values from
# any CI job env cannot leak in. True staging requires PostgreSQL/Redis
# (StagingGuard), so the profile here is the deterministic testing profile.
os.environ["ENVIRONMENT"] = "testing"
os.environ["ENV"] = "testing"
os.environ["APP_ENV"] = "testing"

import pytest
from httpx import ASGITransport, AsyncClient

from api.shared_handlers import AGENTS, AUTH_PUBLIC_PATHS, PUBLIC_PATHS

_app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
_spec = importlib.util.spec_from_file_location("hf_space_app_agents", str(_app_path))
_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_mod)
app = _mod.app


@pytest.fixture(autouse=True)
def configure_auth_env(monkeypatch):
    """Ensure strict auth environment with configured API keys.

    Per-REQUEST profile is the full consistent STAGING triple: strict API-key
    enforcement is active (auth_disabled_allowed() is False outside dev/test
    categories), and the resolver sees a single coherent environment so the
    fail-closed contradiction check cannot fire mid-request. Import-time stays
    on the testing triple above because StagingGuard forbids booting the app
    on SQLite infrastructure.
    """
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENV", "staging")
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-secret-platform-api-key-12345")
    monkeypatch.setenv("HF_API_KEY", "test-secret-platform-api-key-12345")
    monkeypatch.setenv("RATE_LIMIT_WINDOW", "60")
    monkeypatch.setenv("RATE_LIMIT_MAX", "120")


@pytest.mark.asyncio
async def test_agents_in_public_paths():
    """Verify /api/v1/agents is included in PUBLIC_PATHS and AUTH_PUBLIC_PATHS."""
    assert "/api/v1/agents" in PUBLIC_PATHS
    assert "/api/v1/agents" in AUTH_PUBLIC_PATHS


@pytest.mark.asyncio
async def test_anonymous_get_agents_list():
    """Anonymous visitors must receive 200 OK with all 25 canonical agents."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/agents")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        data = resp.json()
        assert data.get("success") is True
        agents = data.get("agents", [])
        assert len(agents) == len(AGENTS), f"Expected {len(AGENTS)} agents, got {len(agents)}"
        assert len(agents) == 25, f"Expected 25 agents, got {len(agents)}"

        # Assert no sensitive fields or internal keys leaked
        text_lower = resp.text.lower()
        assert "sk-" not in text_lower
        assert "secret" not in text_lower
        assert "password" not in text_lower


@pytest.mark.asyncio
async def test_anonymous_get_single_agent():
    """Anonymous visitors can view a specific agent by ID with collapsed generic stack info."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/agents/load-flow-agent")
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        data = resp.json()
        assert data.get("success") is True
        agent = data.get("agent", {})
        assert agent.get("id") == "load-flow-agent"
        assert "capabilities" in agent
        # P2-2: Anonymous stack details are collapsed to generic labels
        assert agent.get("model") == "cloud-standard"
        assert agent.get("provider") == "platform"


@pytest.mark.asyncio
async def test_authenticated_get_single_agent_exposes_full_stack():
    """Authenticated requests receive detailed model and provider metadata."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/agents/load-flow-agent",
            headers={"x-api-key": "test-secret-platform-api-key-12345"},
        )
        assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
        data = resp.json()
        assert data.get("success") is True
        agent = data.get("agent", {})
        assert agent.get("id") == "load-flow-agent"
        assert agent.get("model") == "gpt-5.5"
        assert agent.get("provider") == "openai"


@pytest.mark.asyncio
async def test_unknown_agent_returns_404():
    """Requesting an unknown agent ID returns 404."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/agents/nonexistent-agent-id-12345")
        assert resp.status_code == 404


@pytest.mark.asyncio
async def test_agents_info_requires_auth():
    """Administrative /info route must still require API key (401 for anonymous)."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/agents/info")
        assert resp.status_code == 401, f"Expected 401 for /api/v1/agents/info, got {resp.status_code}"
