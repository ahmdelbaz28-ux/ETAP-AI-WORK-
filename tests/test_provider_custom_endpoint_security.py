"""
tests/test_provider_custom_endpoint_security.py — custom endpoints fail closed.

A user-supplied provider endpoint is fetched by the SERVER (key probe + chat
stream). Two guards are therefore mandatory:

  * a custom-endpoint provider MUST carry a base URL (otherwise the probe has
    nothing to call and the chat stream cannot run),
  * the base URL must not point at a host the server must never reach
    (loopback, link-local / cloud metadata, private networks) — unless the
    deployment explicitly opts in via ``PROVIDER_BASE_URL_ALLOW_PRIVATE``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from services.api_key_store import APIKeyStore, validate_provider_base_url
from services.provider_probe import probe_provider

OPENAI_COMPATIBLE = "openai-compatible"


@pytest.fixture(autouse=True)
def _encryption_env(monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", "a-stable-master-key")
    monkeypatch.delenv("PROVIDER_BASE_URL_ALLOW_PRIVATE", raising=False)
    yield


def _store(tmp_path: Path) -> APIKeyStore:
    return APIKeyStore(db_path=str(tmp_path / "keys.db"))


def test_custom_endpoint_requires_a_base_url(tmp_path):
    store = _store(tmp_path)

    with pytest.raises(ValueError) as excinfo:
        store.set_key(OPENAI_COMPATIBLE, "sk-secret")

    assert "base url" in str(excinfo.value).lower()


def test_custom_endpoint_accepts_a_public_base_url(tmp_path):
    store = _store(tmp_path)

    assert store.set_key(
        OPENAI_COMPATIBLE,
        "sk-secret",
        base_url="https://api.example.com/v1/",
        model_name="my-model",
    )

    stored = store.get_key(OPENAI_COMPATIBLE)
    assert stored is not None
    assert stored.base_url == "https://api.example.com/v1"
    assert stored.model_name == "my-model"


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1:11434/v1",
        "http://localhost:1234/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/v1",
        "http://192.168.1.10/v1",
        "file:///etc/passwd",
        "ftp://api.example.com/v1",
        "https://",
    ],
)
def test_blocked_endpoints_are_rejected(blocked_url):
    with pytest.raises(ValueError):
        validate_provider_base_url(blocked_url)


def test_private_networks_can_be_allowed_explicitly(monkeypatch):
    monkeypatch.setenv("PROVIDER_BASE_URL_ALLOW_PRIVATE", "true")
    assert validate_provider_base_url("http://10.0.0.5/v1") == "http://10.0.0.5/v1"


def test_store_rejects_a_blocked_endpoint(tmp_path):
    store = _store(tmp_path)

    with pytest.raises(ValueError):
        store.set_key(
            OPENAI_COMPATIBLE,
            "sk-secret",
            base_url="http://169.254.169.254/latest/meta-data",
        )


def test_probe_reports_a_blocked_endpoint_without_calling_it():
    class _Config:
        api_key = "sk-secret"
        base_url = "http://127.0.0.1:11434/v1"
        model_name = "my-model"
        provider = OPENAI_COMPATIBLE

    result = probe_provider(OPENAI_COMPATIBLE, _Config())

    assert result["success"] is False
    assert result["reason"] == "unsupported"
    assert "not allowed" in result["message"].lower()
