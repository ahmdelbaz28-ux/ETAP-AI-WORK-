"""Tests for A-04: Streaming token usage capture (OpenAI/Anthropic/Gemini) and flag defaults."""

from __future__ import annotations

import json
import time

import httpx
import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

import api.chat_stream as chat_stream
from api.dependencies import JWT_ALGORITHM, JWT_SECRET_KEY
from api.token_budget import budget_manager


def _auth_headers(user_id: str = "test-user-id") -> dict[str, str]:
    now = time.time()
    token = pyjwt.encode(
        {"sub": user_id, "type": "access", "iat": int(now), "exp": int(now + 600)},
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    from api.csrf import generate_csrf_token

    return {
        "Authorization": f"Bearer {token}",
        "X-CSRF-Token": generate_csrf_token(),
    }


def _parse_done(raw_text: str) -> dict:
    cur_event = ""
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:") and cur_event == "done":
            return json.loads(line.split(":", 1)[1].strip())
    raise AssertionError("done event not found in SSE stream")


@pytest.fixture(autouse=True)
def _clean_limits(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ENGINEERING_SERVICE_CACHE_DISABLED", "true")
    monkeypatch.setenv("REDIS_SOCKET_CONNECT_TIMEOUT", "0.2")
    monkeypatch.setenv("REDIS_SOCKET_TIMEOUT", "0.2")
    chat_stream.reset_chat_rate_limiter()
    yield
    chat_stream.reset_chat_rate_limiter()


@pytest.fixture(scope="module")
def client():
    from api.routes import app

    with TestClient(app) as c:
        yield c


def test_openai_stream_captures_usage_and_records_budget(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-a04-openai-test-123456")
    captured_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(json.loads(request.content.decode("utf-8")))
        sse = (
            b'data: {"choices":[{"delta":{"content":"Bus 1 voltage"}}]}\n\n'
            b'data: {"choices":[],"usage":{"prompt_tokens":19,"completion_tokens":8,"total_tokens":27}}\n\n'
            b"data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    sid = f"sess-a04-openai-{int(time.time() * 1000)}"
    resp = client.post(
        "/api/v1/chat/stream",
        headers=_auth_headers(),
        json={"session_id": sid, "provider": "openai", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 200
    assert captured_bodies[0]["stream_options"] == {"include_usage": True}

    done = _parse_done(resp.text)
    assert done["usage"] == {"prompt_tokens": 19, "completion_tokens": 8, "total_tokens": 27}
    summary = budget_manager.get_session_summary(sid)
    assert summary["total_used"] == 27
    assert summary["agents"]["etap_engineer_agent"]["used"] == 27


def test_anthropic_stream_captures_message_start_and_delta_usage(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-a04-test-123456")

    def handler(request: httpx.Request) -> httpx.Response:
        sse = (
            b'data: {"type":"message_start","message":{"usage":{"input_tokens":42}}}\n\n'
            b'data: {"type":"content_block_delta","delta":{"text":"Short circuit ok"}}\n\n'
            b'data: {"type":"message_delta","usage":{"output_tokens":13}}\n\n'
            b'data: {"type":"message_stop"}\n\n'
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    sid = f"sess-a04-ant-{int(time.time() * 1000)}"
    resp = client.post(
        "/api/v1/chat/stream",
        headers=_auth_headers(),
        json={"session_id": sid, "provider": "anthropic", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 200
    done = _parse_done(resp.text)
    assert done["usage"] == {"prompt_tokens": 42, "completion_tokens": 13, "total_tokens": 55}
    assert budget_manager.get_session_summary(sid)["total_used"] == 55


def test_gemini_stream_captures_usage_metadata(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaA04TestGeminiKey12345678")

    def handler(request: httpx.Request) -> httpx.Response:
        sse = (
            b'data: {"candidates":[{"content":{"parts":[{"text":"Arc flash safe"}]}}],'
            b'"usageMetadata":{"promptTokenCount":30,"candidatesTokenCount":12,"totalTokenCount":42}}\n\n'
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    sid = f"sess-a04-gem-{int(time.time() * 1000)}"
    resp = client.post(
        "/api/v1/chat/stream",
        headers=_auth_headers(),
        json={"session_id": sid, "provider": "gemini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 200
    done = _parse_done(resp.text)
    assert done["usage"] == {"prompt_tokens": 30, "completion_tokens": 12, "total_tokens": 42}
    assert budget_manager.get_session_summary(sid)["total_used"] == 42


def test_missing_upstream_usage_fails_open_without_fabricating_counts(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-a04-no-usage-test-123")

    def handler(request: httpx.Request) -> httpx.Response:
        sse = (
            b'data: {"choices":[{"delta":{"content":"No usage chunk"}}]}\n\n'
            b"data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=sse)

    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    sid = f"sess-a04-omit-{int(time.time() * 1000)}"
    resp = client.post(
        "/api/v1/chat/stream",
        headers=_auth_headers(),
        json={"session_id": sid, "provider": "openai", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 200
    done = _parse_done(resp.text)
    assert "usage" not in done
    assert budget_manager.get_session_summary(sid)["total_used"] == 0


def test_chat_rollout_feature_flags_remain_fail_closed_by_default():
    from api.feature_flags import DEFAULT_FEATURE_FLAGS

    for key in (
        "chat_system_prompt",
        "chat_history_prune",
        "chat_structured",
        "langfuse_output_capture",
    ):
        assert DEFAULT_FEATURE_FLAGS[key]["enabled"] is False
        assert DEFAULT_FEATURE_FLAGS[key]["rollout_percentage"] == 0
