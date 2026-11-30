"""
Regression tests verifying HF Space (hf-space/app.py) endpoint parity for Stage 5:
- VG-03: /api/v1/audio/sanitize, /api/v1/audio/transcribe/status, /api/v1/audio/transcribe (503 fail-closed)
- U-02: /api/v1/diagnostics/ui-build
- A-02: /api/v1/agents/health (canonical 27 keys, not shadowed by /{agent_id})
- V-02/V-03/V-04: /api/v1/admin/cua/kill-switch/* session-scoped lifecycle
- V-01: Permissions-Policy microphone=(self) header
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def hf_app():
    """Load hf-space/app.py in-process under isolated development env."""
    os.environ.setdefault("ENVIRONMENT", "development")
    os.environ.setdefault("ALLOW_SQLITE_IN_PROD", "true")
    app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
    spec = importlib.util.spec_from_file_location("hf_space_stage5_parity_app", app_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hf_space_stage5_parity_app"] = mod
    spec.loader.exec_module(mod)
    return mod.app


@pytest.fixture
def hf_client(hf_app, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Yield TestClient(hf_app) with JWT & API key auth active and isolated kill-switch path."""
    import agents.life_safety as life_safety
    import api.dependencies as deps

    monkeypatch.setattr(deps, "JWT_SECRET_KEY", "test-jwt-secret-key-minimum-32-characters-long")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-jwt-secret-key-minimum-32-characters-long")
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "false")
    monkeypatch.setenv("AUTH_DISABLED", "false")
    monkeypatch.setenv("ENGINEERING_SERVICE_RATE_LIMIT_DISABLED", "true")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-hf-stage5-api-key")
    monkeypatch.setattr(life_safety, "KILL_SWITCH_PATH", tmp_path / "cua_kill_switch")

    with TestClient(hf_app) as client:
        yield client


def _bearer_headers(role: str, sub: str) -> dict[str, str]:
    from datetime import datetime, timedelta, timezone

    import jwt as _jwt

    token = _jwt.encode(
        {
            "sub": sub,
            "role": role,
            "tenant_id": "tenant-stage5-hf",
            "type": "access",
            "iat": datetime.now(timezone.utc),
            "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
        },
        "test-jwt-secret-key-minimum-32-characters-long",
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}", "Origin": "http://testserver"}


def _csrf_headers(client: TestClient, base_headers: dict[str, str]) -> dict[str, str]:
    r_csrf = client.get("/api/v1/csrf/token")
    if r_csrf.status_code == 200:
        tok = r_csrf.json().get("csrf_token", "")
        if tok:
            return {**base_headers, "x-csrf-token": tok}
    return dict(base_headers)


def test_hf_space_permissions_policy_and_agent_health_not_shadowed(hf_app, hf_client: TestClient):
    from api.dependencies import CurrentUser, get_current_user_from_header

    try:
        r_root = hf_client.get("/")
        assert r_root.status_code == 200
        assert "microphone=(self)" in (r_root.headers.get("permissions-policy") or "")

        # Unauthenticated /api/v1/agents/health must fail closed (not resolve as catalog agent_id='health')
        assert hf_client.get("/api/v1/agents/health").status_code == 401

        hf_app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
            user_id="u-v", username="viewer", email="v@test.local", role="viewer", tenant_id="tenant-stage5-hf"
        )
        assert hf_client.get("/api/v1/agents/health", headers=_bearer_headers("viewer", "u-v")).status_code == 403

        hf_app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
            user_id="u-a", username="admin", email="a@test.local", role="admin", tenant_id="tenant-stage5-hf"
        )
        r_ok = hf_client.get("/api/v1/agents/health", headers=_bearer_headers("admin", "u-a"))
        assert r_ok.status_code == 200
        assert r_ok.json()["canonical_count"] == 27

        # Existing public catalog agent detail still works
        r_cat = hf_client.get("/api/v1/agents/etap-engineer-agent")
        assert r_cat.status_code == 200
        assert r_cat.json().get("agent", {}).get("id") == "etap-engineer-agent"
    finally:
        hf_app.dependency_overrides.pop(get_current_user_from_header, None)


def test_hf_space_audio_and_ui_diagnostics_parity(hf_app, hf_client: TestClient):
    from api.dependencies import CurrentUser, get_current_user_from_header

    assert hf_client.get("/api/v1/audio/transcribe/status").status_code == 401
    assert hf_client.get("/api/v1/diagnostics/ui-build").status_code == 401

    try:
        hf_app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
            user_id="u-eng", username="eng", email="e@test.local", role="engineer", tenant_id="tenant-stage5-hf"
        )
        hdrs = _csrf_headers(hf_client, _bearer_headers("engineer", "u-eng"))

        r_status = hf_client.get("/api/v1/audio/transcribe/status", headers=hdrs)
        assert r_status.status_code == 200
        assert r_status.json()["enabled"] is False

        r_tr = hf_client.post(
            "/api/v1/audio/transcribe",
            headers=hdrs,
            files={"file": ("clip.webm", b"RIFF....WAVE", "audio/webm")},
        )
        assert r_tr.status_code == 503
        assert "AUDIO_TRANSCRIBE_DISABLED" in r_tr.text

        r_san = hf_client.post(
            "/api/v1/audio/sanitize",
            headers=hdrs,
            json={"text": "شغل سريان الأحمال", "language": "ar-SA"},
        )
        assert r_san.status_code == 200

        r_diag = hf_client.get("/api/v1/diagnostics/ui-build", headers=hdrs)
        assert r_diag.status_code == 200
        diag_json = r_diag.json()
        assert len(diag_json.get("ui_dist_fingerprint") or "") == 64
        assert diag_json.get("in_sync") is True
    finally:
        hf_app.dependency_overrides.pop(get_current_user_from_header, None)


def test_hf_space_cua_session_kill_switch_parity(hf_app, hf_client: TestClient):
    from api.dependencies import CurrentUser, get_current_user_from_header
    from api.session_ownership import verify_ownership

    verify_ownership("hf-sess-A", user_id="u-op-ks", tenant_id="tenant-stage5-hf")
    op_hdrs = _csrf_headers(hf_client, _bearer_headers("operator", "u-op-ks"))
    eng_hdrs = _csrf_headers(hf_client, _bearer_headers("engineer", "u-eng-ks"))
    admin_hdrs = _csrf_headers(hf_client, _bearer_headers("admin", "u-admin-ks"))

    try:
        # ABAC keeps engineer denied on kill-switch action per test_abac policy
        r_eng_denied = hf_client.post(
            "/api/v1/admin/cua/kill-switch/activate",
            headers=eng_hdrs,
            json={"scope": "session", "session_id": "hf-sess-A", "reason": "parity_test"},
        )
        assert r_eng_denied.status_code == 403

        # Operator owning session-A can activate/deactivate session scope, but cannot escalate to global
        r_act = hf_client.post(
            "/api/v1/admin/cua/kill-switch/activate",
            headers=op_hdrs,
            json={"scope": "session", "session_id": "hf-sess-A", "reason": "parity_test"},
        )
        assert r_act.status_code == 200
        assert r_act.json()["active"] is True
        assert r_act.json()["scope"] == "session"

        r_global_denied = hf_client.post(
            "/api/v1/admin/cua/kill-switch/activate",
            headers=op_hdrs,
            json={"scope": "global", "reason": "escalation_attempt"},
        )
        assert r_global_denied.status_code == 403

        hf_app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
            user_id="u-admin-ks", username="admin", email="a@test.local", role="admin", tenant_id="tenant-stage5-hf"
        )
        r_stat_a = hf_client.get("/api/v1/admin/cua/kill-switch/status?session_id=hf-sess-A", headers=admin_hdrs)
        assert r_stat_a.status_code == 200
        assert r_stat_a.json()["active"] is True

        r_stat_b = hf_client.get("/api/v1/admin/cua/kill-switch/status?session_id=hf-sess-B", headers=admin_hdrs)
        assert r_stat_b.status_code == 200
        assert r_stat_b.json()["active"] is False

        r_deact = hf_client.post(
            "/api/v1/admin/cua/kill-switch/deactivate",
            headers=op_hdrs,
            json={"scope": "session", "session_id": "hf-sess-A"},
        )
        assert r_deact.status_code == 200
        assert r_deact.json()["active"] is False
    finally:
        hf_app.dependency_overrides.pop(get_current_user_from_header, None)
