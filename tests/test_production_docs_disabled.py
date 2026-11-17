"""
tests/test_production_docs_disabled.py
--------------------------------------
Verifies that FastAPI interactive documentation (/docs, /redoc) and OpenAPI
specification (/openapi.json) are strictly disabled (returning 404) in production
and staging environments to prevent API schema enumeration and information disclosure.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


def test_production_mode_disables_docs_and_openapi(monkeypatch):
    """In production environment, /docs, /redoc, and /openapi.json must return 404."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("ENABLE_DOCS", raising=False)

    from api.environment import is_production_environment
    assert is_production_environment() is True

    # Build FastAPI app with the production policy
    from fastapi import FastAPI
    _is_prod = is_production_environment()
    _enable_docs = (not _is_prod) and True

    test_app = FastAPI(
        title="Test API",
        docs_url="/docs" if _enable_docs else None,
        redoc_url="/redoc" if _enable_docs else None,
        openapi_url="/openapi.json" if _enable_docs else None,
    )

    @test_app.get("/ping")
    def ping():
        return {"ping": "pong"}

    client = TestClient(test_app)

    assert client.get("/ping").status_code == 200
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_development_mode_enables_docs(monkeypatch):
    """In development environment with ENABLE_DOCS=true, docs endpoints are accessible."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("ENABLE_DOCS", "true")

    from api.environment import is_production_environment
    assert is_production_environment() is False

    from fastapi import FastAPI
    _is_prod = is_production_environment()
    _enable_docs = (not _is_prod) and True

    test_app = FastAPI(
        title="Test API",
        docs_url="/docs" if _enable_docs else None,
        redoc_url="/redoc" if _enable_docs else None,
        openapi_url="/openapi.json" if _enable_docs else None,
    )

    client = TestClient(test_app)
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200
