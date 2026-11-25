"""cad_bim/transport/pairing_manager.py — Cryptographic pairing manager for desktop bridges.

Manages pairing tokens used by AutoCAD and Revit desktop agents to authenticate
against the AhmedETAP cloud platform over outbound WSS connections.
Enforces SHA-256 hashed storage, constant-time ``secrets.compare_digest``
verification, TTL expiry, revocation, and tenant isolation (Gate T5.1).
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import secrets
import threading
from typing import Optional

from cad_bim.cad_models import PairingTokenInfo

logger = logging.getLogger(__name__)


def _hash_token(token_str: str) -> str:
    """Return SHA-256 hex digest of a pairing token."""
    return hashlib.sha256(token_str.encode("utf-8")).hexdigest()


class PairingManager:
    """In-memory thread-safe registry storing SHA-256 token digests."""

    def __init__(self) -> None:
        # token_sha256 -> PairingTokenInfo (with token field holding digest prefix/hash)
        self._tokens: dict[str, PairingTokenInfo] = {}
        self._lock = threading.Lock()

    def _find_record_constant_time(self, token_str: str) -> tuple[Optional[str], Optional[PairingTokenInfo]]:
        """Lookup record using SHA-256 digest and secrets.compare_digest."""
        if not token_str:
            return None, None
        presented_hash = _hash_token(token_str)
        matched_key: Optional[str] = None
        matched_info: Optional[PairingTokenInfo] = None
        for stored_hash, info in self._tokens.items():
            if secrets.compare_digest(presented_hash, stored_hash):
                matched_key = stored_hash
                matched_info = info
        return matched_key, matched_info

    def generate_token(
        self,
        tenant_id: str,
        user_id: str,
        client_software: str = "AutoCAD",
        ttl_hours: int = 12,
    ) -> PairingTokenInfo:
        """Issue a cryptographically random token with prefix 'aet_' and store SHA-256 digest."""
        token_str = f"aet_{secrets.token_hex(24)}"
        token_hash = _hash_token(token_str)
        now = datetime.datetime.now(datetime.timezone.utc)
        expires = now + datetime.timedelta(hours=ttl_hours)

        stored_info = PairingTokenInfo(
            token=token_hash,
            tenant_id=tenant_id,
            user_id=user_id,
            created_at=now.isoformat(),
            expires_at=expires.isoformat(),
            status="active",
            client_software=client_software,
        )

        with self._lock:
            self._tokens[token_hash] = stored_info

        logger.info(
            "Generated pairing token digest=%s for user=%s tenant=%s software=%s (ttl=%dh)",
            token_hash[:10],
            user_id,
            tenant_id,
            client_software,
            ttl_hours,
        )
        # Return plaintext token once to caller; never retain plaintext in registry
        return stored_info.model_copy(update={"token": token_str})

    def validate_token(self, token_str: str) -> Optional[PairingTokenInfo]:
        """Validate an incoming token string in constant time via SHA-256 digests."""
        if not token_str:
            return None

        with self._lock:
            _key, info = self._find_record_constant_time(token_str)
            if not info:
                return None

            if info.status in ("revoked", "expired"):
                return None

            expires_dt = datetime.datetime.fromisoformat(info.expires_at)
            now_dt = datetime.datetime.now(datetime.timezone.utc)
            if now_dt >= expires_dt:
                info.status = "expired"
                return None

            return info

    def bind_client(
        self,
        token_str: str,
        client_id: str,
        remote_ip: Optional[str] = None,
    ) -> bool:
        """Mark a token as paired with a specific desktop client."""
        with self._lock:
            _key, info = self._find_record_constant_time(token_str)
            if not info or info.status != "active":
                return False

            info.status = "paired"
            info.paired_client_id = client_id
            info.remote_ip = remote_ip
            return True

    def revoke_token(self, token_str: str, user_id: Optional[str] = None) -> bool:
        """Revoke a token immediately without logging raw token prefixes."""
        with self._lock:
            token_hash, info = self._find_record_constant_time(token_str)
            if not info or not token_hash:
                return False

            info.status = "revoked"
            logger.info("Revoked pairing token hash=%s by user=%s", token_hash[:10], user_id)
            return True

    def list_tokens(self, tenant_id: str) -> list[PairingTokenInfo]:
        """List all active or paired tokens for a given tenant."""
        with self._lock:
            now_dt = datetime.datetime.now(datetime.timezone.utc)
            results = []
            for info in self._tokens.values():
                if info.tenant_id == tenant_id:
                    expires_dt = datetime.datetime.fromisoformat(info.expires_at)
                    if info.status in ("active", "paired") and now_dt >= expires_dt:
                        info.status = "expired"
                    results.append(info)
            return sorted(results, key=lambda x: x.created_at, reverse=True)

    def clear(self) -> None:
        """Clear all tokens (used in testing)."""
        with self._lock:
            self._tokens.clear()


# Global singleton instance
pairing_manager = PairingManager()
