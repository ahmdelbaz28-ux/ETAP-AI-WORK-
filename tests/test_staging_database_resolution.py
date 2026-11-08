"""
tests/test_staging_database_resolution.py

Targeted tests verifying:
1. Staging canonically resolves STAGING_DATABASE_URL when DATABASE_URL is unset.
2. Alembic migration gate and configuration use the canonical PostgreSQL URL and do not skip migrations.
3. Fail-closed negative enforcement: SQLite, missing credentials, unknown project ref, and production
   project (kuqwgxzkscqqftcrcuqe) are strictly rejected with StagingGuardError.
4. Health /readyz endpoint enforces persistent PostgreSQL and dedicated staging project ref (guunodspzhcxpmdwwyjv).
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from api.database import (
    get_canonical_database_url,
    get_raw_canonical_database_url,
)
from api.database_migrations import get_alembic_config
from api.staging_guard import (
    DEFAULT_STAGING_PROJECT_REF,
    PROD_SUPABASE_PROJECT_REF,
    StagingGuardError,
)

_VALID_STAGING_PG_URL = (
    f"postgresql://postgres.{DEFAULT_STAGING_PROJECT_REF}:SuperSecret123"
    f"@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"
)
_PROD_PG_URL = (
    f"postgresql://postgres.{PROD_SUPABASE_PROJECT_REF}:SuperSecret123"
    f"@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"
)
_UNKNOWN_REF_PG_URL = (
    "postgresql://postgres.abcdef1234567890abcd:SuperSecret123"
    "@aws-0-eu-central-1.pooler.supabase.com:6543/postgres"
)


def test_staging_resolves_canonical_pg_url_from_staging_database_url(monkeypatch):
    """When ENVIRONMENT=staging and DATABASE_URL is unset, resolves STAGING_DATABASE_URL canonically."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", _VALID_STAGING_PG_URL)

    raw = get_raw_canonical_database_url(validate_staging=True)
    assert raw == _VALID_STAGING_PG_URL

    canonical = get_canonical_database_url(validate_staging=True)
    assert canonical.startswith("postgresql+asyncpg://")
    assert DEFAULT_STAGING_PROJECT_REF in canonical

    cfg = get_alembic_config()
    configured_url = cfg.get_main_option("sqlalchemy.url")
    assert configured_url == canonical


def test_staging_database_resolution_rejects_sqlite(monkeypatch):
    """When ENVIRONMENT=staging, SQLite connection string raises StagingGuardError."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", "sqlite+aiosqlite:///./data/app.db")

    with pytest.raises(StagingGuardError, match="SQLite is strictly forbidden in Staging"):
        get_canonical_database_url(validate_staging=True)

    with pytest.raises(StagingGuardError, match="SQLite is strictly forbidden in Staging"):
        get_alembic_config()


def test_staging_database_resolution_rejects_missing_url(monkeypatch):
    """When ENVIRONMENT=staging and no database URL is set, raises StagingGuardError."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("STAGING_DATABASE_URL", raising=False)

    with pytest.raises(StagingGuardError, match="Missing database configuration"):
        get_canonical_database_url(validate_staging=True)


def test_staging_database_resolution_rejects_production_project(monkeypatch):
    """When ENVIRONMENT=staging and URL targets production project, raises StagingGuardError."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", _PROD_PG_URL)

    with pytest.raises(StagingGuardError, match="targets production Supabase instance"):
        get_canonical_database_url(validate_staging=True)

    with pytest.raises(StagingGuardError, match="targets production Supabase instance"):
        get_alembic_config()


def test_staging_database_resolution_rejects_unknown_project(monkeypatch):
    """When ENVIRONMENT=staging and URL targets an unknown project, raises StagingGuardError."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", _UNKNOWN_REF_PG_URL)

    with pytest.raises(StagingGuardError, match="does not match expected staging reference"):
        get_canonical_database_url(validate_staging=True)


@pytest.mark.asyncio
async def test_readyz_enforces_staging_pg_and_project_ref(monkeypatch):
    """Verify that readyz fails closed in staging if DB is SQLite or targeting wrong ref."""
    from fastapi import FastAPI

    from api.health import router as health_router

    app = FastAPI()
    app.include_router(health_router)
    client = TestClient(app)

    # 1. SQLite in staging -> HTTP 503, ready=False
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("STAGING_DATABASE_URL", "sqlite+aiosqlite:///./data/app.db")
    with patch("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "sqlite"})):
        resp = client.get("/readyz")
        assert resp.status_code == 503
        data = resp.json()
        assert data["ready"] is False

    # 2. Production project in staging -> HTTP 503, ready=False
    monkeypatch.setenv("STAGING_DATABASE_URL", _PROD_PG_URL)
    with patch("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "postgresql"})):
        resp = client.get("/readyz")
        assert resp.status_code == 503
        data = resp.json()
        assert data["ready"] is False

    # 3. Valid Staging PostgreSQL + dedicated project ref -> HTTP 200, ready=True
    monkeypatch.setenv("STAGING_DATABASE_URL", _VALID_STAGING_PG_URL)
    with (
        patch("api.database.check_db_health", AsyncMock(return_value={"status": "healthy", "backend": "postgresql"})),
        patch("api.database_migrations.get_current_db_revision_async", AsyncMock(return_value="017_feature_flags")),
        patch("api.database_migrations.get_head_revision", return_value="017_feature_flags"),
        patch("api.feature_flags.is_flags_initialized_from_db", return_value=True),
    ):
        resp = client.get("/readyz")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ready"] is True
        assert data["checks"]["project_ref"] == DEFAULT_STAGING_PROJECT_REF
