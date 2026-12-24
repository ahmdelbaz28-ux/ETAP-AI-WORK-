"""Regression tests for export commit + Pure ASGI HF middleware + refresh session reuse."""

from __future__ import annotations

import ast
import importlib.util
import logging
import logging.config
import sys
import uuid
import warnings
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.middleware.base import BaseHTTPMiddleware

from api.database import async_session
from api.export import ExportHistory

_REPO_ROOT = Path(__file__).resolve().parent.parent
# Matches seeded admin user in tests/conftest.py (# NOSONAR test credential constant, not a real secret)
_SEEDED_ADMIN_USER = "export_reg_admin"  # 2026-12-24: dedicated user — see hermetic seed below
_SEEDED_TEST_PASSWORD = "Str0ngP@ss!"  # NOSONAR test credential constant, not a real secret


def _load_hf_space_module():
    """Load hf-space/app.py once under development settings for in-process testing."""
    mod_name = "hf_space_export_regression_app"
    if mod_name in sys.modules:
        return sys.modules[mod_name]

    import os

    os.environ.setdefault("ENVIRONMENT", "development")
    os.environ.setdefault("ALLOW_SQLITE_IN_PROD", "true")
    app_path = _REPO_ROOT / "hf-space" / "app.py"
    spec = importlib.util.spec_from_file_location(mod_name, app_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _seed_hermetic_admin() -> None:
    """2026-12-24 hermeticity fix.

    The original test relied on the global conftest-seeded 'admin' user, which
    sibling tests in the full nightly suite can delete/deactivate/re-hash
    (shared per-worker SQLite), yielding flaky 'Invalid credentials'. The
    fixture now owns a dedicated admin account and re-asserts its credential
    state right before use.
    """
    import asyncio

    from sqlalchemy import select

    from api.auth import User, _hash_password
    from api.database import async_session, init_db

    async def _seed() -> None:
        await init_db()
        async with async_session() as session:
            res = await session.execute(select(User).where(User.username == _SEEDED_ADMIN_USER))
            user = res.scalar_one_or_none()
            if user is None:
                from api.auth import _DEFAULT_TENANT_ID

                session.add(
                    User(
                        id="export-reg-admin-id",
                        tenant_id=_DEFAULT_TENANT_ID,
                        username=_SEEDED_ADMIN_USER,
                        email="export-reg-admin@example.com",
                        password_hash=_hash_password(_SEEDED_TEST_PASSWORD),
                        role="admin",
                        is_active=True,
                    )
                )
                await session.commit()
            else:
                user.password_hash = _hash_password(_SEEDED_TEST_PASSWORD)
                user.is_active = True
                user.role = "admin"
                await session.commit()

    asyncio.run(_seed())


@pytest.fixture
def hf_export_client(monkeypatch: pytest.MonkeyPatch):
    """Build a TestClient backed by hf-space/app.py with auth, CSRF, and data_export enabled."""
    import api.auth as auth_mod
    import api.dependencies as deps
    import api.export as export_mod

    mod = _load_hf_space_module()
    hf_app = mod.app

    _seed_hermetic_admin()

    monkeypatch.setattr(deps, "JWT_SECRET_KEY", "test-jwt-secret-key-32-chars-long!")
    monkeypatch.setattr(auth_mod, "JWT_SECRET_KEY", "test-jwt-secret-key-32-chars-long!")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-jwt-secret-key-32-chars-long!")
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("ENGINEERING_SERVICE_RATE_LIMIT_DISABLED", "true")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-hf-regression-api-key")
    monkeypatch.setenv("FEATURE_FLAG_DATA_EXPORT", "true")
    monkeypatch.setattr(export_mod, "is_feature_enabled", lambda key, *args, **kwargs: key == "data_export")

    with TestClient(hf_app) as client:
        r_csrf = client.get("/api/v1/csrf/token")
        assert r_csrf.status_code == 200
        csrf_token = r_csrf.json().get("csrf_token", "")
        assert csrf_token
        client.headers.update(
            {
                "X-CSRF-Token": csrf_token,
                "Origin": "http://testserver",
            }
        )
        yield mod, client


def test_hf_space_uses_zero_basehttp_middleware():
    """All hf-space/app.py middlewares must be Pure ASGI (zero BaseHTTPMiddleware wrappers)."""
    mod = _load_hf_space_module()
    registered_classes = [m.cls for m in mod.app.user_middleware]
    registered_names = [cls.__name__ for cls in registered_classes]

    for cls in registered_classes:
        assert cls is not BaseHTTPMiddleware and not issubclass(cls, BaseHTTPMiddleware), (
            f"Found BaseHTTPMiddleware wrapper {cls!r} in hf-space/app.py: {registered_names}"
        )

    assert "TraceIDMiddleware" in registered_names
    assert "HFSecurityHeadersMiddleware" in registered_names
    assert "AuthAndRateLimitMiddleware" in registered_names
    assert "EdgeProtectionASGIMiddleware" in registered_names
    assert registered_names[0] == "CORSMiddleware"


def test_hf_space_pure_asgi_headers_and_edge_adapter(hf_export_client):
    """Pure ASGI middlewares must emit trace/security headers and preserve edge guard behavior."""
    mod, client = hf_export_client

    r_info = client.get("/api/v1/info", headers={"X-Trace-ID": "trace-regression-001"})
    assert r_info.status_code == 200
    assert r_info.headers.get("x-trace-id") == "trace-regression-001"
    assert r_info.headers.get("x-request-id") == "trace-regression-001"
    assert r_info.headers.get("x-content-type-options") == "nosniff"
    assert r_info.headers.get("x-frame-options") == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in (r_info.headers.get("content-security-policy") or "")

    unauth_client = TestClient(mod.app)
    r_unauth = unauth_client.get("/api/v1/studies/types")
    assert r_unauth.status_code == 401

    inner = FastAPI()

    @inner.get("/ping")
    async def ping():
        return {"ok": True}

    async def allow_edge(request, call_next):
        resp = await call_next(request)
        resp.headers["X-Akamai-Request-ID"] = "ak-pass-123"
        return resp

    async def block_edge(_request, _call_next):
        return JSONResponse(status_code=403, content={"detail": "Blocked by edge"})

    inner.add_middleware(mod.EdgeProtectionASGIMiddleware, middleware_fn=allow_edge)
    with TestClient(inner) as allow_client:
        r_ok = allow_client.get("/ping")
        assert r_ok.status_code == 200
        assert r_ok.headers.get("x-akamai-request-id") == "ak-pass-123"

    blocked = FastAPI()

    @blocked.get("/ping")
    async def blocked_ping():
        return {"ok": True}

    blocked.add_middleware(mod.EdgeProtectionASGIMiddleware, middleware_fn=block_edge)
    with TestClient(blocked) as block_client:
        r_blk = block_client.get("/ping")
        assert r_blk.status_code == 403
        assert r_blk.json()["detail"] == "Blocked by edge"


@pytest.mark.asyncio
async def test_export_commits_before_send_and_refresh_succeeds(hf_export_client):
    """Exporting files must commit ExportHistory cleanly and allow immediate /auth/refresh."""
    _mod, client = hf_export_client

    r_login = client.post(
        "/api/v1/auth/login",
        json={"username": _SEEDED_ADMIN_USER, "password": _SEEDED_TEST_PASSWORD},
    )
    assert r_login.status_code == 200, r_login.text
    tokens = r_login.json()
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    r_proj = client.post(
        "/api/v1/projects",
        json={"name": f"Export Regression {uuid.uuid4().hex[:6]}"},
        headers=auth_headers,
    )
    assert r_proj.status_code == 201, r_proj.text
    project_id = r_proj.json()["id"]

    # Fail-closed guard: empty project (no completed studies) must NOT export certified 200
    r_empty = client.post(f"/api/v1/export/{project_id}/pdf", headers=auth_headers)
    assert r_empty.status_code == 409, r_empty.text
    assert "NO_STUDY_RESULTS" in r_empty.text

    # Run a genuine study linked to this project via hf-space /api/v1/studies/run
    run_payload = {
        "study_type": "load_flow",
        "project_id": project_id,
        "system": {
            "base_mva": 100.0,
            "buses": [
                {
                    "bus_id": 1,
                    "voltage_magnitude": 1.04,
                    "voltage_angle": 0.0,
                    "base_kv": 13.8,
                    "bus_type": "slack",
                    "generation_power_real": 20.0,
                    "generation_power_imag": 10.0,
                },
                {
                    "bus_id": 2,
                    "voltage_magnitude": 1.0,
                    "voltage_angle": 0.0,
                    "base_kv": 13.8,
                    "bus_type": "pq",
                },
            ],
            "lines": [
                {
                    "line_id": 1,
                    "from_bus_id": 1,
                    "to_bus_id": 2,
                    "r1": 0.01,
                    "x1": 0.05,
                    "bshunt1": 0.0,
                }
            ],
            "transformers": [],
            "generators": [],
            "loads": [
                {
                    "load_id": 1,
                    "bus_id": 2,
                    "active_power": 15.0,
                    "reactive_power": 5.0,
                }
            ],
        },
        "parameters": {},
    }
    r_run = client.post("/api/v1/studies/run", json=run_payload, headers=auth_headers)
    assert r_run.status_code == 200, r_run.text
    run_body = r_run.json()
    assert run_body["success"] is True
    assert run_body["persisted"] is True
    assert not any("PERSISTENCE_WARNING" in str(w) for w in run_body.get("warnings", []))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)

        r_pdf = client.post(f"/api/v1/export/{project_id}/pdf", headers=auth_headers)
        assert r_pdf.status_code == 200, r_pdf.text
        assert r_pdf.content.startswith(b"%PDF")

        import io

        from pypdf import PdfReader

        pdf_text = "\n".join(
            page.extract_text() or "" for page in PdfReader(io.BytesIO(r_pdf.content)).pages
        )
        assert "Bus Voltage Profile" in pdf_text

        r_refresh = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
        assert r_refresh.status_code == 200, r_refresh.text
        refreshed = r_refresh.json()
        assert refreshed["access_token"]
        assert refreshed["refresh_token"] != refresh_token

        r_me = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {refreshed['access_token']}"},
        )
        assert r_me.status_code == 200, r_me.text

        r_csv = client.post(
            f"/api/v1/export/{project_id}/csv",
            headers={"Authorization": f"Bearer {refreshed['access_token']}"},
        )
        assert r_csv.status_code == 200, r_csv.text

        r_json = client.post(
            f"/api/v1/export/{project_id}/json",
            headers={"Authorization": f"Bearer {refreshed['access_token']}"},
        )
        assert r_json.status_code == 200, r_json.text

        r_xlsx = client.post(
            f"/api/v1/export/{project_id}/excel",
            headers={"Authorization": f"Bearer {refreshed['access_token']}"},
        )
        assert r_xlsx.status_code == 200, r_xlsx.text
        assert r_xlsx.content.startswith(b"PK")

        r_refresh2 = client.post(
            "/api/v1/auth/refresh", json={"refresh_token": refreshed["refresh_token"]}
        )
        assert r_refresh2.status_code == 200, r_refresh2.text

    unawaited = [w for w in caught if "_cancel" in str(w.message) or "never awaited" in str(w.message)]
    assert not unawaited, f"Unexpected unawaited coroutine warnings: {[str(w.message) for w in unawaited]}"

    async with async_session() as verify_db:
        count = await verify_db.scalar(
            select(func.count()).select_from(ExportHistory).where(ExportHistory.project_id == project_id)
        )
        assert count == 4


def test_refresh_passes_caller_db_session_to_blacklist_helpers(hf_export_client):
    """refresh() must pass session=db to both _is_token_blacklisted and _blacklist_token."""
    import api.auth as auth_mod

    _mod, client = hf_export_client
    r_login = client.post(
        "/api/v1/auth/login",
        json={"username": _SEEDED_ADMIN_USER, "password": _SEEDED_TEST_PASSWORD},
    )
    assert r_login.status_code == 200, r_login.text
    refresh_token = r_login.json()["refresh_token"]

    orig_is_blacklisted = auth_mod._is_token_blacklisted
    orig_blacklist = auth_mod._blacklist_token
    seen_is_sessions: list[object] = []
    seen_bl_sessions: list[object] = []

    async def spy_is_blacklisted(jti, session=None):
        seen_is_sessions.append(session)
        return await orig_is_blacklisted(jti, session=session)

    async def spy_blacklist(jti, ttl_seconds=None, session=None):
        seen_bl_sessions.append(session)
        return await orig_blacklist(jti, ttl_seconds=ttl_seconds, session=session)

    with (
        patch.object(auth_mod, "_is_token_blacklisted", side_effect=spy_is_blacklisted),
        patch.object(auth_mod, "_blacklist_token", side_effect=spy_blacklist),
    ):
        r_ref = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
        assert r_ref.status_code == 200, r_ref.text

    assert len(seen_is_sessions) == 1 and seen_is_sessions[0] is not None
    assert len(seen_bl_sessions) == 1 and seen_bl_sessions[0] is not None
    assert seen_is_sessions[0] is seen_bl_sessions[0]


def test_alembic_env_preserves_existing_loggers():
    """migrations/env.py must call fileConfig with disable_existing_loggers=False."""
    env_source = (_REPO_ROOT / "migrations" / "env.py").read_text(encoding="utf-8")
    tree = ast.parse(env_source)
    file_config_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "fileConfig"
    ]
    assert file_config_calls, "Expected fileConfig call in migrations/env.py"
    for call in file_config_calls:
        kw = {k.arg: k.value for k in call.keywords}
        assert "disable_existing_loggers" in kw
        assert isinstance(kw["disable_existing_loggers"], ast.Constant)
        assert kw["disable_existing_loggers"].value is False

    etap_auth_logger = logging.getLogger("etap.auth")
    etap_auth_logger.disabled = False
    logging.config.fileConfig(_REPO_ROOT / "alembic.ini", disable_existing_loggers=False)
    assert etap_auth_logger.disabled is False
