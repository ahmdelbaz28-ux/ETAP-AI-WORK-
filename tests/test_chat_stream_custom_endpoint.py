"""
tests/test_chat_stream_custom_endpoint.py — generic custom endpoints in chat.

The provider policy declares two GENERIC providers whose endpoint and model are
supplied by the user:

  * ``openai-compatible``    (api_type ``openai``)
  * ``anthropic-compatible`` (api_type ``anthropic``)

This suite proves they work end-to-end through ``POST /api/v1/chat/stream``:

  * the provider id is accepted by the request schema (and unknown ids are not),
  * the credential + base URL + model come from the ENCRYPTED key store,
  * the upstream adapter is selected by WIRE TYPE, not by the provider id,
  * the policy model cascade never leaks a foreign model into a custom endpoint,
  * the per-request ``max_tokens`` / ``stop`` limits reach the upstream body,
  * an incompletely configured custom endpoint fails honestly (503).
"""

from __future__ import annotations

import json
import time

import httpx
import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

import api.chat_stream as chat_stream
from api.dependencies import JWT_ALGORITHM, JWT_SECRET_KEY
from services.api_key_store import APIKeyConfig

OPENAI_COMPATIBLE = "openai-compatible"
ANTHROPIC_COMPATIBLE = "anthropic-compatible"


def _auth(user_id: str = "test-user-id") -> dict:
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


def _payload(**overrides) -> dict:
    body = {
        "session_id": "sess-custom-endpoint",
        "messages": [{"role": "user", "content": "hello"}],
    }
    body.update(overrides)
    return body


@pytest.fixture(scope="module")
def client():
    from api.routes import app

    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _clean_rate():
    chat_stream.reset_chat_rate_limiter()
    yield
    chat_stream.reset_chat_rate_limiter()


@pytest.fixture(autouse=True)
def _no_server_env_keys(monkeypatch):
    for env_name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "OPENAI_COMPATIBLE_API_KEY",
        "ANTHROPIC_COMPATIBLE_API_KEY",
    ):
        monkeypatch.delenv(env_name, raising=False)


@pytest.fixture
def stored_keys(monkeypatch):
    """Replace the encrypted store lookup with an in-memory table."""
    from services.api_key_store import api_key_store

    table: dict[str, APIKeyConfig] = {}

    def _get_key(provider: str, **_kwargs) -> APIKeyConfig | None:
        return table.get(provider)

    monkeypatch.setattr(api_key_store, "get_key", _get_key)
    return table


def _store(
    table: dict[str, APIKeyConfig],
    provider: str,
    *,
    base_url: str,
    model: str | None,
    api_key: str = "sk-custom-endpoint-secret",
    is_active: bool = True,
) -> None:
    table[provider] = APIKeyConfig(
        provider=provider,
        api_key=api_key,
        base_url=base_url,
        model_name=model,
        is_active=is_active,
    )


def _capturing_client(captured: list[httpx.Request], sse_body: str):
    def _handler(request: httpx.Request):
        captured.append(request)
        return httpx.Response(
            200,
            text=sse_body,
            headers={"Content-Type": "text/event-stream"},
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(_handler))


OPENAI_SSE = (
    'data: {"choices":[{"delta":{"content":"custom"}}]}\n\n'
    "data: [DONE]\n\n"
)
ANTHROPIC_SSE = (
    'data: {"type":"content_block_delta","delta":{"text":"custom"}}\n\n'
    'data: {"type":"message_stop"}\n\n'
)


# ─── Schema ────────────────────────────────────────────────────────────────


def test_custom_provider_id_is_accepted_by_the_schema():
    request = chat_stream.ChatStreamRequest(**_payload(provider=OPENAI_COMPATIBLE))
    assert request.provider == OPENAI_COMPATIBLE


def test_unknown_provider_id_is_rejected():
    with pytest.raises(Exception):
        chat_stream.ChatStreamRequest(**_payload(provider="definitely-not-a-provider"))


def test_request_limits_are_accepted():
    request = chat_stream.ChatStreamRequest(
        **_payload(provider=OPENAI_COMPATIBLE, max_tokens=1234, stop=["END"])
    )
    assert request.max_tokens == 1234
    assert request.stop == ["END"]


# ─── Resolution ────────────────────────────────────────────────────────────


def test_resolution_uses_the_stored_custom_endpoint(stored_keys):
    _store(
        stored_keys,
        OPENAI_COMPATIBLE,
        base_url="https://api.example.com/v1",
        model="my-model-v1",
    )

    cfg = chat_stream.resolve_provider_config(OPENAI_COMPATIBLE, None)

    assert cfg.id == OPENAI_COMPATIBLE
    assert cfg.api_type == "openai"
    assert cfg.base_url == "https://api.example.com/v1"
    assert cfg.model == "my-model-v1"
    assert cfg.api_key == "sk-custom-endpoint-secret"


def test_resolution_reports_a_missing_model(stored_keys):
    _store(
        stored_keys,
        OPENAI_COMPATIBLE,
        base_url="https://api.example.com/v1",
        model=None,
    )

    with pytest.raises(Exception) as excinfo:
        chat_stream.resolve_provider_config(OPENAI_COMPATIBLE, None)

    msg = str(getattr(excinfo.value, "detail", "") or excinfo.value).lower()
    assert "model" in msg


def test_resolution_ignores_a_deactivated_key(stored_keys):
    _store(
        stored_keys,
        OPENAI_COMPATIBLE,
        base_url="https://api.example.com/v1",
        model="my-model-v1",
        is_active=False,
    )

    with pytest.raises(Exception) as excinfo:
        chat_stream.resolve_provider_config(OPENAI_COMPATIBLE, None)

    msg = str(getattr(excinfo.value, "detail", "") or excinfo.value).lower()
    assert "deactivated" in msg


# ─── Streaming ─────────────────────────────────────────────────────────────


def test_openai_compatible_stream_uses_the_stored_endpoint(
    client,
    monkeypatch,
    stored_keys,
):
    captured: list[httpx.Request] = []
    _store(
        stored_keys,
        OPENAI_COMPATIBLE,
        base_url="https://api.example.com/v1",
        model="my-model-v1",
    )
    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: _capturing_client(captured, OPENAI_SSE),
    )

    resp = client.post(
        "/api/v1/chat/stream",
        json=_payload(provider=OPENAI_COMPATIBLE),
        headers=_auth(),
    )

    assert resp.status_code == 200
    assert "event: token" in resp.text
    assert '"provider": "openai-compatible"' in resp.text

    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == "https://api.example.com/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-custom-endpoint-secret"
    body = json.loads(request.content.decode("utf-8"))
    assert body["model"] == "my-model-v1"


def test_anthropic_compatible_stream_uses_the_messages_endpoint(
    client,
    monkeypatch,
    stored_keys,
):
    captured: list[httpx.Request] = []
    _store(
        stored_keys,
        ANTHROPIC_COMPATIBLE,
        base_url="https://anthropic.example.com/v1",
        model="my-claude-model",
        api_key="sk-anthropic-compatible-secret",
    )
    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: _capturing_client(captured, ANTHROPIC_SSE),
    )

    resp = client.post(
        "/api/v1/chat/stream",
        json=_payload(provider=ANTHROPIC_COMPATIBLE),
        headers=_auth(),
    )

    assert resp.status_code == 200
    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == "https://anthropic.example.com/v1/messages"
    assert request.headers["x-api-key"] == "sk-anthropic-compatible-secret"
    assert request.headers["anthropic-version"] == "2023-06-01"
    body = json.loads(request.content.decode("utf-8"))
    assert body["model"] == "my-claude-model"


def test_policy_cascade_never_overrides_a_custom_endpoint_model(
    client,
    monkeypatch,
    stored_keys,
):
    captured: list[httpx.Request] = []
    _store(
        stored_keys,
        OPENAI_COMPATIBLE,
        base_url="https://api.example.com/v1",
        model="my-model-v1",
    )
    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: _capturing_client(captured, OPENAI_SSE),
    )

    resp = client.post(
        "/api/v1/chat/stream",
        json=_payload(provider=OPENAI_COMPATIBLE),
        headers=_auth(),
    )

    assert resp.status_code == 200
    body = json.loads(captured[0].content.decode("utf-8"))
    assert body["model"] == "my-model-v1"


def test_request_limits_reach_the_upstream_body(
    client,
    monkeypatch,
    stored_keys,
):
    captured: list[httpx.Request] = []
    _store(
        stored_keys,
        OPENAI_COMPATIBLE,
        base_url="https://api.example.com/v1",
        model="my-model-v1",
    )
    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: _capturing_client(captured, OPENAI_SSE),
    )

    resp = client.post(
        "/api/v1/chat/stream",
        json=_payload(provider=OPENAI_COMPATIBLE, max_tokens=321, stop=["STOP"]),
        headers=_auth(),
    )

    assert resp.status_code == 200
    body = json.loads(captured[0].content.decode("utf-8"))
    assert body["max_tokens"] == 321
    assert body["stop"] == ["STOP"]


def test_incompletely_configured_custom_endpoint_is_rejected(client, stored_keys):
    _store(
        stored_keys,
        OPENAI_COMPATIBLE,
        base_url="https://api.example.com/v1",
        model=None,
    )

    resp = client.post(
        "/api/v1/chat/stream",
        json=_payload(provider=OPENAI_COMPATIBLE),
        headers=_auth(),
    )

    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "PROVIDER_NOT_CONFIGURED"


def test_unknown_provider_is_rejected_by_the_endpoint(client):
    resp = client.post(
        "/api/v1/chat/stream",
        json=_payload(provider="definitely-not-a-provider"),
        headers=_auth(),
    )
    assert resp.status_code == 422
