"""Tests for A-02: GET /api/v1/agents/health + 27 canonical specialist agents + RBAC/ABAC."""

from __future__ import annotations

import inspect
import uuid

import pytest
from starlette.testclient import TestClient

from api.auth import User, _create_access_token
from api.database import Base, async_session_factory, engine


@pytest.fixture
def strict_auth_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("ENGINEERING_SERVICE_RATE_LIMIT_DISABLED", "true")
    monkeypatch.setenv("ENGINEERING_SERVICE_CACHE_DISABLED", "true")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-a02-api-key")
    monkeypatch.setenv("REDIS_SOCKET_CONNECT_TIMEOUT", "0.2")
    monkeypatch.setenv("REDIS_SOCKET_TIMEOUT", "0.2")


async def _create_user_and_token(role: str, tenant_id: str = "tenant-a02") -> tuple[User, str]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    uid = str(uuid.uuid4())
    user = User(
        id=uid,
        tenant_id=None,
        username=f"a02_{role}_{uid[:8]}",
        email=f"a02_{role}_{uid[:8]}@example.test",
        password_hash="!not-used-for-direct-jwt-test",
        role=role,
        is_active=True,
        account_status="active",
    )
    async with async_session_factory() as session:
        session.add(user)
        await session.commit()

    token = _create_access_token(user_id=uid, role=role, tenant_id=tenant_id)
    return user, token


@pytest.mark.asyncio
async def test_agents_health_rbac_matrix(strict_auth_env):
    """GET /api/v1/agents/health restricts access to admin/operator JWTs and rejects anon/viewer/engineer."""
    from api.routes import app

    _, admin_token = await _create_user_and_token("admin")
    _, operator_token = await _create_user_and_token("operator")
    _, viewer_token = await _create_user_and_token("viewer")
    _, engineer_token = await _create_user_and_token("engineer")

    with TestClient(app) as client:
        # Anonymous -> 401
        r_anon = client.get("/api/v1/agents/health")
        assert r_anon.status_code == 401

        # API key alone without human JWT -> blocked by _HUMAN_ONLY_PREFIXES / require_role
        r_key = client.get(
            "/api/v1/agents/health",
            headers={"X-API-Key": "test-a02-api-key"},
        )
        assert r_key.status_code in (401, 403)

        # Viewer & Engineer -> 403
        assert (
            client.get(
                "/api/v1/agents/health",
                headers={"Authorization": f"Bearer {viewer_token}"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/agents/health",
                headers={"Authorization": f"Bearer {engineer_token}"},
            ).status_code
            == 403
        )

        # Operator & Admin -> 200 with full 27-agent report
        r_op = client.get(
            "/api/v1/agents/health",
            headers={"Authorization": f"Bearer {operator_token}"},
        )
        assert r_op.status_code == 200
        op_body = r_op.json()
        assert op_body["success"] is True
        assert op_body["canonical_count"] == 27
        assert op_body["alias_count"] == 4

        r_admin = client.get(
            "/api/v1/agents/health",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert r_admin.status_code == 200
        body = r_admin.json()
        assert body["status"] == "healthy"
        assert body["canonical_count"] == 27
        assert body["alias_count"] == 4
        assert body["registry_count"] == 31
        assert body["healthy_count"] == 27
        assert body["unhealthy_count"] == 0
        assert body["aliases"] == {
            "harmonic": "harmonic_analysis",
            "opf": "optimal_power_flow",
            "protection": "protection_coordination",
            "unbalanced_load_flow": "load_flow",
        }
        assert len(body["agents"]) == 27
        for entry in body["agents"]:
            assert entry["init_ok"] is True
            assert entry["class_name"]
            assert entry["prompt_handle"]
            assert entry["prompt_loaded"] is True


@pytest.mark.asyncio
async def test_agents_health_reports_degraded_when_agent_missing(
    strict_auth_env, monkeypatch: pytest.MonkeyPatch
):
    """If create_agent_registry omits an agent, /api/v1/agents/health flags degraded without masking it."""
    import agents.registry as registry_mod
    from api.routes import app

    _, admin_token = await _create_user_and_token("admin")
    orig_create = registry_mod.create_agent_registry

    def _partial_registry():
        reg = dict(orig_create())
        reg.pop("weather", None)
        return reg

    with TestClient(app) as client:
        monkeypatch.setattr(registry_mod, "create_agent_registry", _partial_registry)
        resp = client.get(
            "/api/v1/agents/health",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["healthy_count"] == 26
    assert body["unhealthy_count"] == 1
    weather_row = next(a for a in body["agents"] if a["key"] == "weather")
    assert weather_row["init_ok"] is False
    assert weather_row["class_name"] is None


def test_all_27_canonical_agents_contract_and_async_execute():
    """Verify every one of 27 canonical keys initializes, loads metadata, and exposes async execute."""
    from agents.base import BaseAgent
    from agents.registry import (
        AGENT_KEY_ALIASES,
        CANONICAL_AGENT_KEYS,
        create_agent_registry,
    )

    assert len(CANONICAL_AGENT_KEYS) == 27
    assert len(AGENT_KEY_ALIASES) == 4

    registry = create_agent_registry()
    assert len(registry) == 31

    for key in sorted(CANONICAL_AGENT_KEYS):
        agent = registry[key]
        assert isinstance(agent, BaseAgent)
        assert inspect.iscoroutinefunction(agent.execute)
        info = agent.get_agent_info()
        assert bool(getattr(agent, "_system_prompt", None)) is True
        assert info["prompt_handle"]

    for alias, target in AGENT_KEY_ALIASES.items():
        assert registry[alias] is registry[target]
