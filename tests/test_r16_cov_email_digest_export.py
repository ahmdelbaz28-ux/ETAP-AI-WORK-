"""Launch-audit R16 sonar-coverage tests — email dashboard / cron digest / export.

Deterministic tests for the newly-added fail-closed authorization paths:
- email dashboard JWT admin re-verification against the DB (F-e78e982a69)
- Vercel cron digest handler bearer-secret verification (F-1c472ebc30)
- export finalize response persistence + NO_STUDY_RESULTS guard
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

# ---------------------------------------------------------------------------
# api/email_dashboard.py — _require_admin DB re-verification
# ---------------------------------------------------------------------------


def _fake_request(authorization: str | None) -> SimpleNamespace:
    headers = {}
    if authorization:
        headers["authorization"] = authorization
    return SimpleNamespace(headers=headers)


def _admin_token(role: str = "admin") -> str:
    """Build a structurally-valid unsigned JWT-ish token the helper decodes."""
    import base64
    import time

    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode()).rstrip(b"=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"sub": "user-1", "role": role, "exp": int(time.time()) + 600}).encode()
    ).rstrip(b"=")
    return f"{header.decode()}.{payload.decode()}.sig"


@pytest.mark.asyncio
async def test_require_admin_rejects_non_admin_role(monkeypatch):
    import api.dependencies as deps
    from api import email_dashboard as ed

    async def _ok_token(_t):
        return {"sub": "user-1", "role": "engineer"}

    monkeypatch.setattr(deps, "_validate_jwt_access_token", _ok_token)
    with pytest.raises(HTTPException) as exc:
        await ed._require_admin(_fake_request(f"Bearer {_admin_token('engineer')}"))
    assert exc.value.status_code == 403
    assert "Admin role required" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_require_admin_rejects_deactivated_db_account(monkeypatch):
    import api.dependencies as deps
    from api import email_dashboard as ed

    async def _ok_token(_t):
        return {"sub": "user-1", "role": "admin"}

    monkeypatch.setattr(deps, "_validate_jwt_access_token", _ok_token)

    class _FakeResult:
        def scalar_one_or_none(self):
            return None  # account missing in DB

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, *_a, **_k):
            return _FakeResult()

    class _FakeSessionFactory:
        def __call__(self):
            return _FakeSession()

    import api.database as db_mod

    monkeypatch.setattr(db_mod, "async_session", _FakeSessionFactory())
    with pytest.raises(HTTPException) as exc:
        await ed._require_admin(_fake_request(f"Bearer {_admin_token('admin')}"))
    assert exc.value.status_code == 403
    assert "deactivated" in str(exc.value.detail) or "not found" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_require_admin_accepts_verified_active_admin(monkeypatch):
    import api.dependencies as deps
    from api import email_dashboard as ed

    async def _ok_token(_t):
        return {"sub": "user-1", "role": "admin"}

    monkeypatch.setattr(deps, "_validate_jwt_access_token", _ok_token)
    db_user = SimpleNamespace(id="user-1", is_active=True, account_status="active", role="admin")

    class _FakeResult:
        def scalar_one_or_none(self):
            return db_user

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, *_a, **_k):
            return _FakeResult()

    class _FakeSessionFactory:
        def __call__(self):
            return _FakeSession()

    import api.database as db_mod

    monkeypatch.setattr(db_mod, "async_session", _FakeSessionFactory())
    identity = await ed._require_admin(_fake_request(f"Bearer {_admin_token('admin')}"))
    assert identity["user_id"] == "user-1" and identity["role"] == "admin"


@pytest.mark.asyncio
async def test_require_admin_rejects_pending_account_status(monkeypatch):
    import api.dependencies as deps
    from api import email_dashboard as ed

    async def _ok_token(_t):
        return {"sub": "user-1", "role": "admin"}

    monkeypatch.setattr(deps, "_validate_jwt_access_token", _ok_token)
    db_user = SimpleNamespace(id="user-1", is_active=True, account_status="pending", role="admin")

    class _FakeResult:
        def scalar_one_or_none(self):
            return db_user

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, *_a, **_k):
            return _FakeResult()

    class _FakeSessionFactory:
        def __call__(self):
            return _FakeSession()

    import api.database as db_mod

    monkeypatch.setattr(db_mod, "async_session", _FakeSessionFactory())
    with pytest.raises(HTTPException) as exc:
        await ed._require_admin(_fake_request(f"Bearer {_admin_token('admin')}"))
    assert exc.value.status_code == 403
    assert "pending or rejected" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_require_admin_rejects_downgraded_db_role(monkeypatch):
    import api.dependencies as deps
    from api import email_dashboard as ed

    async def _ok_token(_t):
        return {"sub": "user-1", "role": "admin"}

    monkeypatch.setattr(deps, "_validate_jwt_access_token", _ok_token)
    db_user = SimpleNamespace(id="user-1", is_active=True, account_status="active", role="viewer")

    class _FakeResult:
        def scalar_one_or_none(self):
            return db_user

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, *_a, **_k):
            return _FakeResult()

    class _FakeSessionFactory:
        def __call__(self):
            return _FakeSession()

    import api.database as db_mod

    monkeypatch.setattr(db_mod, "async_session", _FakeSessionFactory())
    with pytest.raises(HTTPException) as exc:
        await ed._require_admin(_fake_request(f"Bearer {_admin_token('admin')}"))
    assert exc.value.status_code == 403
    assert "your role: viewer" in str(exc.value.detail)


# ---------------------------------------------------------------------------
# api/cron/digest.py — Vercel cron bearer-secret verification (fail-closed)
# ---------------------------------------------------------------------------


def _digest_handler(auth_header: str | None):
    from api.cron.digest import handler

    h = object.__new__(handler)  # bypass BaseHTTPRequestHandler.__init__
    h.headers = {"Authorization": auth_header} if auth_header else {}
    return h


def test_cron_digest_fails_closed_without_secret(monkeypatch):
    monkeypatch.delenv("CRON_SECRET", raising=False)
    h = _digest_handler("Bearer whatever")
    assert h._verify_auth() is False


def test_cron_digest_rejects_wrong_bearer(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "s3cret-cron")
    h = _digest_handler("Bearer wrong-token")
    assert h._verify_auth() is False
    h2 = _digest_handler(None)
    assert h2._verify_auth() is False


def test_cron_digest_accepts_matching_bearer(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "s3cret-cron")
    h = _digest_handler("Bearer s3cret-cron")
    assert h._verify_auth() is True


def test_cron_digest_process_targets_space_endpoint(monkeypatch):
    """The handler posts to the HF Space digest endpoint with the configured headers."""
    import api.cron.digest as dg

    captured: dict = {}

    def _fake_send_json(self, status, body):
        captured["status"] = status
        captured["body"] = body

    monkeypatch.setattr(dg.handler, "_send_json", _fake_send_json)
    monkeypatch.setattr(dg.urllib.request, "urlopen", _fake_urlopen_factory(captured))
    monkeypatch.setenv("CRON_SECRET", "s3cret-cron")
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "svc-key")
    monkeypatch.setenv("CLOUDFLARE_ORIGIN_SECRET", "origin-secret")
    h = _digest_handler("Bearer s3cret-cron")
    h._process()
    assert captured["url"].endswith("/api/v1/email-digest/schedule/run")
    flat = {k.lower(): v for k, v in captured["headers"].items()}
    assert flat.get("x-api-key") == "svc-key"
    assert flat.get("x-origin-verify") == "origin-secret"


def _fake_urlopen_factory(captured: dict):
    import api.cron.digest as dg

    class _FakeResp:
        status = 200

        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_urlopen(req, timeout=0):
        captured["url"] = req.get_full_url()
        captured["headers"] = dict(req.header_items())
        return _FakeResp()

    return _fake_urlopen


# ---------------------------------------------------------------------------
# api/export.py — finalize response + NO_STUDY_RESULTS guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_finalize_export_response_persists_history(monkeypatch):
    from api.export import _finalize_export_response

    db = MagicMock()
    db.add = MagicMock()
    db.commit = AsyncMock()
    events: list[tuple] = []

    import api.export as ex

    monkeypatch.setattr(ex, "record_approval_event", lambda *a, **k: events.append((a, k)))
    resp = await _finalize_export_response(
        db=db,
        project_id="proj-1",
        export_type="load_flow",
        file_name="report.pdf",
        user_id="user-9",
        content=b"%PDF-fake",
        media_type="application/pdf",
        event_extra={"format": "pdf"},
        result_id="res-42",
    )
    assert db.add.called and db.commit.awaited
    assert resp.headers["X-Result-ID"] == "res-42"
    assert resp.headers["Content-Disposition"].startswith('attachment; filename="report.pdf"')
    assert resp.body == b"%PDF-fake"
    assert events and events[0][0][0] == "EXPORT_REQUESTED"


def test_export_no_study_results_message_constant():
    from api.export import ERR_NO_STUDY_RESULTS

    assert "NO_STUDY_RESULTS" in ERR_NO_STUDY_RESULTS
    assert "completed engineering studies" in ERR_NO_STUDY_RESULTS


def test_export_sanitize_filename_traverses_clean():
    from api.export import _sanitize_filename

    assert _sanitize_filename("../../etc/passwd") == ".._.._etc_passwd" or "/" not in _sanitize_filename("../../etc/passwd")
    assert _sanitize_filename("a" * 300) == "a" * 64
