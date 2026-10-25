"""
tests/test_api_key_store_encryption.py — the key store must fail closed.

Defects this suite guards against (provider-subsystem repair, phase 4):

  * ``services/api_key_store.py`` used to generate a RANDOM in-memory Fernet
    key when ``API_KEY_ENCRYPTION_KEY`` was unset. Every stored key was then
    silently lost on the next restart.
  * When ``cryptography`` was not installed the store fell back to base64
    obfuscation — i.e. a secret stored in the clear.

The store must now REFUSE to persist a key in both cases, with a clear,
actionable message.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from services import api_key_store as store_module
from services.api_key_store import (
    APIKeyStore,
    KeyStorageNotConfiguredError,
)


@pytest.fixture(autouse=True)
def _clean_encryption_env(monkeypatch):
    """Every test starts without a master key unless it sets one."""
    monkeypatch.delenv("API_KEY_ENCRYPTION_KEY", raising=False)
    yield


def _store(tmp_path: Path) -> APIKeyStore:
    return APIKeyStore(db_path=str(tmp_path / "keys.db"))


def test_store_refuses_to_persist_without_a_master_key(tmp_path, monkeypatch):
    monkeypatch.delenv("API_KEY_ENCRYPTION_KEY", raising=False)
    store = _store(tmp_path)

    assert store._cipher is None, (
        "the store must not create an ephemeral cipher when no master key is configured"
    )

    with pytest.raises(KeyStorageNotConfiguredError) as excinfo:
        store.set_key("openai", "sk-should-not-be-stored")

    message = str(excinfo.value).lower()
    assert "not configured for encrypted key storage" in message
    assert "api_key_encryption_key" in message


def test_no_ciphertext_is_written_when_the_master_key_is_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("API_KEY_ENCRYPTION_KEY", raising=False)
    store = _store(tmp_path)

    with pytest.raises(KeyStorageNotConfiguredError):
        store.set_key("openai", "sk-should-not-be-stored")

    with sqlite3.connect(store.db_path) as conn:
        rows = conn.execute("SELECT provider, encrypted_key FROM api_keys").fetchall()
    assert rows == [], "a key was persisted even though the store was not configured"


def test_store_refuses_to_persist_without_cryptography(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", "a-master-key")
    monkeypatch.setattr(store_module, "CRYPTO_AVAILABLE", False)
    store = _store(tmp_path)

    assert store._cipher is None

    with pytest.raises(KeyStorageNotConfiguredError) as excinfo:
        store.set_key("openai", "sk-should-not-be-stored")

    assert "cryptography" in str(excinfo.value).lower()


def test_a_configured_master_key_encrypts_the_key_at_rest(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY_ENCRYPTION_KEY", "a-stable-master-key")
    store = _store(tmp_path)

    store.set_key("openai", "sk-plaintext-secret")

    with sqlite3.connect(store.db_path) as conn:
        rows = conn.execute("SELECT encrypted_key FROM api_keys").fetchall()
    assert rows
    assert "sk-plaintext-secret" not in rows[0][0], "the key was stored in plaintext"

    # ...and it round-trips
    config = store.get_key("openai")
    assert config is not None
    assert config.api_key == "sk-plaintext-secret"


def test_health_check_reports_the_misconfiguration(tmp_path, monkeypatch):
    monkeypatch.delenv("API_KEY_ENCRYPTION_KEY", raising=False)
    store = _store(tmp_path)

    health = store.health_check()
    assert health["encryption_active"] is False
    assert health["encryption_error"]
    assert "api_key_encryption_key" in health["encryption_error"].lower()
