"""Strict CORS allowlist & /info production exposure tests (Track A / F-PA-1 & A.3)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.cors import CORSMiddleware
from api.environment import get_allowed_cors_origins


def _build_strict_cors_test_app(env: str) -> FastAPI:
    app = FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_allowed_cors_origins(env=env),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
        allow_headers=["x-api-key", "x-trace-id", "content-type", "authorization", "x-csrf-token"],
        expose_headers=["x-trace-id"],
    )
    return app


@pytest.mark.parametrize(
    "env,allowed_origin",
    [
        ("production", "https://etap-ai-work.vercel.app"),
        ("production", "https://ahmdelbaz28-ahmedetap-platform.hf.space"),
        ("staging", "https://etap-ai-work-staging.vercel.app"),
        ("staging", "https://bazahmedux-ahmedetap.hf.space"),
    ],
)
def test_strict_cors_allowlist_and_disallowed_origin(env: str, allowed_origin: str):
    client = TestClient(_build_strict_cors_test_app(env))

    # 1. Disallowed evil origin -> NO ACAO, NO ACAC, 403 on preflight
    evil = "https://evil.example"
    r_get_evil = client.get("/ping", headers={"Origin": evil})
    assert r_get_evil.status_code == 200
    assert "access-control-allow-origin" not in {k.lower() for k in r_get_evil.headers}
    assert "access-control-allow-credentials" not in {k.lower() for k in r_get_evil.headers}

    r_opt_evil = client.options(
        "/ping",
        headers={"Origin": evil, "Access-Control-Request-Method": "GET"},
    )
    assert r_opt_evil.status_code == 403
    assert "access-control-allow-origin" not in {k.lower() for k in r_opt_evil.headers}
    assert "access-control-allow-credentials" not in {k.lower() for k in r_opt_evil.headers}

    # 2. Allowlisted origin -> exact ACAO + credentials=true
    r_get_ok = client.get("/ping", headers={"Origin": allowed_origin})
    assert r_get_ok.status_code == 200
    assert r_get_ok.headers.get("access-control-allow-origin") == allowed_origin
    assert r_get_ok.headers.get("access-control-allow-credentials") == "true"

    r_opt_ok = client.options(
        "/ping",
        headers={"Origin": allowed_origin, "Access-Control-Request-Method": "POST"},
    )
    assert r_opt_ok.status_code == 200
    assert r_opt_ok.headers.get("access-control-allow-origin") == allowed_origin
    assert r_opt_ok.headers.get("access-control-allow-credentials") == "true"

    # 3. No Origin header -> NO ACAO, NO ACAC
    r_no_origin = client.get("/ping")
    assert r_no_origin.status_code == 200
    assert "access-control-allow-origin" not in {k.lower() for k in r_no_origin.headers}
    assert "access-control-allow-credentials" not in {k.lower() for k in r_no_origin.headers}


def test_cors_rejects_wildcard_and_regex():
    app = FastAPI()
    with pytest.raises(ValueError):
        CORSMiddleware(app, allow_origins=["https://etap-ai-work.vercel.app"], allow_origin_regex=".*")

    mw = CORSMiddleware(app, allow_origins=["*", "https://etap-ai-work.vercel.app"])
    assert mw.is_allowed_origin("*") is False
    assert mw.is_allowed_origin("https://evil.example") is False
    assert mw.is_allowed_origin("https://etap-ai-work.vercel.app") is True


def test_hf_space_app_strict_cors_and_info_docs(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ETAP_ENV", raising=False)
    monkeypatch.delenv("NODE_ENV", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ALLOW_SQLITE_IN_PROD", "true")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-jwt-secret-key-for-cors-validation")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-api-key")

    hf_dir = Path(__file__).resolve().parent.parent / "hf-space"
    if str(hf_dir) not in sys.path:
        sys.path.insert(0, str(hf_dir))
    import importlib.util

    spec = importlib.util.spec_from_file_location("_hf_app_prod_isolated", hf_dir / "app.py")
    assert spec is not None and spec.loader is not None
    hf_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hf_module)
    client = TestClient(hf_module.app)

    # evil.example -> no ACAO, no ACAC
    r_evil = client.get("/version", headers={"Origin": "https://evil.example"})
    assert r_evil.status_code == 200
    assert "access-control-allow-origin" not in {k.lower() for k in r_evil.headers}
    assert "access-control-allow-credentials" not in {k.lower() for k in r_evil.headers}

    r_opt_evil = client.options(
        "/api/v1/studies/run",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert r_opt_evil.status_code == 403
    assert "access-control-allow-origin" not in {k.lower() for k in r_opt_evil.headers}
    assert "access-control-allow-credentials" not in {k.lower() for k in r_opt_evil.headers}

    # allowlisted prod origin -> exact ACAO + credentials
    r_ok = client.get("/version", headers={"Origin": "https://etap-ai-work.vercel.app"})
    assert r_ok.status_code == 200
    assert r_ok.headers.get("access-control-allow-origin") == "https://etap-ai-work.vercel.app"
    assert r_ok.headers.get("access-control-allow-credentials") == "true"

    # no origin -> no ACAO
    r_none = client.get("/version")
    assert r_none.status_code == 200
    assert "access-control-allow-origin" not in {k.lower() for k in r_none.headers}
    assert "access-control-allow-credentials" not in {k.lower() for k in r_none.headers}

    # /info in production must NOT advertise /docs
    from api.shared_handlers import VERSION, build_platform_info

    info = build_platform_info()
    assert info["version"] == VERSION
    assert "docs" not in info.get("endpoints", {})
