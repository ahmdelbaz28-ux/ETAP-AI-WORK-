"""cad_bim/transport/pairing_manager.py — Cryptographic pairing & multi-worker approval stores.

Manages pairing tokens used by AutoCAD and Revit desktop agents to authenticate
against the AhmedETAP cloud platform over outbound WSS connections, plus an
atomic consume-once :class:`ApprovalStore` abstraction supporting both Redis
(Lua-scripted ``SET NX EX`` and ``GET + DEL`` for multi-worker deployments)
and an in-memory development/testing fallback.
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from typing import Any, Optional, Protocol, runtime_checkable

from cad_bim.cad_models import PairingTokenInfo

try:
    import redis.asyncio as aioredis
except ImportError:  # pragma: no cover - optional in stripped-down envs
    aioredis = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# Lua script: atomic create (SET NX + EXPIRE in one atomic operation).
# KEYS[1] = approval key, ARGV[1] = JSON payload, ARGV[2] = integer TTL seconds.
_ATOMIC_CREATE_LUA = """
local ttl = tonumber(ARGV[2])
if not ttl or ttl <= 0 then
    return 0
end
local ok = redis.call("SET", KEYS[1], ARGV[1], "NX", "EX", ttl)
if ok then
    return 1
end
return 0
"""

# Lua script: atomic consume-once (GET + DEL in one atomic operation).
# KEYS[1] = approval key. Returns stored JSON payload or nil if already consumed/missing.
_ATOMIC_CONSUME_LUA = """
local val = redis.call("GET", KEYS[1])
if not val then
    return nil
end
redis.call("DEL", KEYS[1])
return val
"""


def _hash_token(token_str: str) -> str:
    """Return SHA-256 hex digest of a pairing token."""
    return hashlib.sha256(token_str.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


@runtime_checkable
class ApprovalStore(Protocol):
    """Protocol for atomic consume-once approval persistence across worker processes."""

    async def atomic_create(self, action_id: str, payload: dict[str, Any], ttl_sec: int) -> bool: ...

    async def atomic_consume(self, action_id: str, consumer_id: str) -> Optional[dict[str, Any]]: ...

    async def get(self, action_id: str) -> Optional[dict[str, Any]]: ...

    async def delete_expired(self) -> int: ...


class InMemoryApprovalStore:
    """Thread-safe single-process ApprovalStore fallback for local dev/testing."""

    def __init__(self) -> None:
        self._records: dict[str, tuple[dict[str, Any], float]] = {}
        self._lock = threading.Lock()

    async def atomic_create(self, action_id: str, payload: dict[str, Any], ttl_sec: int) -> bool:
        """Atomically create an approval entry if it does not already exist (or is expired)."""
        if not action_id or ttl_sec <= 0:
            return False
        now_mono = time.monotonic()
        with self._lock:
            existing = self._records.get(action_id)
            if existing is not None:
                _, exp_mono = existing
                if now_mono < exp_mono:
                    return False
            self._records[action_id] = (copy.deepcopy(payload), now_mono + float(ttl_sec))
            return True

    async def atomic_consume(self, action_id: str, consumer_id: str) -> Optional[dict[str, Any]]:
        """Atomically fetch and delete an approval entry in a single critical section."""
        if not action_id or not consumer_id:
            return None
        now_mono = time.monotonic()
        with self._lock:
            entry = self._records.pop(action_id, None)
            if entry is None:
                return None
            payload, exp_mono = entry
            if now_mono >= exp_mono:
                return None
            consumed = copy.deepcopy(payload)
            consumed["consumed_by"] = consumer_id
            consumed["consumed_at"] = _utc_now_iso()
            return consumed

    async def get(self, action_id: str) -> Optional[dict[str, Any]]:
        """Return a copy of a non-expired approval payload without consuming it."""
        if not action_id:
            return None
        now_mono = time.monotonic()
        with self._lock:
            entry = self._records.get(action_id)
            if entry is None:
                return None
            payload, exp_mono = entry
            if now_mono >= exp_mono:
                self._records.pop(action_id, None)
                return None
            return copy.deepcopy(payload)

    async def delete_expired(self) -> int:
        """Delete all expired records and return how many entries were purged."""
        now_mono = time.monotonic()
        with self._lock:
            expired_keys = [k for k, (_, exp_mono) in self._records.items() if now_mono >= exp_mono]
            for key in expired_keys:
                self._records.pop(key, None)
            return len(expired_keys)


class RedisApprovalStore:
    """Multi-worker Redis ApprovalStore backed by atomic Lua ``SET NX EX`` and ``GET + DEL`` scripts."""

    def __init__(
        self,
        redis_url: Optional[str] = None,
        *,
        client: Any = None,
        key_prefix: str = "ahmedetap:approval:",
    ) -> None:
        self.redis_url = (redis_url if redis_url is not None else os.getenv("REDIS_URL", "")).strip()
        if client is None and not self.redis_url:
            raise ValueError("RedisApprovalStore requires either redis_url (or REDIS_URL) or an explicit client")
        if client is None and aioredis is None:
            raise RuntimeError("redis.asyncio package is required for RedisApprovalStore")
        self._injected_client = client
        self._client: Any = client
        self._client_loop_id: Optional[int] = None
        self.key_prefix = key_prefix

    def _key(self, action_id: str) -> str:
        return f"{self.key_prefix}{action_id}"

    async def _get_client(self) -> Any:
        if self._injected_client is not None:
            return self._injected_client
        import asyncio

        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = None

        if self._client is None or self._client_loop_id != loop_id:
            pool_cls = getattr(aioredis, "BlockingConnectionPool", None)
            if pool_cls is not None:
                pool = pool_cls.from_url(
                    self.redis_url,
                    max_connections=64,
                    timeout=10.0,
                    decode_responses=True,
                )
                self._client = aioredis.Redis(connection_pool=pool)
            else:
                self._client = aioredis.from_url(self.redis_url, decode_responses=True)
            self._client_loop_id = loop_id
        return self._client

    async def close(self) -> None:
        """Close the internally managed Redis client connection pool."""
        if self._client is not None and self._injected_client is None:
            aclose = getattr(self._client, "aclose", None)
            if callable(aclose):
                await aclose()
            else:
                close_fn = getattr(self._client, "close", None)
                if callable(close_fn):
                    res = close_fn()
                    if hasattr(res, "__await__"):
                        await res
            self._client = None
            self._client_loop_id = None

    async def atomic_create(self, action_id: str, payload: dict[str, Any], ttl_sec: int) -> bool:
        """Atomically persist an approval JSON payload using Lua ``SET NX EX``."""
        if not action_id or ttl_sec <= 0:
            return False
        client = await self._get_client()
        serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        res = await client.eval(_ATOMIC_CREATE_LUA, 1, self._key(action_id), serialized, str(int(ttl_sec)))
        return bool(int(res or 0))

    async def atomic_consume(self, action_id: str, consumer_id: str) -> Optional[dict[str, Any]]:
        """Atomically retrieve and delete an approval entry in a single Lua ``GET + DEL`` script."""
        if not action_id or not consumer_id:
            return None
        client = await self._get_client()
        raw = await client.eval(_ATOMIC_CONSUME_LUA, 1, self._key(action_id))
        if raw is None:
            return None
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        data["consumed_by"] = consumer_id
        data["consumed_at"] = _utc_now_iso()
        return data

    async def get(self, action_id: str) -> Optional[dict[str, Any]]:
        """Read a pending approval payload without consuming it."""
        if not action_id:
            return None
        client = await self._get_client()
        raw = await client.get(self._key(action_id))
        if raw is None:
            return None
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None

    async def delete_expired(self) -> int:
        """Sweep keys lacking an active TTL (Redis automatically expires ``EX`` keys)."""
        client = await self._get_client()
        removed = 0
        pattern = f"{self.key_prefix}*"
        scan_iter = getattr(client, "scan_iter", None)
        if callable(scan_iter):
            async for key in scan_iter(match=pattern, count=200):
                ttl_val = await client.ttl(key)
                if isinstance(ttl_val, int) and ttl_val == -1:
                    removed += int(await client.delete(key) or 0)
        return removed


def get_approval_store(redis_url: Optional[str] = None) -> ApprovalStore:
    """Return RedisApprovalStore when REDIS_URL is set; otherwise InMemoryApprovalStore fallback."""
    url = (redis_url if redis_url is not None else os.getenv("REDIS_URL", "")).strip()
    if url:
        return RedisApprovalStore(redis_url=url)
    return InMemoryApprovalStore()


class PairingManager:
    """Thread-safe pairing token registry with pluggable :class:`ApprovalStore` dependency injection."""

    def __init__(self, approval_store: Optional[ApprovalStore] = None) -> None:
        # token_sha256 -> PairingTokenInfo (with token field holding digest prefix/hash)
        self._tokens: dict[str, PairingTokenInfo] = {}
        self._lock = threading.Lock()
        self._approval_store: Optional[ApprovalStore] = approval_store

    @property
    def approval_store(self) -> ApprovalStore:
        """Return configured ApprovalStore (lazily resolving env REDIS_URL if not injected)."""
        if self._approval_store is None:
            self._approval_store = get_approval_store()
        return self._approval_store

    def set_approval_store(self, store: ApprovalStore) -> None:
        """Inject or replace the ApprovalStore backend."""
        self._approval_store = store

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
