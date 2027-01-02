"""tests/test_post_deploy_smoke_modes.py — the post-deploy smoke gate in both registration modes.

PUBLIC: the fresh public signup is the smoke account and its role is asserted as before.
INVITE_ONLY: the public signup is refused (403) — the closed-beta proof — and the permanent
smoke account signs in; without the account's credentials the gate fails closed.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "post_deploy_smoke", Path(__file__).resolve().parents[1] / "scripts" / "post_deploy_smoke.py"
)
smoke = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(smoke)


def _routes(mode: str, smoke_role: str = "viewer"):
    """Answer the requests of the pipeline: ``calls`` records what was sent."""
    calls: list[tuple[str, str, dict]] = []
    viewer_user = {"id": "u-smoke", "username": "smoke_user_1", "role": "viewer", "tenant_id": "t1"}
    projects = {"projects": [], "total": 0, "page": 1, "page_size": 50}

    def fake_request(url, method="GET", headers=None, data=None, timeout=20):
        calls.append((method, url, dict(data or {})))
        path = url.split("/api/v1/", 1)[-1] if "/api/v1/" in url else url.rsplit("/", 1)[-1]
        if url.endswith("/healthz"):
            return 200, {"status": "ok"}, {}
        if url.endswith("/version"):
            return 200, {"version": "1", "commit_sha": "abc"}, {}
        if path == "csrf/token":
            return 200, {"csrf_token": "csrf"}, {}
        if path == "auth/register":
            if mode == "PUBLIC":
                return 201, viewer_user, {}
            return (
                403,
                {
                    "detail": "Registration is restricted to invited beta customers. Please provide a valid invitation token."
                },
                {},
            )
        if path == "auth/login":
            # PUBLIC: the fresh signup of this run; INVITE_ONLY: the permanent account only
            expected = data.get("username") if mode == "PUBLIC" else "smoke_user_1"
            if data.get("username") == expected and str(expected).startswith("smoke_user_"):
                return 200, {"access_token": "jwt-viewer"}, {}
            return 401, {"detail": "Invalid credentials"}, {}
        if path == "auth/me":
            return 200, {"id": "u-smoke", "role": smoke_role}, {}
        if path == "projects" and method == "POST":
            return 403, {"detail": "Forbidden"}, {}
        if path == "projects":
            return 200, projects, {}
        if path == "studies/run":
            return 200, {"status": "completed"}, {}
        return 200, {"status": "ok"}, {}

    return fake_request, calls


def _pipeline(monkeypatch, mode, **env):
    fake_request, calls = _routes(mode)
    monkeypatch.setattr(smoke, "_request", fake_request)
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    ok = smoke.run_smoke_pipeline("https://example.test", ui_url=None, api_key="service-key")
    return ok, calls


def test_public_mode_registers_a_fresh_viewer(monkeypatch):
    ok, calls = _pipeline(
        monkeypatch,
        "PUBLIC",
        SMOKE_EXPECTED_SIGNUP_ROLE="viewer",
        SMOKE_USERNAME=None,
        SMOKE_PASSWORD=None,
    )
    assert ok is True
    logins = [c for c in calls if c[1].endswith("/auth/login")]
    assert logins and logins[0][2]["username"].startswith("smoke_user_")


def test_invite_only_mode_is_proven_and_uses_the_permanent_account(monkeypatch):
    ok, calls = _pipeline(
        monkeypatch,
        "INVITE_ONLY",
        SMOKE_EXPECTED_SIGNUP_ROLE="viewer",
        SMOKE_USERNAME="smoke_user_1",
        SMOKE_PASSWORD="pw",
    )
    assert ok is True
    registers = [c for c in calls if c[1].endswith("/auth/register")]
    assert len(registers) == 1, "the public signup is attempted once, as the proof"
    logins = [c for c in calls if c[1].endswith("/auth/login")]
    assert logins[0][2] == {"username": "smoke_user_1", "password": "pw"}


def test_invite_only_mode_fails_closed_without_the_permanent_account(monkeypatch):
    ok, _calls = _pipeline(monkeypatch, "INVITE_ONLY", SMOKE_USERNAME=None, SMOKE_PASSWORD=None)
    assert ok is False


def test_the_signup_role_is_still_asserted_in_invite_only_mode(monkeypatch):
    ok, _calls = _pipeline(
        monkeypatch,
        "INVITE_ONLY",
        SMOKE_EXPECTED_SIGNUP_ROLE="viewer",
        SMOKE_USERNAME="smoke_user_1",
        SMOKE_PASSWORD="pw",
    )
    assert ok is True
    fake_request, _ = _routes("INVITE_ONLY", smoke_role="engineer")
    monkeypatch.setattr(smoke, "_request", fake_request)
    assert (
        smoke.run_smoke_pipeline("https://example.test", ui_url=None, api_key="service-key")
        is False
    )
