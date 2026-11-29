"""Chaos tests for A-03: Chat stream bounded retry, opt-in failover, and secret sanitization."""

from __future__ import annotations

import json
import time

import httpx
import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

import api.chat_stream as chat_stream
from api.dependencies import JWT_ALGORITHM, JWT_SECRET_KEY


def _auth_headers(user_id: str = "test-user-id", extra: dict[str, str] | None = None) -> dict[str, str]:
    now = time.time()
    token = pyjwt.encode(
        {"sub": user_id, "type": "access", "iat": int(now), "exp": int(now + 600)},
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    from api.csrf import generate_csrf_token

    headers = {
        "Authorization": f"Bearer {token}",
        "X-CSRF-Token": generate_csrf_token(),
    }
    if extra:
        headers.update(extra)
    return headers


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = ""
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            raw = line.split(":", 1)[1].strip()
            try:
                data = json.loads(raw)
            except ValueError:
                data = {"raw": raw}
            events.append((cur_event or "message", data))
            cur_event = ""
    return events


@pytest.fixture(autouse=True)
def _fast_retry_schedule(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ENGINEERING_SERVICE_CACHE_DISABLED", "true")
    monkeypatch.setenv("REDIS_SOCKET_CONNECT_TIMEOUT", "0.2")
    monkeypatch.setenv("REDIS_SOCKET_TIMEOUT", "0.2")
    monkeypatch.setattr(chat_stream, "_RETRY_BACKOFF_SECONDS", (0.0, 0.0))
    chat_stream.reset_chat_rate_limiter()
    yield
    chat_stream.reset_chat_rate_limiter()


@pytest.fixture(scope="module")
def client():
    from api.routes import app

    with TestClient(app) as c:
        yield c


def test_transient_503_and_429_recover_via_bounded_retry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """503 + 429 on first two attempts recover seamlessly on attempt 3 with zero error events."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-a03-primary-secret-123456")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CHAT_FAILOVER", raising=False)

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, text="service unavailable")
        if calls == 2:
            return httpx.Response(429, text="rate limit exceeded")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"choices":[{"delta":{"content":"Recovered"}}]}\n\n'
                b'data: {"choices":[{"delta":{"content":" cleanly"}}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    resp = client.post(
        "/api/v1/chat/stream",
        headers=_auth_headers(),
        json={
            "session_id": "sess-a03-retry",
            "provider": "openai",
            "messages": [{"role": "user", "content": "check retries"}],
        },
    )
    assert resp.status_code == 200
    assert calls == 3
    events = _parse_sse(resp.text)
    tokens = [d["delta"] for e, d in events if e == "token"]
    assert "".join(tokens) == "Recovered cleanly"
    assert not any(e == "error" for e, _ in events)
    done_ev = next(d for e, d in events if e == "done")
    assert done_ev["provider"] == "openai"


def test_timeout_retries_and_succeeds_or_emits_timeout_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """TimeoutException retries up to MAX_STREAM_RETRIES; emits sanitized UPSTREAM_TIMEOUT when exhausted."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-a03-timeout-secret-999999")
    monkeypatch.delenv("CHAT_FAILOVER", raising=False)

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("upstream stalled")

    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    resp = client.post(
        "/api/v1/chat/stream",
        headers=_auth_headers(),
        json={
            "session_id": "sess-a03-timeout",
            "provider": "openai",
            "messages": [{"role": "user", "content": "timeout check"}],
        },
    )
    assert resp.status_code == 200
    assert calls == chat_stream.MAX_STREAM_RETRIES + 1  # 3 total attempts
    events = _parse_sse(resp.text)
    err_ev = next(d for e, d in events if e == "error")
    assert err_ev["code"] == "UPSTREAM_TIMEOUT"
    assert "sk-a03-timeout-secret" not in resp.text


def test_non_retryable_401_fails_fast_and_redacts_secrets(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """401/400/403 must never retry or failover; secrets in body + URLs are redacted."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-a03-secret-openai-888888")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-a03-backup-777777")
    monkeypatch.setenv("CHAT_FAILOVER", "1")

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            401,
            text=(
                "Invalid Authorization: Bearer supersecrettoken12345 "
                "using key sk-a03-secret-openai-888888 and AIzaSyD1234567890AbCdEfGh "
                "at https://example.test/v1?key=rawquerykey999"
            ),
        )

    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    resp = client.post(
        "/api/v1/chat/stream",
        headers=_auth_headers(),
        json={
            "session_id": "sess-a03-401",
            "provider": "openai",
            "messages": [{"role": "user", "content": "bad auth"}],
        },
    )
    assert resp.status_code == 200
    assert len(calls) == 1  # NO retry and NO failover on 401
    events = _parse_sse(resp.text)
    assert not any(e == "provider_switched" for e, _ in events)
    err_ev = next(d for e, d in events if e == "error")
    assert err_ev["code"] == "UPSTREAM_ERROR"
    detail = err_ev["detail"]
    for leaked in (
        "sk-a03-secret-openai-888888",
        "supersecrettoken12345",
        "AIzaSyD1234567890AbCdEfGh",
        "rawquerykey999",
    ):
        assert leaked not in detail
    assert "[REDACTED]" in detail


def test_opt_in_failover_switches_provider_and_emits_event(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """When CHAT_FAILOVER=1 and primary exhausts 502 retries, stream switches to secondary env provider."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-a03-down-openai-111111")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-a03-live-222222")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("CHAT_FAILOVER", "1")

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if "openai.com" in str(request.url) or "chat/completions" in str(request.url):
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"type":"content_block_delta","delta":{"text":"Failover OK"}}\n\n'
                b'data: {"type":"message_stop"}\n\n'
            ),
        )

    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    resp = client.post(
        "/api/v1/chat/stream",
        headers=_auth_headers(),
        json={
            "session_id": "sess-a03-failover",
            "provider": "openai",
            "messages": [{"role": "user", "content": "trigger failover"}],
        },
    )
    assert resp.status_code == 200
    assert len(seen_urls) == 4  # 3 attempts on openai + 1 success on anthropic
    events = _parse_sse(resp.text)
    switch_ev = next(d for e, d in events if e == "provider_switched")
    assert switch_ev["from"] == "openai"
    assert switch_ev["to"] == "anthropic"
    assert switch_ev["reason"] == "http_502"
    tokens = [d["delta"] for e, d in events if e == "token"]
    assert "".join(tokens) == "Failover OK"
    done_ev = next(d for e, d in events if e == "done")
    assert done_ev["provider"] == "anthropic"


def test_byok_key_never_fails_over_even_when_flag_enabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """Rule G7: client BYOK credentials must never failover or leak across providers."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-server-only-333333")
    monkeypatch.setenv("CHAT_FAILOVER", "1")

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(503, text="openai byok temporarily unavailable")

    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    resp = client.post(
        "/api/v1/chat/stream",
        headers=_auth_headers(extra={"X-User-LLM-Key": "sk-user-byok-secret-555555"}),
        json={
            "session_id": "sess-a03-byok-iso",
            "provider": "openai",
            "messages": [{"role": "user", "content": "byok must isolate"}],
        },
    )
    assert resp.status_code == 200
    assert len(seen_urls) == 3  # retried openai only, NEVER crossed to anthropic
    assert all("chat/completions" in u for u in seen_urls)
    events = _parse_sse(resp.text)
    assert not any(e == "provider_switched" for e, _ in events)
    err_ev = next(d for e, d in events if e == "error")
    assert err_ev["code"] == "UPSTREAM_ERROR"
    assert "sk-user-byok-secret" not in resp.text


@pytest.mark.asyncio
async def test_partial_stream_failure_never_replays_tokens(monkeypatch: pytest.MonkeyPatch):
    """If an error occurs AFTER tokens already started streaming, do not retry or replay."""
    messages = [chat_stream.ChatMessageIn(role="user", content="stream mid failure")]
    cfg = chat_stream.ProviderConfig(
        id="openai",
        model="gpt-4o",
        api_key="sk-mid-fail-test-1234",
        base_url="https://api.openai.com/v1",
    )
    alt = chat_stream.ProviderConfig(
        id="anthropic",
        model="claude-3-7-sonnet",
        api_key="sk-ant-alt-test-1234",
        base_url="https://api.anthropic.com/v1",
        api_type="anthropic",
    )

    calls = 0

    async def flaky_adapter(client, provider_cfg, body):
        nonlocal calls
        calls += 1
        yield "First chunk"
        raise chat_stream.UpstreamProviderError(503, "dropped mid stream")

    from unittest.mock import AsyncMock, patch

    with patch.dict("api.chat_stream._UPSTREAM_ADAPTERS", {"openai": flaky_adapter}):
        with patch("api.chat_stream._build_http_client") as mock_client:
            mock_client.return_value.__aenter__ = AsyncMock()
            mock_client.return_value.__aexit__ = AsyncMock(return_value=False)
            raw_events = [
                ev
                async for ev in chat_stream._chat_event_stream(
                    "sess-mid-fail",
                    messages,
                    cfg,
                    fallback_configs=[alt],
                )
            ]

    assert calls == 1
    parsed = _parse_sse("".join(raw_events))
    assert [d["delta"] for e, d in parsed if e == "token"] == ["First chunk"]
    assert not any(e == "provider_switched" for e, _ in parsed)
    err_ev = next(d for e, d in parsed if e == "error")
    assert err_ev["code"] == "UPSTREAM_ERROR"
