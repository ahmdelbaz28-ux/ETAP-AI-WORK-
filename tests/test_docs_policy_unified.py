"""W-06 — Unified OpenAPI/Swagger/ReDoc docs URL policy regression tests."""

from __future__ import annotations

from pathlib import Path

from api.environment import resolve_docs_url_policy

ROOT = Path(__file__).resolve().parent.parent


def test_strict_production_disables_docs_regardless_of_env_toggles(monkeypatch) -> None:
    """Strict production MUST return (None, None, None) even if ENABLE_DOCS/STAGING flags are true."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("ENABLE_DOCS", "true")
    monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "true")

    assert resolve_docs_url_policy() == (None, None, None)

    monkeypatch.setenv("ENVIRONMENT", "prod")
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("APP_ENV", "prod")
    assert resolve_docs_url_policy() == (None, None, None)


def test_staging_defaults_docs_disabled_fail_closed_and_honors_staging_flag(monkeypatch) -> None:
    """Staging defaults docs OFF (fail-closed per audit 2026-12: the live staging
    Space exposed Swagger publicly) and honors ENABLE_API_DOCS_STAGING /
    ENABLE_DOCS fallback for explicit operator opt-in."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ENV", "staging")
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.delenv("ENABLE_API_DOCS_STAGING", raising=False)
    monkeypatch.delenv("ENABLE_DOCS", raising=False)

    assert resolve_docs_url_policy() == (None, None, None)

    monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "true")
    assert resolve_docs_url_policy() == ("/docs", "/redoc", "/openapi.json")

    monkeypatch.setenv("ENABLE_API_DOCS_STAGING", "false")
    monkeypatch.setenv("ENABLE_DOCS", "true")
    assert resolve_docs_url_policy() == (None, None, None)


def test_development_honors_enable_docs(monkeypatch) -> None:
    """Development/testing environments honor ENABLE_DOCS (default true)."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("ENABLE_DOCS", raising=False)

    assert resolve_docs_url_policy() == ("/docs", "/redoc", "/openapi.json")

    monkeypatch.setenv("ENABLE_DOCS", "0")
    assert resolve_docs_url_policy() == (None, None, None)


def test_both_entrypoints_consume_unified_docs_policy() -> None:
    """api/routes.py and hf-space/app.py must both call resolve_docs_url_policy()."""
    routes_src = (ROOT / "api" / "routes.py").read_text(encoding="utf-8")
    hf_src = (ROOT / "hf-space" / "app.py").read_text(encoding="utf-8")

    assert "resolve_docs_url_policy" in routes_src
    assert "resolve_docs_url_policy" in hf_src
