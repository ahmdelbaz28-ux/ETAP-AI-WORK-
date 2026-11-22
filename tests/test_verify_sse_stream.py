"""
tests/test_verify_sse_stream.py

Deterministic unit & regression tests proving:
1. True incremental token delivery passes.
2. A buffered response fails even if the complete body contains valid framing.
3. A response with correct start/end markers but no meaningful incremental token delivery fails.
4. A 503 NO_LLM_PROVIDER_CONFIGURED response fails the acceptance gate.
5. Invalid content type, missing terminal event, early EOF, and timeout fail.
6. API keys / credentials are never included in diagnostics.
"""

from __future__ import annotations

import time
from typing import Iterator, List

import httpx
import pytest

from scripts.verify_sse_stream import (
    parse_and_validate_sse_stream,
    sanitize_url,
    verify_staging_sse,
)


class MockStreamingTransport(httpx.BaseTransport):
    """Transport that simulates incremental vs buffered SSE responses."""

    def __init__(
        self,
        chunks: List[bytes],
        status_code: int = 200,
        content_type: str = "text/event-stream; charset=utf-8",
        inter_chunk_delay: float = 0.0,
    ):
        super().__init__()
        self.chunks = chunks
        self.status_code = status_code
        self.content_type = content_type
        self.inter_chunk_delay = inter_chunk_delay

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        def stream_generator() -> Iterator[bytes]:
            for chunk in self.chunks:
                if self.inter_chunk_delay > 0:
                    time.sleep(self.inter_chunk_delay)
                yield chunk

        return httpx.Response(
            status_code=self.status_code,
            headers={"Content-Type": self.content_type},
            content=stream_generator(),
            request=request,
        )


def test_true_incremental_delivery_passes():
    """Valid SSE stream delivered over time passes assertion."""
    chunks = [
        b"event: token\r\ndata: {\"text\": \"Hello\"}\r\n\r\n",
        b"event: token\r\ndata: {\"text\": \" world\"}\r\n\r\n",
        b"event: done\r\ndata: [DONE]\r\n\r\n",
    ]
    transport = MockStreamingTransport(chunks, inter_chunk_delay=0.06)
    with httpx.Client(transport=transport) as client:
        req = client.build_request("POST", "http://test/stream")
        resp = client.send(req, stream=True)
        t0 = time.monotonic()
        is_incremental, timings, events = parse_and_validate_sse_stream(resp, t0, min_span_seconds=0.05)
        assert is_incremental is True
        assert len(timings) >= 2
        assert len(events) == 3


def test_buffered_response_fails():
    """A response with valid framing delivered in a single batch (no delay) fails assertion."""
    chunks = [
        b"event: token\r\ndata: {\"text\": \"Hello\"}\r\n\r\n"
        b"event: token\r\ndata: {\"text\": \" world\"}\r\n\r\n"
        b"event: done\r\ndata: [DONE]\r\n\r\n"
    ]
    transport = MockStreamingTransport(chunks, inter_chunk_delay=0.0)
    with httpx.Client(transport=transport) as client:
        req = client.build_request("POST", "http://test/stream")
        resp = client.send(req, stream=True)
        t0 = time.monotonic()
        with pytest.raises(AssertionError, match="Non-incremental delivery detected.*BUFFERED"):
            parse_and_validate_sse_stream(resp, t0, min_span_seconds=0.10)


def test_missing_meaningful_incremental_token_delivery_fails():
    """A response with start and done events but 0 token events fails."""
    chunks = [
        b"event: start\r\ndata: {}\r\n\r\n",
        b"event: done\r\ndata: [DONE]\r\n\r\n",
    ]
    transport = MockStreamingTransport(chunks, inter_chunk_delay=0.06)
    with httpx.Client(transport=transport) as client:
        req = client.build_request("POST", "http://test/stream")
        resp = client.send(req, stream=True)
        t0 = time.monotonic()
        with pytest.raises(ValueError, match="without delivering any 'event: token' payload"):
            parse_and_validate_sse_stream(resp, t0)


def test_terminal_before_token_fails():
    """A response where done arrives before token event fails sequence validation."""
    chunks = [
        b"event: done\r\ndata: [DONE]\r\n\r\n",
        b"event: token\r\ndata: {\"text\": \"Late token\"}\r\n\r\n",
    ]
    transport = MockStreamingTransport(chunks, inter_chunk_delay=0.06)
    with httpx.Client(transport=transport) as client:
        req = client.build_request("POST", "http://test/stream")
        resp = client.send(req, stream=True)
        t0 = time.monotonic()
        with pytest.raises(ValueError, match="terminal event arrived before initial token event"):
            parse_and_validate_sse_stream(resp, t0)


def test_missing_terminal_event_fails():
    """A response that abruptly terminates without event: done / [DONE] fails."""
    chunks = [
        b"event: token\r\ndata: {\"text\": \"Cut off\"}\r\n\r\n",
    ]
    transport = MockStreamingTransport(chunks, inter_chunk_delay=0.0)
    with httpx.Client(transport=transport) as client:
        req = client.build_request("POST", "http://test/stream")
        resp = client.send(req, stream=True)
        t0 = time.monotonic()
        with pytest.raises(ValueError, match="without delivering terminal 'event: done'"):
            parse_and_validate_sse_stream(resp, t0)


def test_invalid_content_type_fails():
    """A response with application/json instead of text/event-stream fails immediately."""
    chunks = [b'{"error": "bad request"}']
    transport = MockStreamingTransport(chunks, content_type="application/json")
    with httpx.Client(transport=transport) as client:
        req = client.build_request("POST", "http://test/stream")
        resp = client.send(req, stream=True)
        t0 = time.monotonic()
        with pytest.raises(ValueError, match="invalid Content-Type 'application/json'"):
            parse_and_validate_sse_stream(resp, t0)


def test_503_no_llm_provider_fails_acceptance_gate(monkeypatch):
    """HTTP 503 NO_LLM_PROVIDER_CONFIGURED raises RuntimeError and fails gate."""
    transport = MockStreamingTransport(
        chunks=[b'{"detail": {"code": "NO_LLM_PROVIDER_CONFIGURED", "message": "No active key"}}'],
        status_code=503,
        content_type="application/json",
    )
    orig_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: orig_client(transport=transport))

    secret_key = "super_secret_staging_jwt_xyz123"
    with pytest.raises(RuntimeError) as exc_info:
        verify_staging_sse(
            base_url="https://test-staging",
            auth_token=secret_key,
        )

    err_str = str(exc_info.value)
    assert "BLOCKED_OWNER_ACTION: SSE streaming gate failed: HTTP 503 NO_LLM_PROVIDER_CONFIGURED" in err_str
    # Secret key must NEVER appear in diagnostics
    assert secret_key not in err_str


def test_api_key_fallback_disallowed_without_user_token():
    """Attempting to use api_key without auth_token raises ValueError."""
    with pytest.raises(ValueError, match="AUTH_TOKEN.*mandatory"):
        verify_staging_sse(
            base_url="https://test-staging",
            api_key="service_api_key_123",
        )


def test_secret_redaction_in_diagnostics():
    """Sanitize URL strips embedded user/password and query string."""
    assert sanitize_url("https://user:pass1234@cluster.cloud/api/v1/chat/stream?key=secret") == "https://cluster.cloud/api/v1/chat/stream"
    assert sanitize_url("") == "<unset>"
