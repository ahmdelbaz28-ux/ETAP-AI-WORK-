"""Tests for Stage 3 C-03 SSE heartbeat (`: ping\\n\\n`) keepalive wrapper and endpoint behavior."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.mark.asyncio
async def test_sse_heartbeat_emits_ping_during_slow_upstream_without_cancellation():
    """_with_sse_heartbeat emits `: ping\\n\\n` on idle waits and yields all real events cleanly."""
    from api.chat_stream import _with_sse_heartbeat

    cleanup_called = False

    async def _slow_stream():
        nonlocal cleanup_called
        try:
            yield 'event: workflow_step\ndata: {"step": 1}\n\n'
            await asyncio.sleep(0.18)
            yield 'event: token\ndata: {"delta": "hello"}\n\n'
            yield 'event: done\ndata: {"provider": "mock"}\n\n'
        finally:
            cleanup_called = True

    chunks: list[str] = []
    async for chunk in _with_sse_heartbeat(_slow_stream(), interval_seconds=0.05):
        chunks.append(chunk)

    pings = [c for c in chunks if c == ": ping\n\n"]
    real_events = [c for c in chunks if c != ": ping\n\n"]
    assert len(pings) >= 2
    assert real_events == [
        'event: workflow_step\ndata: {"step": 1}\n\n',
        'event: token\ndata: {"delta": "hello"}\n\n',
        'event: done\ndata: {"provider": "mock"}\n\n',
    ]
    assert cleanup_called is True


@pytest.mark.asyncio
async def test_sse_heartbeat_disabled_when_interval_zero():
    """Setting interval_seconds=0 (or SSE_HEARTBEAT_SECONDS=0) suppresses heartbeat frames."""
    from api.chat_stream import _with_sse_heartbeat

    async def _slow_stream():
        await asyncio.sleep(0.06)
        yield 'event: done\ndata: {"ok": true}\n\n'

    chunks = [c async for c in _with_sse_heartbeat(_slow_stream(), interval_seconds=0.0)]
    assert chunks == ['event: done\ndata: {"ok": true}\n\n']


@pytest.mark.asyncio
async def test_sse_heartbeat_preserves_contextvars_across_yields():
    """ContextVars set before yielding must reset cleanly in the same Context after heartbeat pauses."""
    import contextvars

    from api.chat_stream import _with_sse_heartbeat

    cv: contextvars.ContextVar[str] = contextvars.ContextVar("c03_cv", default="unset")

    async def _ctx_stream():
        tok = cv.set("active")
        try:
            yield 'event: token\ndata: {"delta": "1"}\n\n'
            await asyncio.sleep(0.08)
            assert cv.get() == "active"
            yield 'event: token\ndata: {"delta": "2"}\n\n'
        finally:
            cv.reset(tok)

    chunks = [c async for c in _with_sse_heartbeat(_ctx_stream(), interval_seconds=0.03)]
    assert ": ping\n\n" in chunks
    assert 'event: token\ndata: {"delta": "1"}\n\n' in chunks
    assert 'event: token\ndata: {"delta": "2"}\n\n' in chunks
    assert cv.get() == "unset"


def _build_heartbeat_test_app(user_id: str, username: str) -> FastAPI:
    from api.chat_stream import router
    from api.dependencies import CurrentUser, get_current_user_from_header

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
        user_id=user_id,
        username=username,
        email=f"{username}@example.com",
        role="engineer",
        tenant_id="default",
    )
    return app


def test_chat_stream_endpoint_emits_sse_heartbeat_and_keepalive_headers(monkeypatch):
    """POST /api/v1/chat/stream preserves SSE headers and streams `: ping\\n\\n` under slow upstream."""
    from api.chat_stream import ProviderConfig

    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "0.05")
    monkeypatch.setattr("engine.unified_chat_core.parse_chat_study_intent", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        "api.chat_stream.resolve_provider_config",
        lambda *_a, **_kw: ProviderConfig(
            id="mock",
            api_key="sk-test",
            base_url="http://localhost",
            model="mock",
            api_type="openai",
        ),
    )
    monkeypatch.setattr("api.chat_stream._resolve_failover_configs", lambda cfg, **_kw: [cfg])
    monkeypatch.setattr("api.chat_stream._env_provider_config", lambda *_a, **_kw: None)

    async def _slow_chat_stream(*_args, **_kwargs):
        await asyncio.sleep(0.14)
        yield 'event: token\ndata: {"delta": "OK"}\n\n'
        yield 'event: done\ndata: {"provider": "mock"}\n\n'

    monkeypatch.setattr("api.chat_stream._chat_event_stream", _slow_chat_stream)

    app = _build_heartbeat_test_app("u-c03", "c03-user")
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/chat/stream",
            json={
                "session_id": "s-c03-hb",
                "messages": [{"role": "user", "content": "Hello"}],
            },
        )
        assert res.status_code == 200
        assert res.headers.get("cache-control") == "no-cache"
        assert res.headers.get("x-accel-buffering") == "no"
        body = res.text
        assert ": ping\n\n" in body
        assert 'event: token\ndata: {"delta": "OK"}\n\n' in body
        assert 'event: done\ndata: {"provider": "mock"}\n\n' in body


def test_chat_stream_study_intent_endpoint_emits_sse_heartbeat(monkeypatch):
    """POST /api/v1/chat/stream also wraps study-intent DAG streams with `: ping\\n\\n` heartbeats."""
    monkeypatch.setenv("SSE_HEARTBEAT_SECONDS", "0.05")
    monkeypatch.setattr(
        "engine.unified_chat_core.parse_chat_study_intent",
        lambda *_a, **_kw: SimpleNamespace(study_type="load_flow", requires_approval=False),
    )

    async def _slow_study_stream(**_kwargs):
        await asyncio.sleep(0.14)
        yield 'event: done\ndata: {"provider": "unified_chat_core"}\n\n'

    monkeypatch.setattr("api.chat_stream._study_intent_event_stream", _slow_study_stream)

    app = _build_heartbeat_test_app("u-c03-study", "c03-study")
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/chat/stream",
            json={
                "session_id": "s-c03-study",
                "messages": [{"role": "user", "content": "Run load flow on IEEE 9 bus"}],
                "system_data": {"buses": [{"id": 1}]},
            },
        )
        assert res.status_code == 200
        assert ": ping\n\n" in res.text
        assert 'event: done\ndata: {"provider": "unified_chat_core"}\n\n' in res.text
