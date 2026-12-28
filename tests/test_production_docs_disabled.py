"""
tests/test_production_docs_disabled.py
--------------------------------------
Verifies that FastAPI interactive documentation (/docs, /redoc) and OpenAPI
specification (/openapi.json) are strictly disabled (returning 404) in production
and staging environments on the ACTUAL production application instances (hf-space/app.py and api/routes.py)
to prevent API schema enumeration and information disclosure.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from starlette.testclient import TestClient


@pytest.fixture(autouse=True)
def _mock_matching_alembic_head():
    """Ensure readiness check passes in production tests by reporting database schema matching Alembic head."""
    with patch(
        "api.database_migrations.get_current_db_revision_async",
        new=AsyncMock(return_value="023_add_dual_control_audit_events_table"),
    ), patch(
        "api.database_migrations.get_head_revision",
        return_value="023_add_dual_control_audit_events_table",
    ):
        yield


@pytest.fixture
def prod_hf_app():
    """Load actual hf-space/app.py under production configuration and restore env on teardown."""
    keys = (
        "ENVIRONMENT",
        "ENV",
        "APP_ENV",
        "ALLOW_SQLITE_IN_PROD",
        "DATABASE_URL",
        "AUTH_DISABLED",
        "ENGINEERING_SERVICE_AUTH_DISABLED",
        "ETAP_ALLOWED_HOSTS",
    )
    saved = {k: os.environ.get(k) for k in keys}
    os.environ["ENVIRONMENT"] = "production"
    os.environ["ENV"] = "production"
    os.environ["APP_ENV"] = "production"
    os.environ["ALLOW_SQLITE_IN_PROD"] = "true"
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
    os.environ["AUTH_DISABLED"] = "false"
    os.environ["ENGINEERING_SERVICE_AUTH_DISABLED"] = "false"
    # Launch-audit R16: strict production enables HostValidationMiddleware
    # (fail-closed, empty allow-list) — the TestClient speaks to "testserver",
    # so it must be allowlisted for requests to reach the docs-disabled
    # assertions (same pattern as the production auth tests, F-6d26745c19).
    os.environ["ETAP_ALLOWED_HOSTS"] = "testserver"

    try:
        app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
        spec = importlib.util.spec_from_file_location("hf_space_prod_docs_app", app_path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["hf_space_prod_docs_app"] = mod
        spec.loader.exec_module(mod)
        yield mod.app
    finally:
        sys.modules.pop("hf_space_prod_docs_app", None)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@pytest.fixture
def prod_routes_app():
    """Load actual api/routes.py under production configuration and restore env/app on teardown."""
    keys = (
        "ENVIRONMENT",
        "ENV",
        "APP_ENV",
        "ALLOW_SQLITE_IN_PROD",
        "DATABASE_URL",
        "AUTH_DISABLED",
        "ENGINEERING_SERVICE_AUTH_DISABLED",
        "ETAP_ALLOWED_HOSTS",
    )
    saved = {k: os.environ.get(k) for k in keys}
    os.environ["ENVIRONMENT"] = "production"
    os.environ["ENV"] = "production"
    os.environ["APP_ENV"] = "production"
    os.environ["ALLOW_SQLITE_IN_PROD"] = "true"
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
    os.environ["AUTH_DISABLED"] = "false"
    os.environ["ENGINEERING_SERVICE_AUTH_DISABLED"] = "false"
    # Launch-audit R16: strict production enables HostValidationMiddleware
    # (fail-closed, empty allow-list) — the TestClient speaks to "testserver",
    # so it must be allowlisted for requests to reach the docs-disabled
    # assertions (same pattern as the production auth tests, F-6d26745c19).
    os.environ["ETAP_ALLOWED_HOSTS"] = "testserver"

    import api.routes as routes_mod

    try:
        importlib.reload(routes_mod)
        yield routes_mod.app
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        importlib.reload(routes_mod)


def test_hf_space_app_production_docs_disabled(prod_hf_app):
    """Verify that actual hf-space app disables all docs and schemas in production."""
    assert prod_hf_app.docs_url is None
    assert prod_hf_app.redoc_url is None
    assert prod_hf_app.openapi_url is None

    client = TestClient(prod_hf_app, raise_server_exceptions=False)

    # Documentation and OpenAPI routes must return 404
    for doc_path in (
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/v1/docs",
        "/api/v1/redoc",
        "/api/v1/openapi.json",
    ):
        res = client.get(doc_path)
        assert res.status_code == 404, f"Expected 404 for {doc_path} in production, got {res.status_code}"

    # Essential platform health endpoints must remain accessible with 200 OK
    assert client.get("/health").status_code == 200
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200


def test_api_routes_app_production_docs_disabled(prod_routes_app):
    """Verify that actual api/routes.py app disables all docs and schemas in production."""
    assert prod_routes_app.docs_url is None
    assert prod_routes_app.openapi_url is None

    client = TestClient(prod_routes_app, raise_server_exceptions=False)

    # Documentation routes must return 404
    for doc_path in (
        "/docs",
        "/openapi.json",
        "/api/v1/docs",
        "/api/v1/redoc",
        "/api/v1/openapi.json",
    ):
        res = client.get(doc_path)
        assert res.status_code == 404, f"Expected 404 for {doc_path} in production, got {res.status_code}"

    # Health endpoints remain operational
    assert client.get("/health").status_code == 200
    assert client.get("/readyz").status_code == 200
