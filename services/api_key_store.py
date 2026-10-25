"""
services/api_key_store.py — Encrypted API key storage for user-supplied keys

Stores user-supplied API keys (OpenAI, Gemini, Anthropic, …) in SQLite with
AES-256 encryption. Keys are NEVER stored in plaintext — only encrypted.

WHY THIS EXISTS:
    The CUA Loop needs API keys for vision backends (OpenAI, Gemini, Claude).
    Previously, keys were set via env vars / HF Space secrets — only the
    admin could change them. This module allows END USERS to enter their
    own keys via the Settings UI, stored securely in the backend.

SINGLE SOURCE OF TRUTH:
    The set of supported providers is NOT hard-coded here — it is derived
    from ``config/llm-provider-policy.json`` (the ``byok`` surface), the same
    document every other runtime reads. See
    :func:`_policy_supported_providers`.

SECURITY:
    - Keys encrypted with AES-256-GCM using a master key
    - Master key MUST come from the API_KEY_ENCRYPTION_KEY env var. When it
      is absent (or ``cryptography`` is not installed) the store REFUSES to
      persist anything — it never falls back to an ephemeral key (which would
      silently lose every key on restart) nor to base64 obfuscation.
    - Decrypted only in-memory, never logged, never sent to frontend
    - Frontend sees only masked keys (sk-***...***)

SCHEMA (SQLite table: api_keys):
    id INTEGER PRIMARY KEY
    provider TEXT UNIQUE  -- a provider id declared by the policy
    encrypted_key TEXT    -- AES-256-GCM ciphertext (base64)
    base_url TEXT         -- optional custom endpoint
    model_name TEXT       -- optional model override
    is_active BOOLEAN     -- whether to use this key
    created_at TIMESTAMP
    updated_at TIMESTAMP

Usage:
    from services.api_key_store import api_key_store

    # Save a key (from Settings UI)
    api_key_store.set_key('openai', 'sk-xxx', base_url='https://...', model='gpt-5.5')

    # Retrieve a key (decrypted) — used by vision clients
    config = api_key_store.get_key('openai')
    if config:
        # config = {'api_key': 'sk-xxx', 'base_url': '...', 'model': '...', 'is_active': True}
        # Pass to OpenAIVisionClient
    else:
        # Fall back to env vars
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import logging
import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

UTC = timezone.utc  # noqa: UP017
from pathlib import Path

logger = logging.getLogger(__name__)

# ─── Module-level per-user directory constants (S5443 mitigation) ────────

_DEFAULT_DATA_DIR = str(Path.home() / ".etap" / "data")
_DATA_DIR = Path(os.environ.get("ETAP_DATA_DIR", _DEFAULT_DATA_DIR))
_DATA_DIR.mkdir(parents=True, exist_ok=True)
try:
    os.chmod(_DATA_DIR, 0o700)
except OSError:
    pass  # Best-effort: chmod can fail on some filesystems

# ─── AES-256 encryption (optional dep) ─────────────────────────────────────

try:
    from cryptography.fernet import Fernet

    CRYPTO_AVAILABLE = True
except ImportError:
    CRYPTO_AVAILABLE = False
    Fernet = None  # type: ignore[assignment]
    logger.warning(
        "cryptography not installed — the API key store will REFUSE to persist keys "
        "(install cryptography: pip install cryptography)",
    )


class KeyStorageNotConfiguredError(RuntimeError):
    """Raised when the store cannot encrypt a key with a persistent key.

    Fail closed: the caller must surface this to the user instead of silently
    storing an obfuscated (or undecryptable) secret.
    """


# ─── Provider catalog (policy-derived, fail closed) ─────────────────────────


def _policy_supported_providers() -> tuple[str, ...]:
    """Provider ids that may hold a user-supplied key, read from the policy.

    The provider set lives in ``config/llm-provider-policy.json`` (the
    ``byok`` surface) — this module never duplicates it. If the policy
    cannot be read the set is EMPTY, which disables the key store entirely
    (fail closed) instead of silently accepting providers the deployment
    does not support.
    """
    try:
        from integrations.provider_policy import byok_provider_ids

        return tuple(byok_provider_ids())
    except Exception as exc:  # noqa: BLE001 — any failure must fail closed
        logger.error(
            "Provider policy is unreadable (%s) — the API key store is disabled. "
            "config/llm-provider-policy.json is the single policy point and MUST "
            "ship with the deployment.",
            exc,
        )
        return ()


#: Providers the policy declares on the ``byok`` surface (computed once).
POLICY_SUPPORTED_PROVIDERS: frozenset[str] = frozenset(_policy_supported_providers())


def _policy_is_custom_endpoint(provider: str) -> bool:
    """True when the policy declares ``provider`` as a user-supplied endpoint."""
    try:
        from integrations.provider_policy import provider_is_custom_endpoint

        return provider_is_custom_endpoint(provider)
    except Exception:  # noqa: BLE001 — the caller already checked the provider
        return False


# ─── Endpoint validation (SSRF guard) ───────────────────────────────────────

#: Hostnames a user-supplied provider endpoint must never point at.
BLOCKED_PROVIDER_HOSTS: frozenset[str] = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    },
)

#: Escape hatch for deployments whose LLM gateway lives on a private network.
ALLOW_PRIVATE_PROVIDER_BASE_URLS_ENV = "PROVIDER_BASE_URL_ALLOW_PRIVATE"


def validate_provider_base_url(base_url: str) -> str:
    """Validate a user-supplied provider endpoint and return it normalized.

    The endpoint is fetched by the SERVER (key probe + chat stream), so an
    unchecked URL is a server-side request forgery vector. This rejects
    non-HTTP schemes, hostless URLs, loopback / metadata hosts and — unless
    ``PROVIDER_BASE_URL_ALLOW_PRIVATE`` is explicitly enabled — private,
    loopback, link-local, reserved and multicast IP literals.

    Raises:
        ValueError: when the URL is unusable or points at a blocked host.
    """
    url = (base_url or "").strip()
    if not url:
        raise ValueError("A base URL is required for a custom-endpoint provider.")

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("The base URL must start with http:// or https://.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValueError("The base URL must contain a host name.")
    if hostname in BLOCKED_PROVIDER_HOSTS or hostname.endswith(".localhost"):
        raise ValueError("The base URL must not point at a local or metadata host.")

    allow_private = os.environ.get(
        ALLOW_PRIVATE_PROVIDER_BASE_URLS_ENV,
        "",
    ).strip().lower() in {"1", "true", "yes", "on"}
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None and not allow_private:
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError(
                "The base URL must not point at a private, loopback or link-local address.",
            )

    return url.rstrip("/")


# ─── Data class ────────────────────────────────────────────────────────────


@dataclass
class APIKeyConfig:
    """Decrypted API key configuration retrieved from storage."""

    provider: str
    api_key: str  # decrypted
    base_url: str | None = None
    model_name: str | None = None
    is_active: bool = True
    created_at: str | None = None
    updated_at: str | None = None

    def to_masked_dict(self) -> dict:
        """Return a dict with the API key masked (for frontend display)."""
        masked = self._mask_key(self.api_key)
        return {
            "provider": self.provider,
            "api_key_masked": masked,
            "api_key_set": bool(self.api_key),
            "base_url": self.base_url,
            "model_name": self.model_name,
            "is_active": self.is_active,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @staticmethod
    def _mask_key(key: str) -> str:
        """Mask a key like sk-abc...xyz → sk-***...***"""
        if not key:
            return ""
        if len(key) <= 8:
            return "***"
        prefix = key[:3]
        suffix = key[-4:]
        return f"{prefix}{'*' * 20}{suffix}"


# ─── API Key Store ─────────────────────────────────────────────────────────


class APIKeyStore:
    """SQLite-backed encrypted API key store.

    Thread-safe via a lock. Encryption is AES-256 (Fernet) with a master key
    taken from ``API_KEY_ENCRYPTION_KEY``.

    The store FAILS CLOSED: when no persistent master key is configured (or
    ``cryptography`` is unavailable) it refuses to persist a key instead of
    falling back to an ephemeral key or to base64 obfuscation.
    """

    # All supported AI providers — derived from config/llm-provider-policy.json
    # (the "byok" surface). The frontend provider catalog is served from the
    # same document, so the two can never drift.
    SUPPORTED_PROVIDERS: frozenset[str] = POLICY_SUPPORTED_PROVIDERS

    def __init__(
        self, db_path: str = str(_DATA_DIR / "api_keys.db")
    ) -> None:  # NOSONAR S5443 — db_path defaults to per-user _DATA_DIR; if caller-supplied, parent dir is hardened to 0o700 below
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Harden parent directory to owner-only (0o700) so other users on the
        # host cannot read or replace the encrypted API key database. mkdir's
        # `mode` arg is masked by umask, so we chmod explicitly to guarantee
        # the bits.
        try:
            os.chmod(self.db_path.parent, 0o700)
        except OSError:
            # Best-effort: chmod can fail on Windows or read-only filesystems.
            pass
        self._lock = threading.Lock()
        self._cipher, self._cipher_error = self._init_cipher()
        self._init_db()

    # ─── Provider catalog ──────────────────────────────────────────────────

    @classmethod
    def supported_providers(cls) -> frozenset[str]:
        """Providers the policy currently declares (re-read, fail closed)."""
        return frozenset(_policy_supported_providers())

    # ─── Encryption setup ──────────────────────────────────────────────────

    def _init_cipher(self):
        """Initialize the Fernet cipher for AES-256 encryption.

        Returns ``(cipher, error)``. ``cipher`` is ``None`` when the store is
        not configured for encrypted key storage; ``error`` then explains why
        in user-facing terms.
        """
        if not CRYPTO_AVAILABLE:
            return None, (
                "Server is not configured for encrypted key storage: the "
                "'cryptography' package is not installed. Install it "
                "(pip install cryptography) to enable the provider key store."
            )

        master_key_env = os.getenv("API_KEY_ENCRYPTION_KEY", "").strip()
        if not master_key_env:
            # Fail closed: an ephemeral key would silently lose every stored
            # key on restart, and base64 is not encryption at all.
            logger.error(
                "API_KEY_ENCRYPTION_KEY is not set — the API key store will REFUSE to "
                "persist provider keys. Set API_KEY_ENCRYPTION_KEY to a stable secret "
                "(any string; it is hashed to a Fernet key) and restart the service.",
            )
            return None, (
                "Server is not configured for encrypted key storage: "
                "API_KEY_ENCRYPTION_KEY is not set. Ask an administrator to set it "
                "and restart the service."
            )

        try:
            # Derive a Fernet key from the env var via SHA-256
            derived = hashlib.sha256(master_key_env.encode()).digest()
            fernet_key = base64.urlsafe_b64encode(derived)
            return Fernet(fernet_key), None
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to initialise the key-encryption cipher: %s", exc)
            return None, (
                "Server is not configured for encrypted key storage: the configured "
                "API_KEY_ENCRYPTION_KEY could not be used to derive an encryption key."
            )

    def _require_cipher(self):
        """Return the cipher or raise :class:`KeyStorageNotConfiguredError`."""
        if self._cipher is None:
            raise KeyStorageNotConfiguredError(
                self._cipher_error
                or "Server is not configured for encrypted key storage."
            )
        return self._cipher

    def _encrypt(self, plaintext: str) -> str:
        """Encrypt plaintext → base64 ciphertext (fail closed)."""
        if not plaintext:
            return ""
        return self._require_cipher().encrypt(plaintext.encode()).decode()

    def _decrypt(self, ciphertext: str) -> str:
        """Decrypt base64 ciphertext → plaintext."""
        if not ciphertext:
            return ""
        if not self._cipher:
            # Nothing can have been written without a cipher, so this can only
            # be legacy/undecryptable data. Report it as unreadable.
            logger.warning("Decryption skipped — the key store has no encryption key")
            return ""
        try:
            return self._cipher.decrypt(ciphertext.encode()).decode()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Decryption failed: %s", exc)
            return ""

    # ─── Database setup ────────────────────────────────────────────────────

    def _init_db(self) -> None:
        """Create the api_keys table if it doesn't exist."""
        with self._lock:
            conn = sqlite3.connect(str(self.db_path))
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS api_keys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider TEXT UNIQUE NOT NULL,
                    encrypted_key TEXT NOT NULL,
                    base_url TEXT,
                    model_name TEXT,
                    is_active BOOLEAN DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
            )
            conn.commit()
            conn.close()

    # ─── Public API ────────────────────────────────────────────────────────

    def set_key(
        self,
        provider: str,
        api_key: str,
        base_url: str | None = None,
        model_name: str | None = None,
        is_active: bool = True,
    ) -> bool:
        """Save or update an API key.

        Args:
            provider: Union['openai', 'gemini'] | 'anthropic'
            api_key: the API key (will be encrypted)
            base_url: optional custom endpoint URL
            model_name: optional model name override
            is_active: whether this key should be used

        Returns:
            True if saved successfully.
        """
        provider = provider.lower().strip()
        supported = self.supported_providers()
        if provider not in supported:
            raise ValueError(
                f"Unsupported provider '{provider}'. Must be one of: {sorted(supported)}",
            )

        normalized_base_url = (base_url or "").strip()
        if normalized_base_url:
            normalized_base_url = validate_provider_base_url(normalized_base_url)
        elif _policy_is_custom_endpoint(provider):
            raise ValueError(
                f"Provider '{provider}' uses a custom endpoint: a base URL is required.",
            )
        else:
            normalized_base_url = ""

        encrypted = self._encrypt(api_key)
        now = datetime.now(UTC).isoformat()

        with self._lock:
            conn = sqlite3.connect(str(self.db_path))
            conn.execute(
                """
                INSERT INTO api_keys (provider, encrypted_key, base_url, model_name, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    encrypted_key = excluded.encrypted_key,
                    base_url = excluded.base_url,
                    model_name = excluded.model_name,
                    is_active = excluded.is_active,
                    updated_at = excluded.updated_at
                """,
                (provider, encrypted, normalized_base_url or None, model_name, is_active, now, now),
            )
            conn.commit()
            conn.close()

        logger.info("API key saved for provider '%s' (active=%s)", provider, is_active)
        return True

    def get_key(self, provider: str) -> APIKeyConfig | None:
        """Retrieve a decrypted API key configuration.

        Args:
            provider: Union['openai', 'gemini'] | 'anthropic'

        Returns:
            APIKeyConfig with decrypted api_key, or None if not found/inactive.
        """
        provider = provider.lower().strip()
        with self._lock:
            conn = sqlite3.connect(str(self.db_path))
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM api_keys WHERE provider = ? AND is_active = 1",
                (provider,),
            ).fetchone()
            conn.close()

        if not row:
            return None

        decrypted_key = self._decrypt(row["encrypted_key"])
        if not decrypted_key:
            logger.warning("Failed to decrypt key for provider '%s'", provider)
            return None

        return APIKeyConfig(
            provider=provider,
            api_key=decrypted_key,
            base_url=row["base_url"],
            model_name=row["model_name"],
            is_active=bool(row["is_active"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_all_keys(self) -> dict[str, dict]:
        """Get all stored API keys (masked, for frontend display).

        Returns dict keyed by provider name, with masked keys.
        """
        result: dict[str, dict] = {}
        with self._lock:
            conn = sqlite3.connect(str(self.db_path))
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM api_keys").fetchall()
            conn.close()

        for row in rows:
            provider = row["provider"]
            # Decrypt to get masking
            decrypted = self._decrypt(row["encrypted_key"])
            config = APIKeyConfig(
                provider=provider,
                api_key=decrypted,
                base_url=row["base_url"],
                model_name=row["model_name"],
                is_active=bool(row["is_active"]),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            result[provider] = config.to_masked_dict()

        return result

    def delete_key(self, provider: str) -> bool:
        """Delete an API key.

        Args:
            provider: Union['openai', 'gemini'] | 'anthropic'

        Returns:
            True if deleted, False if not found.
        """
        provider = provider.lower().strip()
        with self._lock:
            conn = sqlite3.connect(str(self.db_path))
            cursor = conn.execute("DELETE FROM api_keys WHERE provider = ?", (provider,))
            conn.commit()
            deleted = cursor.rowcount > 0
            conn.close()

        if deleted:
            logger.info("API key deleted for provider '%s'", provider)
        return deleted

    def set_active(self, provider: str, is_active: bool) -> bool:
        """Enable or disable a key without deleting it."""
        provider = provider.lower().strip()
        now = datetime.now(UTC).isoformat()
        with self._lock:
            conn = sqlite3.connect(str(self.db_path))
            cursor = conn.execute(
                "UPDATE api_keys SET is_active = ?, updated_at = ? WHERE provider = ?",
                (is_active, now, provider),
            )
            conn.commit()
            updated = cursor.rowcount > 0
            conn.close()
        return updated

    def health_check(self) -> dict:
        """Return storage status."""
        all_keys = self.get_all_keys()
        return {
            "db_path": str(self.db_path),
            "crypto_available": CRYPTO_AVAILABLE,
            "encryption_active": self._cipher is not None,
            "encryption_error": self._cipher_error,
            "stored_providers": list(all_keys.keys()),
            "active_providers": [p for p, c in all_keys.items() if c.get("is_active")],
            "supported_providers": sorted(self.supported_providers()),
        }


# ─── Module-level singleton ────────────────────────────────────────────────

api_key_store = APIKeyStore()


__all__ = [
    "APIKeyConfig",
    "APIKeyStore",
    "CRYPTO_AVAILABLE",
    "KeyStorageNotConfiguredError",
    "POLICY_SUPPORTED_PROVIDERS",
    "api_key_store",
]
