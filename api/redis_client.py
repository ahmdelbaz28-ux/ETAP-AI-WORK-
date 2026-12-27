"""
api/redis_client.py — Shared Redis client for distributed singletons.

Supports distributed TokenBudgetManager, SemanticCache, RAGRetriever, and PromptRegistry.
Includes connection health verification and loop-safe client management.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Optional

logger = logging.getLogger(__name__)

try:
    import redis.asyncio as redis_async
except ImportError:  # pragma: no cover
    redis_async = None  # type: ignore

_redis_client: Optional[redis_async.Redis] = None
_client_loop: Optional[asyncio.AbstractEventLoop] = None
_redis_unavailable_until: float = 0.0


def mark_redis_unavailable(cooldown_sec: Optional[float] = None) -> None:
    """Activate fast-fail cooldown so repeated callers do not block on dead Redis."""
    global _redis_unavailable_until
    if cooldown_sec is None:
        cooldown_sec = float(os.getenv("REDIS_COOLDOWN_SECONDS", "30.0"))
    _redis_unavailable_until = time.monotonic() + max(0.0, cooldown_sec)


def get_redis_url() -> str:
    return os.getenv("REDIS_URL", "redis://localhost:6379/0")


def sanitize_redis_url(url: str) -> str:
    """Redact a Redis URL to scheme+host+port (F-c814a569a1).

    REDIS_URL commonly embeds credentials (``redis://:password@host:6379/0``).
    Logging it verbatim leaks the password into log aggregation. Only the
    scheme, hostname and port are safe to log.
    """
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url or "")
        if not parsed.scheme or not parsed.hostname:
            return "redis://<redacted>"
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{parsed.hostname}{port}"
    except Exception:
        return "redis://<redacted>"


async def get_redis() -> Optional[redis_async.Redis]:
    """Retrieve or create the shared Redis client for the current event loop."""
    global _redis_client, _client_loop, _redis_unavailable_until
    if redis_async is None:
        return None

    if time.monotonic() < _redis_unavailable_until:
        return None

    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None

    # Recreate client if the running event loop has changed (e.g. pytest-asyncio runs)
    if _redis_client is not None and _client_loop is not None and current_loop is not _client_loop:
        try:
            await _redis_client.aclose()
        except Exception:
            pass
        _redis_client = None
        _client_loop = None

    if _redis_client is None:
        url = get_redis_url()
        max_connections = int(os.getenv("REDIS_MAX_CONNECTIONS", "50"))
        socket_timeout = float(os.getenv("REDIS_SOCKET_TIMEOUT", "0.25"))
        socket_connect_timeout = float(os.getenv("REDIS_SOCKET_CONNECT_TIMEOUT", "0.25"))
        try:
            _redis_client = redis_async.from_url(
                url,
                encoding="utf-8",
                decode_responses=True,
                max_connections=max_connections,
                socket_connect_timeout=socket_connect_timeout,
                socket_timeout=socket_timeout,
            )
            _client_loop = current_loop
        except Exception as exc:
            # F-c814a569a1: REDIS_URL may embed credentials — never log it
            # verbatim; scheme+host+port only.
            logger.warning(
                "Failed to initialize Redis client from %s: %s",
                sanitize_redis_url(url),
                exc,
            )
            mark_redis_unavailable()
            return None

    return _redis_client


async def clamp_connections_to_server_maxclients(
    client: redis_async.Redis, safety_margin: int = 5
) -> int:
    """Query the Redis server's maxclients limit and clamp pool size if needed.

    Prevents connection starvation or server-side connection drops when the
    configured REDIS_MAX_CONNECTIONS exceeds the server limit.
    """
    pool = getattr(client, "connection_pool", None)
    current_max = getattr(pool, "max_connections", None)
    if current_max is None:
        return 0

    server_max: Optional[int] = None
    try:
        config_dict = await client.config_get("maxclients")
        if isinstance(config_dict, dict) and "maxclients" in config_dict:
            server_max = int(config_dict["maxclients"])
    except Exception as exc:
        logger.debug("CONFIG GET maxclients unavailable (%s), trying INFO clients", exc)
        try:
            info_dict = await client.info("clients")
            if isinstance(info_dict, dict) and "maxclients" in info_dict:
                server_max = int(info_dict["maxclients"])
        except Exception:
            pass

    if server_max is not None and server_max > 0:
        safe_max = max(1, server_max - safety_margin)
        if current_max > safe_max:
            logger.warning(
                "Configured Redis max_connections (%d) exceeds server limit (%d - %d margin). "
                "Clamping connection pool to %d.",
                current_max,
                server_max,
                safety_margin,
                safe_max,
            )
            pool.max_connections = safe_max
            return safe_max

    return current_max


async def is_redis_available() -> bool:
    """Check if the configured Redis server is currently reachable and responding to PING.

    Also dynamically inspects and clamps the connection pool to the server's maxclients limit.
    """
    global _redis_client, _client_loop
    try:
        client = await get_redis()
        if client is None:
            return False
        res = await client.ping()
        if res:
            try:
                await clamp_connections_to_server_maxclients(client)
            except Exception as exc:
                logger.debug("Failed to clamp Redis connections during availability check: %s", exc)
            return True
        mark_redis_unavailable()
        return False
    except Exception as exc:
        logger.debug("Redis availability check failed: %s", exc)
        mark_redis_unavailable()
        _redis_client = None
        _client_loop = None
        return False


async def close_redis() -> None:
    """Safely close the shared Redis client."""
    global _redis_client, _client_loop
    if _redis_client is not None:
        try:
            await _redis_client.aclose()
        except Exception as exc:
            logger.debug("Error while closing Redis client: %s", exc)
        finally:
            _redis_client = None
            _client_loop = None


def reset_redis_client() -> None:
    """Synchronously reset the shared Redis client reference for test isolation."""
    global _redis_client, _client_loop, _redis_unavailable_until
    if _redis_client is not None:
        try:
            pool = getattr(_redis_client, "connection_pool", None)
            if pool is not None:
                pool.disconnect()
        except Exception:
            pass
    _redis_client = None
    _client_loop = None
    _redis_unavailable_until = 0.0
