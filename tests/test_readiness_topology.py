"""
tests/test_readiness_topology.py — Tests for /readyz topology-aware readiness semantics.

Validates:
- ENVIRONMENT=production + single_replica (or unset) + REDIS_URL unset -> 200 OK
  with checks["redis"] == "not_configured_single_replica"
- ENVIRONMENT=production + cluster + REDIS_URL unset -> 503 Service Unavailable
  with checks["redis"] == "not_configured" (fail-closed multi-replica guard)
- ENVIRONMENT=production + unreachable REDIS_URL -> 503 Service Unavailable
  (fail-closed when configured but unreachable)
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.health import router

app = FastAPI()
app.include_router(router)
client = TestClient(app)


@pytest.fixture(autouse=True)
def mock_db_and_schema():
    """Ensure database and schema checks report healthy so readiness isolates Redis.

    The readiness gate fails closed on schema revision mismatch, so both the
    migration head and the database's alembic_version must report the same
    synchronized revision (the test DB is not alembic-migrated).
    """
    with patch(
        "api.health._check_db_health",
        return_value=AsyncMock(return_value={"status": "healthy", "backend": "sqlite"}),
    ), patch(
        "api.database_migrations.get_head_revision",
        return_value="012_test_head",
    ), patch(
        "api.database_migrations.get_current_db_revision_async",
        return_value="012_test_head",
    ):
        yield


def test_readyz_production_single_replica_redis_unconfigured(monkeypatch):
    """Production single_replica without Redis must pass (200 OK) with single_replica tag."""
    # Keep the coherent production trio: the environment-consistency guard
    # (api.environment.resolve_environment) fails closed when ENVIRONMENT,
    # ENV and APP_ENV disagree, so all three must simulate production.
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEPLOYMENT_TOPOLOGY", "single_replica")
    monkeypatch.delenv("REDIS_URL", raising=False)

    with patch("api.health._get_redis_client_func", return_value=lambda: None):
        response = client.get("/readyz")

    assert response.status_code == 200
    data = response.json()
    assert data["ready"] is True
    assert data["checks"]["redis"] == "not_configured_single_replica"


def test_readyz_production_default_topology_redis_unconfigured(monkeypatch):
    """Production with unset DEPLOYMENT_TOPOLOGY defaults to single replica and passes."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("DEPLOYMENT_TOPOLOGY", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)

    with patch("api.health._get_redis_client_func", return_value=lambda: None):
        response = client.get("/readyz")

    assert response.status_code == 200
    data = response.json()
    assert data["ready"] is True
    assert data["checks"]["redis"] == "not_configured_single_replica"


def test_readyz_production_cluster_topology_redis_unconfigured(monkeypatch):
    """Production cluster/multi_replica without Redis must fail closed (503)."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEPLOYMENT_TOPOLOGY", "cluster")
    monkeypatch.delenv("REDIS_URL", raising=False)

    with patch("api.health._get_redis_client_func", return_value=lambda: None):
        response = client.get("/readyz")

    assert response.status_code == 503
    data = response.json()
    assert data["ready"] is False
    assert data["checks"]["redis"] == "not_configured"


def test_readyz_production_unreachable_redis_fails_closed(monkeypatch):
    """When Redis is configured but unreachable, readiness fails closed (503) even in single replica."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DEPLOYMENT_TOPOLOGY", "single_replica")
    monkeypatch.setenv("REDIS_URL", "redis://nonexistent-host:6379/0")

    mock_client = AsyncMock()
    mock_client.ping.side_effect = ConnectionRefusedError("Connection refused")

    with patch("api.health._get_redis_client_func", return_value=lambda: mock_client):
        response = client.get("/readyz")

    assert response.status_code == 503
    data = response.json()
    assert data["ready"] is False
    assert str(data["checks"]["redis"]).startswith("fail: ConnectionRefusedError")


# ── project_ref exposure: public callers never see it; the CD's service key does ──


@pytest.fixture()
def _staging_db_url(monkeypatch):
    """A staging-shaped DATABASE_URL whose Supabase project ref is extractable."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://postgres:pw@db.guunodspzhcxpmdwwyjv.supabase.co:5432/postgres",
    )
    yield


def test_readyz_hides_project_ref_from_public_callers(_staging_db_url, monkeypatch):
    """Security fix (2026-12 audit): the public /readyz payload must not leak the
    Supabase project ref — infrastructure topology that aids targeted attacks."""
    monkeypatch.delenv("ENGINEERING_SERVICE_API_KEY", raising=False)
    monkeypatch.delenv("HF_API_KEY", raising=False)
    resp = client.get("/readyz")
    assert resp.status_code in (200, 503)
    assert "project_ref" not in resp.json().get("checks", {})


def test_readyz_exposes_project_ref_to_authorized_service_key_caller(_staging_db_url, monkeypatch):
    """The staging CD verify gate independently confirms the DB target: readyz must
    include project_ref ONLY when the caller presents the valid service key
    (cd-staging.yml 'verify-staging-backend'; regression of the 2026-12-30 failure
    'Staging Backend readiness missing project_ref')."""
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-service-key-material")
    monkeypatch.delenv("HF_API_KEY", raising=False)
    resp = client.get("/readyz", headers={"X-API-Key": "test-service-key-material"})
    assert resp.status_code in (200, 503)
    body = resp.json()
    assert body.get("checks", {}).get("project_ref") == "guunodspzhcxpmdwwyjv"


def test_readyz_refuses_project_ref_to_wrong_service_key(_staging_db_url, monkeypatch):
    """A wrong key must not unlock the topology field (fail closed)."""
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-service-key-material")
    monkeypatch.delenv("HF_API_KEY", raising=False)
    resp = client.get("/readyz", headers={"X-API-Key": "not-the-key"})
    assert resp.status_code in (200, 503)
    assert "project_ref" not in resp.json().get("checks", {})
