"""cad_bim/transport/pairing_manager.py — Cryptographic pairing manager for desktop bridges.

Manages pairing tokens used by AutoCAD and Revit desktop agents to authenticate
against the AhmedETAP cloud platform over outbound WSS connections.
Enforces TTL expiry, revocation, and tenant isolation.
"""

from __future__ import annotations

import datetime
import logging
import secrets
import threading
from typing import Optional

from cad_bim.cad_models import PairingTokenInfo

logger = logging.getLogger(__name__)


class PairingManager:
    """In-memory thread-safe registry for desktop bridge pairing tokens."""

    def __init__(self) -> None:
        self._tokens: dict[str, PairingTokenInfo] = {}
        self._lock = threading.Lock()

    def generate_token(
        self,
        tenant_id: str,
        user_id: str,
        client_software: str = "AutoCAD",
        ttl_hours: int = 12,
    ) -> PairingTokenInfo:
        """Issue a cryptographically random token with prefix 'aet_' and configured TTL."""
        token_str = f"aet_{secrets.token_hex(24)}"
        now = datetime.datetime.now(datetime.timezone.utc)
        expires = now + datetime.timedelta(hours=ttl_hours)

        info = PairingTokenInfo(
            token=token_str,
            tenant_id=tenant_id,
            user_id=user_id,
            created_at=now.isoformat(),
            expires_at=expires.isoformat(),
            status="active",
            client_software=client_software,
        )

        with self._lock:
            self._tokens[token_str] = info

        logger.info(
            "Generated pairing token for user=%s tenant=%s software=%s (ttl=%dh)",
            user_id,
            tenant_id,
            client_software,
            ttl_hours,
        )
        return info

    def validate_token(self, token_str: str) -> Optional[PairingTokenInfo]:
        """Validate an incoming token string. Returns PairingTokenInfo if valid, else None."""
        if not token_str:
            return None

        with self._lock:
            info = self._tokens.get(token_str)
            if not info:
                return None

            if info.status in ("revoked", "expired"):
                return None

            # Check expiration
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
            info = self._tokens.get(token_str)
            if not info or info.status != "active":
                return False

            info.status = "paired"
            info.paired_client_id = client_id
            info.remote_ip = remote_ip
            return True

    def revoke_token(self, token_str: str, user_id: Optional[str] = None) -> bool:
        """Revoke a token immediately."""
        with self._lock:
            info = self._tokens.get(token_str)
            if not info:
                return False

            info.status = "revoked"
            logger.info("Revoked pairing token %s... by user=%s", token_str[:10], user_id)
            return True

    def list_tokens(self, tenant_id: str) -> list[PairingTokenInfo]:
        """List all active or paired tokens for a given tenant."""
        with self._lock:
            # First purge naturally expired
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
