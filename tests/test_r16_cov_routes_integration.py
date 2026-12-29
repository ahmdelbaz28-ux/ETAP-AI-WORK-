"""R16 coverage tests — routes & SCADA integration surfaces (offline, deterministic).

Targets the recently-added lines (git diff cc7f1a9d5^..HEAD) in:

* api/cad_bim_routes.py        — SLD export 422 guard, artifact tenant/namespace
                                 checks, Redis-backed async desktop approvals,
                                 dispatch-command release paths, agent websocket.
* api/audio_routes.py          — ASR provider resolution, upload validation,
                                 in-memory transcription via fake httpx client.
* api/agents.py                — CUA audit_dir allowlist, model/provider gate,
                                 agents health failure path, etap-gui execute
                                 (approval consume / replay block / confirmation
                                 callback) against a fake DB session.
* integrations/zenon_network_export/live_values.py — live-values flag, TCP
                                 blocked path, OPC UA reader against a fake
                                 in-process asyncua module.
* scada_protocols/opcua/client.py — poll loop internals with fake clients.
* scada_protocols/opcua/server.py — address space build, snapshot publish,
                                 refresh loop, serve lifecycle with fake Server.
* api/etap_draw.py             — resolve/reject/approve lifecycle on a real
                                 in-memory SQLite session (mirrors the
                                 test_etap_full_network_draw.py fixtures).
* api/ai_ml.py                 — array caps, request validation, offloaded
                                 GNN/RAG calls with faked heavy backends.

No network access is performed: every socket/HTTP/OPC-UA touchpoint is faked
in-process.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import types
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import starlette.websockets
from fastapi import FastAPI
from fastapi.testclient import TestClient

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

UTC = timezone.utc


def _make_user(role: str = "engineer", tenant_id: str = "tenant-r16-a") -> Any:
    from api.dependencies import CurrentUser

    return CurrentUser(
        user_id=f"user-r16-{role}",
        username=f"r16_{role}",
        email=f"r16-{role}@ahmedetap.test",
        role=role,
        tenant_id=tenant_id,
        is_active=True,
    )


def _build_app(router: Any) -> FastAPI:
    """Minimal FastAPI app with the platform limiter wired for the router."""
    from api.rate_limit import RateLimitExceeded, limiter, rate_limit_exceeded_handler

    app = FastAPI()
    app.include_router(router)
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
    return app


def _wire_auth(app: FastAPI, user: Any) -> None:
    from api.database import get_db
    from api.dependencies import get_api_key, get_current_user_from_header

    app.dependency_overrides[get_current_user_from_header] = lambda: user
    app.dependency_overrides[get_api_key] = lambda: "test-api-key"

    async def _fake_db():
        yield None

    app.dependency_overrides[get_db] = _fake_db


import importlib


def _patch_approval_store(monkeypatch: pytest.MonkeyPatch, store: Any) -> None:
    """Patch get_approval_store on the real pairing_manager MODULE.

    NOTE: the ``cad_bim.transport`` package re-exports a ``pairing_manager``
    *instance* which shadows the submodule for attribute traversal, so the
    monkeypatch string form would hit the wrong object. We resolve the module
    explicitly via importlib and patch there — exactly the object that
    ``from cad_bim.transport.pairing_manager import get_approval_store`` uses.
    """
    module = importlib.import_module("cad_bim.transport.pairing_manager")
    monkeypatch.setattr(module, "get_approval_store", lambda *a, **k: store)


class _FakeApprovalStore:
    """In-process ApprovalStore double (no Redis)."""

    def __init__(self, table: dict[str, dict[str, Any]] | None = None) -> None:
        self.table = table if table is not None else {}
        self.created: list[tuple[str, dict[str, Any], int]] = []
        self.consumed: list[str] = []

    async def atomic_create(self, action_id: str, payload: dict[str, Any], ttl_sec: int) -> bool:
        if action_id in self.table:
            return False
        self.table[action_id] = dict(payload)
        self.created.append((action_id, dict(payload), ttl_sec))
        return True

    async def atomic_consume(self, action_id: str, consumer_id: str) -> dict[str, Any] | None:
        self.consumed.append(action_id)
        if action_id not in self.table:
            return None
        entry = self.table.pop(action_id)
        return {"consumed_at": datetime.now(UTC).isoformat(), "consumer": consumer_id}

    async def get(self, action_id: str) -> dict[str, Any] | None:
        entry = self.table.get(action_id)
        return dict(entry) if entry is not None else None

    async def close(self) -> None:
        pass


# ===========================================================================
# 1. api/cad_bim_routes.py
# ===========================================================================


@pytest.fixture
def cad_app() -> FastAPI:
    from api.cad_bim_routes import router

    app = _build_app(router)
    _wire_auth(app, _make_user("engineer"))
    return app


class TestCadBimRoutes:
    def test_export_sld_dxf_rejects_traversal_study_run_id(self, cad_app: FastAPI):
        """New lines 110-113: traversal study_run_id is rejected with 422."""
        with TestClient(cad_app) as client:
            resp = client.post(
                "/api/v1/cad-bim/export/sld-dxf",
                json={"study_run_id": "../../tenant-evil/escape", "buses": []},
            )
        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "INVALID_STUDY_RUN_ID"

    def test_artifact_file_unknown_namespace_returns_404(self, cad_app: FastAPI):
        """New lines 275-284: non-artifacts namespace -> 404; foreign tenant -> 403."""
        with TestClient(cad_app) as client:
            r404 = client.get("/api/v1/cad-bim/artifacts/file/not-artifacts/secret.dxf")
            assert r404.status_code == 404
            assert r404.json()["detail"] == "Artifact file not found."

            r403 = client.get("/api/v1/cad-bim/artifacts/file/artifacts/other-tenant/x.dxf")
            assert r403.status_code == 403
            body = r403.json()["detail"]
            assert body["code"] == "CROSS_TENANT_FORBIDDEN"

    # -- async desktop approvals (Redis path) -------------------------------

    def test_async_approval_fallback_without_redis(self, monkeypatch: pytest.MonkeyPatch):
        """Line 508-509: REDIS_URL unset -> synchronous fallback path."""
        import api.cad_bim_routes as cbr

        monkeypatch.delenv("REDIS_URL", raising=False)
        rec = cbr.register_desktop_approval(
            issued_by="approver-1",
            issued_by_role="admin",
            approved_for_tenant="tenant-r16-a",
            action="save",
            payload={"k": 1},
            ttl_minutes=5,
        )
        out = asyncio.run(
            cbr._validate_and_consume_desktop_approval_async(
                rec.id,
                tenant_id="tenant-r16-a",
                action="save",
                payload={"k": 1},
                executor_user_id="executor-1",
            )
        )
        assert out.consumed_at is not None

    def test_async_approval_missing_id_rejected(self, monkeypatch: pytest.MonkeyPatch):
        """Lines 517/519-520/522-523: redis configured but approval_id empty."""
        import api.cad_bim_routes as cbr

        monkeypatch.setenv("REDIS_URL", "redis://fake.invalid:6399/0")
        store = _FakeApprovalStore()
        _patch_approval_store(monkeypatch, store)
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                cbr._validate_and_consume_desktop_approval_async(
                    None,
                    tenant_id="tenant-r16-a",
                    action="save",
                    payload={},
                )
            )
        assert exc.value.status_code == 403

    def test_async_approval_missing_record_and_sync_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines 525-531/538-539: unknown id in redis; fallback to sync registry."""
        import api.cad_bim_routes as cbr

        monkeypatch.setenv("REDIS_URL", "redis://fake.invalid:6399/0")
        store = _FakeApprovalStore()
        _patch_approval_store(monkeypatch, store)
        from fastapi import HTTPException

        # Not in redis, not in _DESKTOP_APPROVALS -> 403 (lines 538-539)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                cbr._validate_and_consume_desktop_approval_async(
                    "apr_unknown",
                    tenant_id="tenant-r16-a",
                    action="save",
                    payload={},
                )
            )
        assert exc.value.status_code == 403

        # In _DESKTOP_APPROVALS synchronously -> fallback consume (530-531)
        rec = cbr.register_desktop_approval(
            issued_by="approver-1",
            issued_by_role="admin",
            approved_for_tenant="tenant-r16-a",
            action="save",
            payload={"k": 2},
            ttl_minutes=5,
        )
        out = asyncio.run(
            cbr._validate_and_consume_desktop_approval_async(
                rec.id,
                tenant_id="tenant-r16-a",
                action="save",
                payload={"k": 2},
                executor_user_id="executor-1",
            )
        )
        assert out.consumed_at is not None

    def test_async_approval_validation_failure_matrix(self, monkeypatch: pytest.MonkeyPatch):
        """Lines 541-556: consumed/scope/expiry/payload/maker-checker rejections."""
        from fastapi import HTTPException

        import api.cad_bim_routes as cbr
        from cad_bim.truth.integrity_gate import compute_sha256

        monkeypatch.setenv("REDIS_URL", "redis://fake.invalid:6399/0")
        store = _FakeApprovalStore()
        _patch_approval_store(monkeypatch, store)

        def _put(rec: Any) -> None:
            store.table[rec.id] = rec.model_dump()

        base = {
            "id": "apr_x",
            "issued_by": "approver-1",
            "issued_by_role": "admin",
            "approved_for_tenant": "tenant-r16-a",
            "action": "save",
            "created_at": datetime.now(UTC).isoformat(),
            "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            "payload_sha256": compute_sha256({"k": 1}),
        }
        from cad_bim.cad_models import ApprovalRecord

        # already consumed
        rec_consumed = ApprovalRecord(**base, consumed_at=datetime.now(UTC).isoformat())
        _put(rec_consumed)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                cbr._validate_and_consume_desktop_approval_async(
                    "apr_x", tenant_id="tenant-r16-a", action="save", payload={"k": 1}
                )
            )
        assert "APPROVAL_ALREADY_USED" in str(exc.value.detail)

        # scope mismatch
        rec_scope = ApprovalRecord(**{**base, "id": "apr_s", "action": "other"})
        _put(rec_scope)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                cbr._validate_and_consume_desktop_approval_async(
                    "apr_s", tenant_id="tenant-r16-a", action="save", payload={"k": 1}
                )
            )
        assert "APPROVAL_SCOPE_MISMATCH" in str(exc.value.detail)

        # expired
        rec_expired = ApprovalRecord(
            **{
                **base,
                "id": "apr_e",
                "expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
            }
        )
        _put(rec_expired)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                cbr._validate_and_consume_desktop_approval_async(
                    "apr_e", tenant_id="tenant-r16-a", action="save", payload={"k": 1}
                )
            )
        assert "APPROVAL_EXPIRED" in str(exc.value.detail)

        # payload mismatch
        rec_payload = ApprovalRecord(**{**base, "id": "apr_p"})
        _put(rec_payload)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                cbr._validate_and_consume_desktop_approval_async(
                    "apr_p", tenant_id="tenant-r16-a", action="save", payload={"k": 999}
                )
            )
        assert "APPROVAL_PAYLOAD_MISMATCH" in str(exc.value.detail)

        # maker-checker violation
        rec_self = ApprovalRecord(**{**base, "id": "apr_m"})
        _put(rec_self)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                cbr._validate_and_consume_desktop_approval_async(
                    "apr_m",
                    tenant_id="tenant-r16-a",
                    action="save",
                    payload={"k": 1},
                    executor_user_id="approver-1",
                )
            )
        assert "MAKER_CHECKER_VIOLATION" in str(exc.value.detail)

    def test_async_approval_atomic_consume_success(self, monkeypatch: pytest.MonkeyPatch):
        """Lines 554-566: valid approval is atomically consumed and mirrored."""
        import api.cad_bim_routes as cbr
        from cad_bim.cad_models import ApprovalRecord
        from cad_bim.truth.integrity_gate import compute_sha256

        monkeypatch.setenv("REDIS_URL", "redis://fake.invalid:6399/0")
        store = _FakeApprovalStore()
        _patch_approval_store(monkeypatch, store)
        rec = ApprovalRecord(
            id="apr_ok",
            issued_by="approver-1",
            issued_by_role="admin",
            approved_for_tenant="tenant-r16-a",
            action="save",
            created_at=datetime.now(UTC).isoformat(),
            expires_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            payload_sha256=compute_sha256({"k": 1}),
        )
        store.table["apr_ok"] = rec.model_dump()
        cbr._DESKTOP_APPROVALS["apr_ok"] = rec

        out = asyncio.run(
            cbr._validate_and_consume_desktop_approval_async(
                "apr_ok",
                tenant_id="tenant-r16-a",
                action="save",
                payload={"k": 1},
                executor_user_id="executor-1",
            )
        )
        assert out.consumed_at is not None
        assert cbr._DESKTOP_APPROVALS["apr_ok"].consumed_at is not None
        assert store.consumed == ["apr_ok"]

    def test_async_approval_consume_race_returns_403(self, monkeypatch: pytest.MonkeyPatch):
        """Lines 555-556: atomic_consume losing the race raises APPROVAL_ALREADY_USED."""
        from fastapi import HTTPException

        import api.cad_bim_routes as cbr
        from cad_bim.cad_models import ApprovalRecord
        from cad_bim.truth.integrity_gate import compute_sha256

        monkeypatch.setenv("REDIS_URL", "redis://fake.invalid:6399/0")
        store = _FakeApprovalStore()
        _patch_approval_store(monkeypatch, store)
        rec = ApprovalRecord(
            id="apr_race",
            issued_by="approver-1",
            issued_by_role="admin",
            approved_for_tenant="tenant-r16-a",
            action="save",
            created_at=datetime.now(UTC).isoformat(),
            expires_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            payload_sha256=compute_sha256({}),
        )
        store.table["apr_race"] = rec.model_dump()
        # Simulate losing the race: consume returns None
        monkeypatch.setattr(
            store, "atomic_consume", AsyncMock(return_value=None), raising=False
        )
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                cbr._validate_and_consume_desktop_approval_async(
                    "apr_race", tenant_id="tenant-r16-a", action="save", payload={}
                )
            )
        assert "APPROVAL_ALREADY_USED" in str(exc.value.detail)

    def test_release_desktop_approval_async_paths(self, monkeypatch: pytest.MonkeyPatch):
        """Lines 571-591: release is a no-op without record / without redis; restores atomically."""
        import api.cad_bim_routes as cbr
        from cad_bim.cad_models import ApprovalRecord
        from cad_bim.truth.integrity_gate import compute_sha256

        # rec is None -> early return (571-572)
        asyncio.run(cbr._release_desktop_approval_async(None))

        rec = ApprovalRecord(
            id="apr_rel",
            issued_by="approver-1",
            issued_by_role="admin",
            approved_for_tenant="tenant-r16-a",
            action="save",
            created_at=datetime.now(UTC).isoformat(),
            expires_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            payload_sha256=compute_sha256({}),
        )
        # Without redis: only the in-memory release runs (573-575)
        monkeypatch.delenv("REDIS_URL", raising=False)
        asyncio.run(cbr._release_desktop_approval_async(rec))

        # With redis and remaining TTL: atomic_create restore (581-591)
        monkeypatch.setenv("REDIS_URL", "redis://fake.invalid:6399/0")
        store = _FakeApprovalStore()
        _patch_approval_store(monkeypatch, store)
        asyncio.run(cbr._release_desktop_approval_async(rec))
        assert store.created and store.created[0][0] == "apr_rel"

        # Already expired reservation: nothing restored (582-583)
        expired = rec.model_copy(
            update={"id": "apr_exp", "expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()}
        )
        asyncio.run(cbr._release_desktop_approval_async(expired))
        assert all(cid != "apr_exp" for cid, _t, _s in store.created)

    def _dispatch_envelope(self, action: str, approval_id: str | None = None) -> dict[str, Any]:
        return {
            "command_id": "cmd-1",
            "study_run_id": "study-1",
            "target_software": "AutoCAD",
            "action": action,
            "idempotency_key": "idem-1",
            "payload": {"k": 1},
            "approval_id": approval_id,
            "source_kind": "user",
        }

    def test_dispatch_command_release_on_connection_error(
        self, cad_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines 678/680/704: ConnectionError dispatch releases the reserved approval."""
        import api.cad_bim_routes as cbr

        monkeypatch.delenv("REDIS_URL", raising=False)
        rec = cbr.register_desktop_approval(
            issued_by="approver-1",
            issued_by_role="admin",
            approved_for_tenant="tenant-r16-a",
            action="save",
            payload={"k": 1},
            ttl_minutes=5,
        )
        rec = rec.model_copy(update={"consumed_at": None})

        async def _boom(**kwargs):
            raise ConnectionError("desktop agent offline")

        monkeypatch.setattr(cbr.wss_gateway, "dispatch_command", _boom, raising=False)
        with TestClient(cad_app) as client:
            resp = client.post(
                "/api/v1/cad-bim/desktop/dispatch-command",
                json=self._dispatch_envelope("save", approval_id=rec.id),
            )
        assert resp.status_code == 404
        assert "Desktop agent offline" in resp.json()["detail"]

    def test_dispatch_command_release_on_contract_error(
        self, cad_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ):
        """Line 700: CommandContractError dispatch releases the reserved approval."""
        import api.cad_bim_routes as cbr
        from cad_bim.contracts.command_registry import CommandContractError

        monkeypatch.delenv("REDIS_URL", raising=False)
        rec = cbr.register_desktop_approval(
            issued_by="approver-1",
            issued_by_role="admin",
            approved_for_tenant="tenant-r16-a",
            action="save",
            payload={"k": 1},
            ttl_minutes=5,
        )
        rec = rec.model_copy(update={"consumed_at": None})

        async def _boom(**kwargs):
            raise CommandContractError("FORBIDDEN: nope")

        monkeypatch.setattr(cbr.wss_gateway, "dispatch_command", _boom, raising=False)
        with TestClient(cad_app) as client:
            resp = client.post(
                "/api/v1/cad-bim/desktop/dispatch-command",
                json=self._dispatch_envelope("save", approval_id=rec.id),
            )
        assert resp.status_code == 403
        assert "FORBIDDEN" in resp.json()["detail"]

    def test_dispatch_command_release_on_timeout(
        self, cad_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ):
        """Line 711: TimeoutError dispatch releases the reserved approval."""
        import api.cad_bim_routes as cbr

        monkeypatch.delenv("REDIS_URL", raising=False)
        rec = cbr.register_desktop_approval(
            issued_by="approver-1",
            issued_by_role="admin",
            approved_for_tenant="tenant-r16-a",
            action="save",
            payload={"k": 1},
            ttl_minutes=5,
        )
        rec = rec.model_copy(update={"consumed_at": None})

        async def _boom(**kwargs):
            raise TimeoutError("timed out")

        monkeypatch.setattr(cbr.wss_gateway, "dispatch_command", _boom, raising=False)
        with TestClient(cad_app) as client:
            resp = client.post(
                "/api/v1/cad-bim/desktop/dispatch-command",
                json=self._dispatch_envelope("save", approval_id=rec.id),
            )
        assert resp.status_code == 504
        assert "timeout" in resp.json()["detail"].lower()

    def test_websocket_rejects_when_register_fails(self, cad_app: FastAPI, monkeypatch: pytest.MonkeyPatch):
        """Line 822-824: token present but gateway register fails -> 4401 close."""
        import api.cad_bim_routes as cbr

        async def _none(**kwargs):
            return None

        monkeypatch.setattr(cbr.wss_gateway, "register", _none, raising=False)
        with TestClient(cad_app) as client:
            with pytest.raises(starlette.websockets.WebSocketDisconnect):
                with client.websocket_connect(
                    "/api/v1/cad-bim/agent-channel?software=AutoCAD",
                    headers={"X-Pairing-Token": "aet_dummy"},
                ):
                    pass

class _FakeHttpxResponse:
    def __init__(self, status_code: int = 200, payload: Any = None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {"text": "شغل اللود فلو"}

    def json(self) -> Any:
        return self._payload


class _FakeHttpxClient:
    """In-process httpx.AsyncClient double — records the POST, returns scripted data."""

    script: dict[str, Any] = {"status_code": 200, "payload": None}
    posts: list[dict[str, Any]] = []

    def __init__(self, timeout: Any = None, transport: Any = None) -> None:
        pass

    async def __aenter__(self) -> _FakeHttpxClient:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def post(self, url: str, **kwargs: Any) -> _FakeHttpxResponse:
        type(self).posts.append({"url": url, **kwargs})
        return _FakeHttpxResponse(
            status_code=type(self).script["status_code"],
            payload=type(self).script["payload"],
        )


@pytest.fixture
def audio_app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    import httpx

    from api.audio_routes import router

    monkeypatch.setattr(httpx, "AsyncClient", _FakeHttpxClient)
    _FakeHttpxClient.script = {"status_code": 200, "payload": {"text": "run load flow"}}
    _FakeHttpxClient.posts = []
    app = _build_app(router)
    _wire_auth(app, _make_user("engineer"))
    return app


class TestAudioRoutes:
    def test_is_audio_transcribe_enabled_env_matrix(self, monkeypatch: pytest.MonkeyPatch):
        from api.audio_routes import is_audio_transcribe_enabled

        monkeypatch.delenv("AUDIO_TRANSCRIBE_ENABLED", raising=False)
        assert is_audio_transcribe_enabled() is False
        for val in ("true", "1", "YES"):
            monkeypatch.setenv("AUDIO_TRANSCRIBE_ENABLED", val)
            assert is_audio_transcribe_enabled() is True

    def test_resolve_asr_provider_matrix(self, monkeypatch: pytest.MonkeyPatch):
        from api.audio_routes import _resolve_asr_provider

        for key in ("ASR_PROVIDER", "ASR_SELFHOSTED_URL", "ASR_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("ASR_BASE_URL", "https://asr.example.internal/v1/")
        monkeypatch.setenv("ASR_MODEL", "whisper-large")

        # nothing configured
        assert _resolve_asr_provider() == ("unconfigured", {})

        # default + selfhosted url
        monkeypatch.setenv("ASR_SELFHOSTED_URL", "http://whisper.internal:9000/asr")
        provider, cfg = _resolve_asr_provider()
        assert provider == "selfhosted" and cfg["url"].endswith("/asr")

        # forced selfhosted without url
        monkeypatch.setenv("ASR_PROVIDER", "selfhosted")
        monkeypatch.delenv("ASR_SELFHOSTED_URL", raising=False)
        assert _resolve_asr_provider() == ("unconfigured", {})

        # forced selfhosted with url
        monkeypatch.setenv("ASR_SELFHOSTED_URL", "http://whisper.internal:9000/asr")
        assert _resolve_asr_provider()[0] == "selfhosted"

        # forced openai without key
        monkeypatch.setenv("ASR_PROVIDER", "openai")
        monkeypatch.delenv("ASR_SELFHOSTED_URL", raising=False)
        assert _resolve_asr_provider() == ("unconfigured", {})

        # forced openai_compatible with key
        monkeypatch.setenv("ASR_PROVIDER", "openai_compatible")
        monkeypatch.setenv("ASR_API_KEY", "sk-r16-test")
        provider, cfg = _resolve_asr_provider()
        assert provider == "openai_compatible"
        assert cfg["base_url"] == "https://asr.example.internal/v1"
        assert cfg["api_key"] == "sk-r16-test"

        # default + api key
        monkeypatch.delenv("ASR_PROVIDER", raising=False)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-fallback")
        assert _resolve_asr_provider()[0] == "openai_compatible"

    def test_validate_audio_upload_matrix(self):
        from fastapi import HTTPException

        from api.audio_routes import _validate_audio_upload

        def _up(ct: str, name: str) -> SimpleNamespace:
            return SimpleNamespace(content_type=ct, filename=name)

        assert _validate_audio_upload(_up("audio/webm", "a.webm")) == "audio/webm"
        assert _validate_audio_upload(_up("application/octet-stream", "a.wav")) == "audio/wav"
        with pytest.raises(HTTPException) as exc:
            _validate_audio_upload(_up("text/plain", "a.exe"))
        assert exc.value.status_code == 415

    def test_transcribe_endpoint_disabled_returns_503(
        self, audio_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.delenv("AUDIO_TRANSCRIBE_ENABLED", raising=False)
        with TestClient(audio_app) as client:
            resp = client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("voice.webm", b"data", "audio/webm")},
            )
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "AUDIO_TRANSCRIBE_DISABLED"

    def test_transcribe_endpoint_empty_and_oversized(
        self, audio_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ):
        import api.audio_routes as ar

        monkeypatch.setenv("AUDIO_TRANSCRIBE_ENABLED", "true")
        with TestClient(audio_app) as client:
            empty = client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("voice.webm", b"", "audio/webm")},
            )
            assert empty.status_code == 400
            assert empty.json()["detail"]["code"] == "EMPTY_AUDIO_FILE"

            big = b"x" * (ar._MAX_AUDIO_BYTES + 10)
            too_large = client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("voice.webm", big, "audio/webm")},
            )
            assert too_large.status_code == 413
            assert too_large.json()["detail"]["code"] == "AUDIO_PAYLOAD_TOO_LARGE"

    def test_transcribe_endpoint_unconfigured_provider(
        self, audio_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ):
        for key in ("AUDIO_TRANSCRIBE_ENABLED", "ASR_PROVIDER", "ASR_SELFHOSTED_URL", "ASR_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("AUDIO_TRANSCRIBE_ENABLED", "true")
        with TestClient(audio_app) as client:
            resp = client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("voice.webm", b"data", "audio/webm")},
            )
        assert resp.status_code == 503
        assert resp.json()["detail"]["code"] == "ASR_NOT_CONFIGURED"

    def test_transcribe_endpoint_full_success(
        self, audio_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("AUDIO_TRANSCRIBE_ENABLED", "true")
        monkeypatch.setenv("ASR_SELFHOSTED_URL", "http://whisper.internal:9000/asr")
        _FakeHttpxClient.script = {
            "status_code": 200,
            "payload": {"text": "شغل اللود فلو على الشبكة"},
        }
        with TestClient(audio_app) as client:
            resp = client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("voice.webm", b"data", "audio/webm")},
                data={"language": "ar", "dialect": "egy"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["provider"] == "selfhosted"
        assert body["sanitized_text"]
        assert body["normalized_text"]
        assert _FakeHttpxClient.posts


# ===========================================================================
# 3. api/agents.py
# ===========================================================================


class TestAgentHelpers:
    def test_validate_audit_dir_empty_returns_none(self, monkeypatch: pytest.MonkeyPatch):
        from api.agents import _validate_audit_dir

        assert _validate_audit_dir(None) is None
        assert _validate_audit_dir("   ") is None

    def test_validate_audit_dir_rejects_outside_root(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ):
        from fastapi import HTTPException

        from api.agents import _validate_audit_dir

        root = tmp_path / "audit-root"
        root.mkdir()
        monkeypatch.setenv("CUA_AUDIT_ROOTS", str(root))
        with pytest.raises(HTTPException) as exc:
            _validate_audit_dir(str(tmp_path / "outside"))
        assert exc.value.status_code == 403

    def test_validate_audit_dir_rejects_unresolvable_path(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ):
        from fastapi import HTTPException

        from api.agents import _validate_audit_dir

        root = tmp_path / "audit-root2"
        root.mkdir()
        monkeypatch.setenv("CUA_AUDIT_ROOTS", str(root))
        with pytest.raises(HTTPException) as exc:
            _validate_audit_dir("bad\x00path")
        assert exc.value.status_code == 403

    def test_get_agent_model_provider_jwt_and_api_key(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        import api.agents as ag

        # valid bearer token
        monkeypatch.setattr(
            "api.dependencies._validate_jwt_access_token_sync",
            lambda token, require_sub=True: {"sub": "user-9"},
            raising=False,
        )
        from starlette.requests import Request

        def _req(headers: dict[str, str]) -> Request:
            raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
            return Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/",
                    "query_string": b"",
                    "headers": raw,
                }
            )

        model, provider = ag._get_agent_model_provider(
            _req({"authorization": "Bearer abc.def.ghi"})
        )
        assert (model, provider) == ("gpt-5.5", "openai")

        # malformed token -> falls through to masked
        def _raise(token, require_sub=True):
            raise ValueError("bad token")

        monkeypatch.setattr(
            "api.dependencies._validate_jwt_access_token_sync", _raise, raising=False
        )
        assert ag._get_agent_model_provider(
            _req({"authorization": "Bearer junk"})
        ) == ("cloud-standard", "platform")

        # valid x-api-key (ENGINEERING_SERVICE_API_KEY seeded by conftest)
        monkeypatch.setattr(
            "api.dependencies._validate_jwt_access_token_sync",
            lambda token, require_sub=True: None,
            raising=False,
        )
        assert ag._get_agent_model_provider(
            _req({"x-api-key": os.environ["ENGINEERING_SERVICE_API_KEY"]})
        ) == ("gpt-5.5", "openai")


class TestAgentsEndpoints:
    @pytest.fixture
    def agents_app(self) -> FastAPI:
        from api.agents import router

        app = _build_app(router)
        _wire_auth(app, _make_user("operator"))
        return app

    def test_agents_health_internal_error_returns_500(
        self, agents_app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ):
        import agents.registry as registry_mod

        def _boom():
            raise RuntimeError("registry exploded")

        monkeypatch.setattr(registry_mod, "create_agent_registry", _boom, raising=False)
        with TestClient(agents_app) as client:
            resp = client.get("/api/v1/agents/health")
        assert resp.status_code == 500
        body = resp.json()
        assert body["success"] is False

    def test_etap_gui_execute_rejects_out_of_root_audit_dir(
        self, agents_app: FastAPI, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ):
        import agents.etap_gui_agent as gui_mod

        class _FakeAgent:
            def __init__(self) -> None:
                pass

        monkeypatch.setattr(gui_mod, "ETAPGUIAgent", _FakeAgent, raising=False)
        root = tmp_path / "roots"
        root.mkdir()
        monkeypatch.setenv("CUA_AUDIT_ROOTS", str(root))
        with TestClient(agents_app) as client:
            resp = client.post(
                "/api/v1/agents/etap-gui/execute",
                json={"message": "open ETAP", "audit_dir": str(tmp_path / "outside")},
            )
        assert resp.status_code == 403

    @staticmethod
    def _fake_cua_agent(monkeypatch: pytest.MonkeyPatch, callback_probe: dict[str, Any]) -> None:
        import agents.etap_gui_agent as gui_mod

        class _FakeAgent:
            def __init__(self) -> None:
                pass

            def execute_cua_loop(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
                on_confirmation_request = kwargs.get("on_confirmation_request")
                if on_confirmation_request is not None:
                    # non-matching action -> falls through to session auto-approve
                    # and broker checks (fail-closed)
                    callback_probe["granted"] = on_confirmation_request({"target": "button"})
                return {
                    "steps_executed": 1,
                    "objective_complete": True,
                    "mode": "fake",
                    "confirmation_granted": callback_probe.get("granted"),
                }

        monkeypatch.setattr(gui_mod, "ETAPGUIAgent", _FakeAgent, raising=False)

    def _override_fake_db(self, app: FastAPI, results: list[Any], db_recorder: dict[str, Any]) -> None:
        from api.database import get_db

        class _FakeDb:
            async def execute(self, *a: Any, **k: Any) -> Any:
                db_recorder["executes"] += 1
                return results.pop(0)

            async def commit(self) -> None:
                db_recorder["commits"] += 1

            async def rollback(self) -> None:
                db_recorder["rollbacks"] += 1

        async def _yield_db():
            yield _FakeDb()

        app.dependency_overrides[get_db] = _yield_db

    def test_etap_gui_execute_replay_blocked_rowcount_zero(
        self, agents_app: FastAPI, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
    ):
        import api.dual_control as dual_control
        from api.approvals import _utc_now

        probe: dict[str, Any] = {}
        self._fake_cua_agent(monkeypatch, probe)
        monkeypatch.setattr(
            dual_control, "record_approval_event", lambda *a, **k: None, raising=False
        )

        action = SimpleNamespace(
            id="act-2",
            status="approved",
            tenant_id="tenant-r16-a",
            tool="cua_action",
            args_hash="deadbeef",
            session_id=None,
            expires_at=_utc_now() + timedelta(seconds=600),
        )
        res_select = SimpleNamespace(scalar_one_or_none=lambda: action)
        res_update = SimpleNamespace(rowcount=0)  # replay blocked
        recorder = {"executes": 0, "commits": 0, "rollbacks": 0}
        self._override_fake_db(agents_app, [res_select, res_update], recorder)

        audit_dir = tmp_path / "roots2" / "sess"
        (tmp_path / "roots2").mkdir(exist_ok=True)
        audit_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("CUA_AUDIT_ROOTS", str(tmp_path / "roots2"))

        with TestClient(agents_app) as client:
            resp = client.post(
                "/api/v1/agents/etap-gui/execute",
                json={
                    "message": "click the run button",
                    "approval_id": "act-2",
                    "audit_dir": str(audit_dir),
                },
            )
        assert resp.status_code == 200
        assert recorder["rollbacks"] == 1
        assert recorder["commits"] == 0


# ===========================================================================
# 4. integrations/zenon_network_export/live_values.py
# ===========================================================================


def _zenon_import_result() -> Any:
    from core_model.bus import Bus
    from core_model.load import Load
    from core_model.system import System
    from integrations.zenon_network_export.contract import (
        ZenonNetworkExport,
        ZenonProjectMetadata,
    )
    from integrations.zenon_network_export.reader import ZenonImportResult

    sys_model = System(base_mva=100.0)
    b1 = Bus(bus_id="BUS_1", base_kv=132.0, voltage_magnitude=1.0)
    b2 = Bus(bus_id="BUS_2", base_kv=33.0, voltage_magnitude=1.0)
    sys_model.add_bus(b1)
    sys_model.add_bus(b2)
    ld1 = Load(load_id="LOAD_1", bus=b2, load_power=complex(10.0, 5.0))
    sys_model.add_load(ld1)
    contract = ZenonNetworkExport(
        project=ZenonProjectMetadata(name="R16", source_system="zenon")
    )
    return ZenonImportResult(
        system=sys_model,
        contract=contract,
        extra_elements={
            "breakers": [{"id": "BRK_1", "status": 0}],
            "switches": [{"id": "SW_1", "status": 0}],
            "opcua_tag_map": {"voltages": {"BUS_1": "Z1.V1"}},
        },
        warnings=[],
        errors=[],
        incomplete=[],
    )


class _FakeBrowseName:
    def __init__(self, name: str) -> None:
        self.Name = name


class _FakeNodeId:
    def __init__(self, identifier: Any) -> None:
        self.Identifier = identifier


class _FakeUaNode:
    """Fake asyncua Node with scripted read_value / browse behaviour."""

    def __init__(
        self,
        identifier: Any,
        browse_name: str,
        value: Any = None,
        *,
        fail_read: bool = False,
    ) -> None:
        self.nodeid = _FakeNodeId(identifier)
        self._browse_name = browse_name
        self._value = value
        self._fail_read = fail_read

    async def read_browse_name(self) -> _FakeBrowseName:
        return _FakeBrowseName(self._browse_name)

    async def read_value(self) -> Any:
        if self._fail_read:
            raise RuntimeError("read refused")
        return self._value


class _FakeOpcUaClient:
    """Fake asyncua Client: direct reads fail, browse discovers leaves."""

    def __init__(self, url: str = "", timeout: float = 0.0) -> None:
        self.url = url
        self.connected = False
        self.disconnected = False
        # Direct reads always fail -> unresolved -> browse fallback kicks in.
        self._direct_node = _FakeUaNode("direct", "direct", fail_read=True)
        top = _FakeUaNode("top-obj", "Zone1")
        sub = _FakeUaNode("sub-obj", "Devices")
        leaf1 = _FakeUaNode("LOAD_1", "LOAD_1", value=12.5)
        leaf2 = _FakeUaNode(7, "BRK_1", value=True)  # non-str identifier branch
        sub.get_children = AsyncMock(return_value=[leaf1, leaf2])
        top.get_children = AsyncMock(return_value=[sub])

        class _Objects:
            def __init__(self, children: list[Any]) -> None:
                self._children = children

            async def get_children(self) -> list[Any]:
                return self._children

        class _Nodes:
            def __init__(self, children: list[Any]) -> None:
                self.objects = _Objects(children)

        self.nodes = _Nodes([top])

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.disconnected = True

    def get_node(self, tag: str) -> _FakeUaNode:
        return self._direct_node

    async def get_namespace_array(self) -> list[str]:
        return ["", "urn:zenon:gateway"]  # len <= 2 -> ns_index 1


class TestZenonLiveValues:
    def test_flag_uses_strict_feature_enabled(self, monkeypatch: pytest.MonkeyPatch):
        import api.feature_flags as ff
        from integrations.zenon_network_export.live_values import (
            is_zenon_live_values_enabled,
        )

        monkeypatch.setattr(ff, "is_strict_feature_enabled", lambda key, default=False, **k: True, raising=False)
        assert is_zenon_live_values_enabled() is True
        monkeypatch.setattr(ff, "is_strict_feature_enabled", lambda key, default=False, **k: False, raising=False)
        assert is_zenon_live_values_enabled() is False

    @pytest.mark.asyncio
    async def test_enrich_tcp_blocked_reports_blocked(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Line 83: TCP probe failure is caught and reported as BLOCKED."""
        from integrations.zenon_network_export import live_values as lv

        monkeypatch.setenv("FEATURE_FLAG_ZENON_LIVE_VALUES", "true")

        async def _refuse(host: str, port: int) -> Any:
            raise OSError("connection refused (fake)")

        monkeypatch.setattr(asyncio, "open_connection", _refuse)
        result = await lv.enrich_zenon_live_values(
            _zenon_import_result(), endpoint="opc.tcp://127.0.0.1:4840/zenon/gateway"
        )
        assert any("BLOCKED" in w for w in result.warnings)
        assert any(inc["status"] == "BLOCKED" for inc in result.incomplete)

    @pytest.mark.asyncio
    async def test_enrich_tcp_ok_but_reader_unavailable(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines 102-105: opc.tcp endpoint delegates to reader; None -> TELEMETRY_UNAVAILABLE."""
        from integrations.zenon_network_export import live_values as lv

        monkeypatch.setenv("FEATURE_FLAG_ZENON_LIVE_VALUES", "true")

        reader, writer = AsyncMock(), AsyncMock()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(reader, writer)))
        monkeypatch.setattr(
            lv, "_fetch_opcua_measurements", AsyncMock(return_value=None), raising=False
        )
        result = await lv.enrich_zenon_live_values(
            _zenon_import_result(), endpoint="opc.tcp://127.0.0.1:4840/zenon/gateway"
        )
        assert any("TELEMETRY_UNAVAILABLE" in inc["status"] for inc in result.incomplete)
        assert result.system.buses["BUS_1"].voltage_magnitude == 1.0

    @pytest.mark.asyncio
    async def test_fetch_opcua_measurements_import_error(self, monkeypatch: pytest.MonkeyPatch):
        """Lines 273-278: absent asyncua -> None (fail-closed)."""
        from integrations.zenon_network_export import live_values as lv

        monkeypatch.delitem(sys.modules, "asyncua", raising=False)
        out = await lv._fetch_opcua_measurements(
            "opc.tcp://127.0.0.1:4840/zenon/gateway", _zenon_import_result()
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_fetch_opcua_connect_failure_returns_none(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines 305-310: handshake failure -> None."""
        from integrations.zenon_network_export import live_values as lv

        class _FailingClient(_FakeOpcUaClient):
            async def connect(self) -> None:
                raise RuntimeError("bad endpoint (fake)")

        fake = types.ModuleType("asyncua")
        fake.Client = _FailingClient
        monkeypatch.setitem(sys.modules, "asyncua", fake)

        out = await lv._fetch_opcua_measurements(
            "opc.tcp://127.0.0.1:4840/zenon/gateway", _zenon_import_result()
        )
        assert out is None

    @pytest.mark.asyncio
    async def test_fetch_opcua_no_tags_returns_empty_measurements(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines 301-303: model without tags -> empty measurements."""
        from integrations.zenon_network_export import live_values as lv

        fake = types.ModuleType("asyncua")
        fake.Client = _FakeOpcUaClient
        monkeypatch.setitem(sys.modules, "asyncua", fake)

        empty = _zenon_import_result()
        empty.extra_elements.pop("opcua_tag_map")
        empty.system.buses.clear()
        empty.system.loads.clear()
        empty.extra_elements["breakers"] = []
        empty.extra_elements["switches"] = []
        out = await lv._fetch_opcua_measurements(
            "opc.tcp://127.0.0.1:4840/zenon/gateway", empty
        )
        assert out == {"voltages": {}, "loads": {}, "status": {}}

    @pytest.mark.asyncio
    async def test_fetch_opcua_browse_fallback_resolves_tags(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines 312-387: full read flow — direct fails, browse resolves, mapping returned."""
        from integrations.zenon_network_export import live_values as lv

        fake = types.ModuleType("asyncua")
        fake.Client = _FakeOpcUaClient
        monkeypatch.setitem(sys.modules, "asyncua", fake)

        result = _zenon_import_result()
        out = await lv._fetch_opcua_measurements(
            "opc.tcp://127.0.0.1:4840/zenon/gateway", result
        )
        assert out is not None
        assert out["loads"].get("LOAD_1") == 12.5
        assert out["status"].get("BRK_1") is True
        assert result.extra_elements["opcua_server_endpoint"].endswith("/zenon/gateway")
        assert result.extra_elements["opcua_discovered_nodes_count"] >= 1

    @pytest.mark.asyncio
    async def test_fetch_opcua_browse_exception_is_contained(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines 372-373: browse fallback failure does not lose direct reads."""
        from integrations.zenon_network_export import live_values as lv

        class _BrowseFailClient(_FakeOpcUaClient):
            def __init__(self, url: str = "", timeout: float = 0.0) -> None:
                super().__init__(url=url, timeout=timeout)
                # direct reads now succeed for every tag
                self._direct_node = _FakeUaNode("direct", "direct", value=1.03)

                class _Objects:
                    async def get_children(self) -> list[Any]:
                        raise RuntimeError("browse denied (fake)")

                class _Nodes:
                    def __init__(self) -> None:
                        self.objects = _Objects()

                self.nodes = _Nodes()

        fake = types.ModuleType("asyncua")
        fake.Client = _BrowseFailClient
        monkeypatch.setitem(sys.modules, "asyncua", fake)

        result = _zenon_import_result()
        out = await lv._fetch_opcua_measurements(
            "opc.tcp://127.0.0.1:4840/zenon/gateway", result
        )
        assert out is not None
        # direct reads succeeded for every mapped tag
        assert out["voltages"]


# ===========================================================================
# 5. scada_protocols/opcua/client.py
# ===========================================================================


def _opcua_client_config() -> Any:
    from scada_protocols.common.config import OpcUaConfig

    return OpcUaConfig(
        clients=[{"name": "gw1", "endpoint": "opc.tcp://127.0.0.1:4840/fake", "publish_interval_ms": 10}],
        node_map=[{"node_id": "ns=2;s=V1", "element_id": "BUS_1", "measurement_type": "voltage"}],
        publish_interval_ms=10,
    )


class _FakePollClient:
    """Fake asyncua Client for the polling loop."""

    on_connect: Any = None  # optional hook called on connect()

    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint
        self.disconnected = False
        self._nodes: dict[str, Any] = {}

    def set_node(self, node_id: str, value: Any = None, fail: bool = False) -> None:
        self._nodes[node_id] = _FakeUaNode(node_id, node_id, value=value, fail_read=fail)

    async def connect(self) -> None:
        hook = type(self).on_connect
        if hook is not None:
            hook()
        if getattr(type(self), "fail_connect", False):
            raise RuntimeError("connect refused (fake)")

    async def disconnect(self) -> None:
        self.disconnected = True

    def get_node(self, node_id: str) -> _FakeUaNode:
        return self._nodes.get(node_id) or _FakeUaNode(node_id, node_id, value=1.0)


class TestOpcUaClientAdapter:
    @pytest.mark.asyncio
    async def test_ensure_client_matrix(self):
        """Lines 123-140: cached / throttled / failure / success branches."""
        from scada_protocols.opcua.client import OpcUaClientAdapter

        adapter = OpcUaClientAdapter(_opcua_client_config())
        clients: dict[str, Any] = {}
        attempts: dict[str, float] = {}

        # no cached client, first attempt -> connects
        c1 = await adapter._ensure_client(
            _FakePollClient, clients, attempts, "gw1", "opc.tcp://fake/1", 10
        )
        assert c1 is not None and clients["gw1"] is c1

        # cached client short-circuits
        c2 = await adapter._ensure_client(
            _FakePollClient, clients, attempts, "gw1", "opc.tcp://fake/1", 10
        )
        assert c2 is c1

        # throttled (attempt recorded just now) -> None after tiny sleep
        attempts["gw2"] = asyncio.get_running_loop().time()
        c3 = await adapter._ensure_client(
            _FakePollClient, clients, attempts, "gw2", "opc.tcp://fake/2", 10
        )
        assert c3 is None

        # connect failure -> error marked, None returned
        _FakePollClient.fail_connect = True
        c4 = await adapter._ensure_client(
            _FakePollClient, clients, attempts, "gw3", "opc.tcp://fake/3", 10
        )
        assert c4 is None
        assert adapter._metric.errors >= 1
        _FakePollClient.fail_connect = False

    @pytest.mark.asyncio
    async def test_read_endpoint_nodes_success_and_failure(self):
        """Lines 150-169: good read ingests; failed read disconnects and ingests bad."""
        from scada_protocols.opcua.client import OpcUaClientAdapter

        received: list[tuple[str, str, float, str, str]] = []
        adapter = OpcUaClientAdapter(
            _opcua_client_config(), on_measurement=lambda *a, **k: received.append(a)
        )
        client = _FakePollClient("opc.tcp://fake/1")
        client.set_node("ns=2;s=V1", value=13.4)

        lookup = {"ns=2;s=V1": ("BUS_1", "voltage")}
        clients = {"gw1": client}
        await adapter._read_endpoint_nodes("gw1", client, lookup, clients)
        assert received and received[0][0] == "BUS_1" and received[0][2] == 13.4
        assert received[0][3] == "good"

        # failure path
        client.set_node("ns=2;s=V1", fail=True)
        await adapter._read_endpoint_nodes("gw1", client, lookup, clients)
        assert client.disconnected
        assert "gw1" not in clients
        assert received[-1][3] == "bad"

    @pytest.mark.asyncio
    async def test_sleep_poll_interval_stop_and_full(self):
        """Lines 173-179: immediate stop and normal completion."""
        from scada_protocols.opcua.client import OpcUaClientAdapter

        adapter = OpcUaClientAdapter(_opcua_client_config())
        adapter._stop_event = threading.Event()
        # stop already set -> returns immediately (176-177)
        await adapter._sleep_poll_interval(1000)
        adapter._stop_event.clear()
        # normal completion path (178-179)
        await adapter._sleep_poll_interval(30)

    @pytest.mark.asyncio
    async def test_poll_client_entry_paths(self):
        """Lines 189-203: empty endpoint, throttled None, and full poll cycle."""
        from scada_protocols.opcua.client import OpcUaClientAdapter

        received: list[tuple[str, str, float, str, str]] = []
        adapter = OpcUaClientAdapter(
            _opcua_client_config(), on_measurement=lambda *a, **k: received.append(a)
        )
        clients: dict[str, Any] = {}
        attempts: dict[str, float] = {}

        # empty endpoint -> early return
        await adapter._poll_client_entry(
            _FakePollClient, {"name": "x", "endpoint": ""}, clients, attempts
        )

        # throttled -> client None -> early return (197-198)
        attempts["gw1"] = asyncio.get_running_loop().time()
        await adapter._poll_client_entry(
            _FakePollClient,
            {"name": "gw1", "endpoint": "opc.tcp://fake/1", "publish_interval_ms": 10},
            clients,
            attempts,
        )
        attempts.clear()

        # full cycle -> connects, reads node, sleeps
        _FakePollClient.on_connect = None
        await adapter._poll_client_entry(
            _FakePollClient,
            {"name": "gw1", "endpoint": "opc.tcp://fake/1", "publish_interval_ms": 10},
            clients,
            attempts,
        )
        assert received and received[0][0] == "BUS_1"
        assert "gw1" in clients

    @pytest.mark.asyncio
    async def test_is_stopped_and_disconnect_all(self):
        """Lines 205-214: stop flag checks and best-effort disconnect."""
        from scada_protocols.opcua.client import OpcUaClientAdapter

        adapter = OpcUaClientAdapter(_opcua_client_config())
        adapter._stop_event = threading.Event()
        assert adapter._is_stopped() is False
        adapter._stop_event.set()
        assert adapter._is_stopped() is True

        good = _FakePollClient("a")
        class _Exploding:
            async def disconnect(self) -> None:
                raise RuntimeError("boom")

        await OpcUaClientAdapter._disconnect_all_clients({"good": good, "bad": _Exploding()})
        assert good.disconnected

    @pytest.mark.asyncio
    async def test_poll_loop_with_fake_asyncua(self, monkeypatch: pytest.MonkeyPatch):
        """Lines 219-234: full poll loop lifecycle against a fake asyncua module."""
        from scada_protocols.opcua.client import OpcUaClientAdapter

        fake = types.ModuleType("asyncua")
        fake.Client = _FakePollClient
        monkeypatch.setitem(sys.modules, "asyncua", fake)

        received: list[tuple[str, str, float, str, str]] = []
        adapter = OpcUaClientAdapter(
            _opcua_client_config(), on_measurement=lambda *a, **k: received.append(a)
        )
        adapter._stop_event = threading.Event()

        # stop_event set before entering the no-clients branch never happens here
        # (config has one client); instead we set the stop flag from the connect hook
        def _set_stop() -> None:
            adapter._stop_event.set()

        _FakePollClient.on_connect = _set_stop
        await adapter._poll_loop()
        assert received and received[0][0] == "BUS_1"
        _FakePollClient.on_connect = None

    @pytest.mark.asyncio
    async def test_poll_loop_no_clients_idles_until_stopped(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Line 220: idle loop with no configured clients returns once stopped."""
        from scada_protocols.common.config import OpcUaConfig
        from scada_protocols.opcua.client import OpcUaClientAdapter

        fake = types.ModuleType("asyncua")
        fake.Client = _FakePollClient
        monkeypatch.setitem(sys.modules, "asyncua", fake)

        adapter = OpcUaClientAdapter(OpcUaConfig(publish_interval_ms=10))
        adapter._stop_event = threading.Event()
        adapter._stop_event.set()  # never sleeps
        await adapter._poll_loop()


# ===========================================================================
# 6. scada_protocols/opcua/server.py
# ===========================================================================


class _FakeVarNode:
    def __init__(self) -> None:
        self.writes: list[float] = []
        self.descriptions: list[str] = []
        self.fail_write = False
        self.fail_description = False
        self.has_write_attribute = False

    async def set_writable(self, writable: bool = True) -> None:
        return None

    async def set_description(self, description: str) -> None:
        if self.fail_description:
            raise RuntimeError("desc refused")
        self.descriptions.append(description)

    async def write_attribute(self, attr: Any, value: Any) -> None:
        if self.fail_write:
            raise RuntimeError("attr write refused")
        self.descriptions.append(str(value))

    async def write_value(self, value: float) -> None:
        if self.fail_write:
            raise RuntimeError("write refused")
        self.writes.append(value)


class TestOpcUaServerAdapter:
    def _adapter(self, **kwargs: Any) -> Any:
        from scada_protocols.common.config import OpcUaConfig
        from scada_protocols.opcua.server import OpcUaServerAdapter

        config = OpcUaConfig(
            node_map=[
                {
                    "node_id": "V1",
                    "element_id": "BUS_1",
                    "measurement_type": "voltage",
                    "browse_name": "V1",
                    "initial_value": 1.0,
                    "description": "bus voltage",
                }
            ],
            publish_interval_ms=10,
        )
        return OpcUaServerAdapter(config, provider=None, **kwargs)

    @pytest.mark.asyncio
    async def test_set_node_description_all_branches(self):
        """Lines 141-152: set_description success/failure and write_attribute fallback."""
        from scada_protocols.opcua.server import OpcUaServerAdapter

        # has set_description and it works
        n1 = _FakeVarNode()
        await OpcUaServerAdapter._set_node_description(n1, "d1")
        assert n1.descriptions == ["d1"]

        # has set_description and it fails (silent)
        n2 = _FakeVarNode()
        n2.fail_description = True
        await OpcUaServerAdapter._set_node_description(n2, "d2")
        assert n2.descriptions == []

        # only write_attribute, asyncua.ua importable, write raises (silent)
        fake_ua = types.ModuleType("asyncua.ua")
        fake_ua.AttributeId = SimpleNamespace(Description=7)
        fake_ua.LocalizedText = lambda text: text
        monkey_mod = sys.modules.setdefault("asyncua.ua", fake_ua)
        n3 = _FakeVarNode()
        del n3.__class__.set_description  # type: ignore[attr-defined]
        n3.has_write_attribute = True
        try:
            await OpcUaServerAdapter._set_node_description(n3, "d3")
        finally:
            if monkey_mod is fake_ua:
                sys.modules.pop("asyncua.ua", None)

    async def test_publish_snapshot_once_paths(self):
        """Lines 171-182: provider-less, missing hint, good write, failed write."""
        adapter = self._adapter()
        await adapter._publish_snapshot_once()  # provider None -> return

        node = _FakeVarNode()
        adapter._var_nodes = {"V1": node}
        adapter._provider = lambda: {"V1": 1.025, "OTHER": 9.9}
        await adapter._publish_snapshot_once()
        assert node.writes == [1.025]
        assert adapter._metric.points_served >= 1

        node.fail_write = True
        before = adapter._metric.errors
        await adapter._publish_snapshot_once()
        assert adapter._metric.errors == before + 1

    @pytest.mark.asyncio
    async def test_refresh_loop_survives_provider_errors(self):
        """Lines 186-195: loop keeps running when provider raises; cancel stops it."""
        adapter = self._adapter()
        adapter._var_nodes = {}
        calls = {"n": 0}

        def _bad_provider() -> dict[str, float]:
            calls["n"] += 1
            raise RuntimeError("provider down (fake)")

        adapter._provider = _bad_provider
        task = asyncio.create_task(adapter._refresh_loop())
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert calls["n"] >= 1
        assert adapter._metric.errors >= 1

    @pytest.mark.asyncio
    async def test_serve_lifecycle_with_fake_server(self, monkeypatch: pytest.MonkeyPatch):
        """Lines 198-218 (+222-228): serve builds space, starts, stops cleanly."""
        fake_ua = types.ModuleType("asyncua.ua")
        fake_ua.AttributeId = SimpleNamespace(Description=7)
        fake_ua.LocalizedText = lambda text: text
        fake = types.ModuleType("asyncua")
        fake.ua = fake_ua

        created_nodes: list[_FakeVarNode] = []

        class _FakeFolder:
            async def add_variable(self, nsidx: int, name: str, initial: float) -> _FakeVarNode:
                node = _FakeVarNode()
                created_nodes.append(node)
                return node

        class _FakeObjects:
            async def add_folder(self, nsidx: int, name: str) -> _FakeFolder:
                return _FakeFolder()

        class _FakeServer:
            def __init__(self) -> None:
                self.nodes = SimpleNamespace(objects=SimpleNamespace())
                self.nodes.objects = SimpleNamespace(
                    add_folder=AsyncMock(side_effect=lambda nsidx, name: _FakeFolder())
                )
                self.started = False
                self.stopped = False

            async def init(self) -> None:
                return None

            def set_endpoint(self, endpoint: str) -> None:
                self.endpoint = endpoint

            def set_server_name(self, name: str) -> None:
                self.name = name

            async def register_namespace(self, uri: str) -> int:
                return 4

            async def start(self) -> None:
                self.started = True
                raise RuntimeError("server start refused (fake)")

            async def stop(self) -> None:
                self.stopped = True

        fake.Server = _FakeServer
        monkeypatch.setitem(sys.modules, "asyncua", fake)
        monkeypatch.setitem(sys.modules, "asyncua.ua", fake_ua)

        adapter = self._adapter()
        adapter._provider = lambda: {"V1": 1.0}
        with pytest.raises((RuntimeError, asyncio.CancelledError)):
            await adapter._serve()
        assert adapter._var_nodes  # address space was built
        assert adapter._instance is not None

    @pytest.mark.asyncio
    async def test_serve_start_success_then_cancel(self, monkeypatch: pytest.MonkeyPatch):
        """Lines 220-222: running serve loops until the task itself is cancelled."""
        fake_ua = types.ModuleType("asyncua.ua")
        fake_ua.AttributeId = SimpleNamespace(Description=7)
        fake_ua.LocalizedText = lambda text: text
        fake = types.ModuleType("asyncua")
        fake.ua = fake_ua

        class _FakeFolder:
            async def add_variable(self, nsidx: int, name: str, initial: float) -> _FakeVarNode:
                return _FakeVarNode()

        class _FakeServer:
            def __init__(self) -> None:
                self.nodes = SimpleNamespace(
                    objects=SimpleNamespace(
                        add_folder=AsyncMock(side_effect=lambda nsidx, name: _FakeFolder())
                    )
                )

            async def init(self) -> None:
                return None

            def set_endpoint(self, endpoint: str) -> None:
                return None

            def set_server_name(self, name: str) -> None:
                return None

            async def register_namespace(self, uri: str) -> int:
                return 4

            async def start(self) -> None:
                return None

            async def stop(self) -> None:
                return None

        fake.Server = _FakeServer
        monkeypatch.setitem(sys.modules, "asyncua", fake)
        monkeypatch.setitem(sys.modules, "asyncua.ua", fake_ua)

        adapter = self._adapter()
        adapter._provider = lambda: {}
        task = asyncio.create_task(adapter._serve())
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


# ===========================================================================
# 7. api/etap_draw.py
# ===========================================================================


TENANT_DRAW = "tenant-r16-draw"


@pytest.fixture
def draw_db() -> Any:
    """Sessionmaker bound to a fresh in-memory SQLite database (schema created)."""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from api.database import Base

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    maker = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _create() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_create())
    yield maker
    asyncio.run(engine.dispose())


@pytest.fixture
def draw_client(draw_db: Any, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    import api.feature_flags as ff
    from api.database import get_db
    from api.dependencies import get_current_user_from_header
    from api.etap_draw import router

    monkeypatch.setenv("ETAP_REST_ALLOWLIST", TENANT_DRAW)
    monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False, raising=False)
    monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {}, raising=False)
    monkeypatch.setattr(
        ff,
        "_load_flags",
        lambda: {"etap_rest_draw": {"enabled": True}},
        raising=False,
    )

    app = _build_app(router)
    user = _make_user("admin", tenant_id=TENANT_DRAW)
    _wire_auth(app, user)

    async def _override_db():
        async with draw_db() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    return TestClient(app)


class TestEtapDrawResolve:
    def test_resolve_reject_decision(
        self, draw_client: TestClient, draw_db: Any, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines 679-719/726-752: reject path — consume, decide, audit, commit."""
        import asyncio

        from api.approvals import PendingAction, _utc_now, compute_args_hash

        async def _seed() -> None:
            async with draw_db() as session:
                session.add(
                    PendingAction(
                        id="act-rej-1",
                        tenant_id=TENANT_DRAW,
                        session_id="etap_draw_act-rej-1",
                        tool="etap_draw",
                        args_hash=compute_args_hash({"project_id": "PROJ_1"}),
                        risk_class="high",
                        status="pending",
                        expires_at=_utc_now() + timedelta(seconds=600),
                        created_at=_utc_now(),
                        requested_by_user_id="user-maker-1",
                        requested_by_role="engineer",
                        args={"project_id": "PROJ_1"},
                    )
                )
                await session.commit()

        asyncio.run(_seed())
        # P1-K follow-up: E2E CI sets REDIS_URL — this test targets the
        # DB-only consumption fallback (Redis store has separate contract
        # tests); a DB-only-seeded action is unconsumable via the Redis store
        # (pre-existing E2E failure, verified identical on main 528682b8).
        monkeypatch.setattr("api.etap_draw._get_configured_approval_store", lambda: None)

        resp = draw_client.post(
            "/api/v1/etap/draw/act-rej-1/resolve", json={"decision": "reject"}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert body["status"] == "rejected"

    def test_resolve_already_resolved(
        self, draw_client: TestClient, draw_db: Any
    ):
        """Lines 412/685-687: non-pending action short-circuits."""
        import asyncio

        from api.approvals import PendingAction, _utc_now, compute_args_hash

        async def _seed() -> None:
            async with draw_db() as session:
                session.add(
                    PendingAction(
                        id="act-done-1",
                        tenant_id=TENANT_DRAW,
                        session_id="etap_draw_act-done-1",
                        tool="etap_draw",
                        args_hash=compute_args_hash({}),
                        risk_class="high",
                        status="completed",
                        expires_at=_utc_now() + timedelta(seconds=600),
                        created_at=_utc_now(),
                        requested_by_user_id="user-maker-1",
                        requested_by_role="engineer",
                        args={},
                    )
                )
                await session.commit()

        asyncio.run(_seed())
        resp = draw_client.post(
            "/api/v1/etap/draw/act-done-1/resolve", json={"decision": "approve"}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert body["error"]["code"] == "ALREADY_RESOLVED"

    def test_resolve_maker_checker_violation(
        self, draw_client: TestClient, draw_db: Any
    ):
        """Lines 414-431: approving your own request is a 403."""
        import asyncio

        from api.approvals import PendingAction, _utc_now, compute_args_hash

        admin_user_id = "user-r16-admin"

        async def _seed() -> None:
            async with draw_db() as session:
                session.add(
                    PendingAction(
                        id="act-self-1",
                        tenant_id=TENANT_DRAW,
                        session_id="etap_draw_act-self-1",
                        tool="etap_draw",
                        args_hash=compute_args_hash({}),
                        risk_class="high",
                        status="pending",
                        expires_at=_utc_now() + timedelta(seconds=600),
                        created_at=_utc_now(),
                        requested_by_user_id=admin_user_id,
                        requested_by_role="admin",
                        args={},
                    )
                )
                await session.commit()

        asyncio.run(_seed())
        resp = draw_client.post(
            "/api/v1/etap/draw/act-self-1/resolve", json={"decision": "approve"}
        )
        assert resp.status_code == 403
        assert resp.json()["detail"]["code"] == "MAKER_CHECKER_VIOLATION"

    def test_resolve_approve_full_network_without_chunks(
        self, draw_client: TestClient, draw_db: Any, monkeypatch: pytest.MonkeyPatch
    ):
        """Line 751: full_network branch is entered (invalid plan -> 422)."""
        import asyncio

        from api.approvals import PendingAction, _utc_now, compute_args_hash

        async def _seed() -> None:
            async with draw_db() as session:
                session.add(
                    PendingAction(
                        id="act-full-1",
                        tenant_id=TENANT_DRAW,
                        session_id="etap_draw_act-full-1",
                        tool="etap_draw",
                        args_hash=compute_args_hash(
                            {"project_id": "PROJ_NEW", "plan_kind": "full_network"}
                        ),
                        risk_class="high",
                        status="pending",
                        expires_at=_utc_now() + timedelta(seconds=600),
                        created_at=_utc_now(),
                        requested_by_user_id="user-maker-1",
                        requested_by_role="engineer",
                        args={"project_id": "PROJ_NEW", "plan_kind": "full_network"},
                    )
                )
                await session.commit()

        asyncio.run(_seed())
        monkeypatch.setattr("api.etap_draw._get_configured_approval_store", lambda: None)
        resp = draw_client.post(
            "/api/v1/etap/draw/act-full-1/resolve", json={"decision": "approve"}
        )
        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "INVALID_PLAN"

    def test_resolve_replay_hit_returns_stored_response(
        self, draw_client: TestClient, draw_db: Any, monkeypatch: pytest.MonkeyPatch
    ):
        """Lines 682-683: Idempotency-Key replay returns the stored response."""
        import asyncio

        from api.approvals import IdempotencyKey, PendingAction, _utc_now, compute_args_hash

        async def _seed() -> None:
            async with draw_db() as session:
                session.add(
                    PendingAction(
                        id="act-replay-1",
                        tenant_id=TENANT_DRAW,
                        session_id="etap_draw_act-replay-1",
                        tool="etap_draw",
                        args_hash=compute_args_hash({}),
                        risk_class="high",
                        status="pending",
                        expires_at=_utc_now() + timedelta(seconds=600),
                        created_at=_utc_now(),
                        requested_by_user_id="user-maker-1",
                        requested_by_role="engineer",
                        args={},
                    )
                )
                session.add(
                    IdempotencyKey(
                        key="idem-key-r16",
                        endpoint="POST /api/v1/etap/draw/act-replay-1/resolve",
                        tenant_id=TENANT_DRAW,
                        response_data={"success": True, "replayed": True},
                        expires_at=_utc_now() + timedelta(seconds=600),
                    )
                )
                await session.commit()

        asyncio.run(_seed())
        resp = draw_client.post(
            "/api/v1/etap/draw/act-replay-1/resolve",
            json={"decision": "approve"},
            headers={"Idempotency-Key": "idem-key-r16"},
        )
        assert resp.status_code == 200
        assert resp.json().get("replayed") is True

class TestAiMlRoutes:
    @pytest.fixture
    def aiml_app(self, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
        from api.ai_ml import router

        monkeypatch.setenv("INTERNAL_SERVICE_KEY", "internal-r16-key")
        app = _build_app(router)
        _wire_auth(app, _make_user("engineer"))
        return app

    def _internal_headers(self) -> dict[str, str]:
        return {"x-internal-service-key": "internal-r16-key"}

    def test_predict_fault_reaches_cap_check(self, aiml_app: FastAPI):
        """Line 355: valid request passes the oversized cap guard."""
        with TestClient(aiml_app) as client:
            resp = client.post(
                "/api/v1/predict/fault",
                json={"features": [[0.1, 0.2, 0.3]]},
                headers=self._internal_headers(),
            )
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    def test_train_fault_predictor_with_tiny_dataset(self, aiml_app: FastAPI):
        """Lines 412-413: caps run before training."""
        feats = [[i % 3, i % 2, (i * 7) % 5] for i in range(12)]
        labels = [i % 2 for i in range(12)]
        with TestClient(aiml_app) as client:
            resp = client.post(
                "/api/v1/predict/fault/train",
                json={"features": feats, "labels": labels, "use_xgboost": False},
                headers=self._internal_headers(),
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "feature_importance" in body["data"]

    def test_rag_query_request_validation(self, aiml_app: FastAPI):
        """Lines 590-599: query/top_k validation."""
        with TestClient(aiml_app) as client:
            long_query = "x" * 10001
            r1 = client.post("/api/v1/rag/query", json={"query": long_query})
            assert r1.status_code == 400
            assert "at most" in r1.json()["detail"]

            r2 = client.post("/api/v1/rag/query", json={"query": "ok", "top_k": 0})
            assert r2.status_code == 400
            assert "top_k must be an integer between" in r2.json()["detail"]

