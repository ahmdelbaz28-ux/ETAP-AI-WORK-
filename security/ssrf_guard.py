"""security/ssrf_guard.py — Asyncio-first DNS-pinning SSRF guard (Gate N1.1).

Resolves DNS **once** via ``asyncio.to_thread`` under a per-host ``asyncio.Lock``,
validates every resolved address against blocked ranges, caches positive (60s)
and negative (10s) results, and returns a literal-IP target so callers never
perform a second DNS lookup (eliminating DNS rebinding).

Layering:
- ``security/rasp.py`` remains the first line of defense (regex/HTTP middleware).
- ``security/ssrf_guard.py`` is the second service-layer defense for outbound HTTP/TCP.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import socket
import time
from dataclasses import dataclass
from typing import Iterable, Optional
from urllib.parse import urlparse, urlunparse

logger = logging.getLogger("security.ssrf_guard")

POSITIVE_TTL_SECONDS: float = 60.0
NEGATIVE_TTL_SECONDS: float = 10.0

# Always blocked regardless of allowlist (metadata & unspecified)
_ALWAYS_BLOCKED_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),  # link-local & cloud metadata 169.254.169.254
    ipaddress.ip_network("fe80::/10"),       # IPv6 link-local
    ipaddress.ip_network("0.0.0.0/8"),       # "this" network
    ipaddress.ip_network("::/128"),          # IPv6 unspecified
    ipaddress.ip_network("100.64.0.0/10"),   # CGNAT
)

# Default blocked unless host/IP is in documented admin allowlist
_DEFAULT_PRIVATE_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),     # IPv4 loopback
    ipaddress.ip_network("::1/128"),         # IPv6 loopback
    ipaddress.ip_network("10.0.0.0/8"),      # RFC 1918
    ipaddress.ip_network("172.16.0.0/12"),   # RFC 1918
    ipaddress.ip_network("192.168.0.0/16"),  # RFC 1918
    ipaddress.ip_network("fc00::/7"),        # IPv6 ULA
    ipaddress.ip_network("::ffff:0:0/96"),   # IPv4-mapped IPv6
)


class SSRFBlockedError(ValueError):
    """Raised when an outbound target fails SSRF validation."""

    def __init__(self, reason: str, target: str = "") -> None:
        self.reason = reason
        self.target = target
        super().__init__(f"SSRF_BLOCKED: {reason} ({target})")


@dataclass(frozen=True)
class ResolvedTarget:
    """Validated outbound target pinned to a literal IP address."""

    original_url: str
    scheme: str
    hostname: str
    port: int
    pinned_ip: str
    literal_url: str
    host_header: str


@dataclass
class _CacheEntry:
    ips: tuple[str, ...]
    allowed: bool
    reason: str
    expires_at: float


def _load_admin_allowlist(extra: Optional[Iterable[str]] = None) -> set[str]:
    """Load documented admin allowlist from SSRF_INTERNAL_ALLOWLIST env var."""
    raw = os.environ.get("SSRF_INTERNAL_ALLOWLIST", "")
    items = {item.strip().lower() for item in raw.split(",") if item.strip()}
    if extra:
        items.update(item.strip().lower() for item in extra if item and item.strip())
    return items


def validate_ip_address(
    ip_str: str,
    *,
    allow_internal: bool = False,
) -> None:
    """Validate a single IP address string against SSRF policies.

    Raises SSRFBlockedError on any disallowed address.
    """
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise SSRFBlockedError("invalid_ip_address", ip_str) from exc

    # Unwrap IPv4-mapped IPv6 (e.g. ::ffff:127.0.0.1) — always reject raw ::ffff:0:0/96
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        raise SSRFBlockedError("ipv4_mapped_ipv6_blocked", ip_str)

    if addr.is_multicast or addr.is_reserved or addr.is_unspecified or addr.is_link_local:
        raise SSRFBlockedError("reserved_or_link_local_or_multicast", ip_str)

    for net in _ALWAYS_BLOCKED_NETWORKS:
        if addr in net:
            raise SSRFBlockedError(f"blocked_network:{net}", ip_str)

    if not allow_internal:
        if addr.is_loopback or addr.is_private:
            raise SSRFBlockedError("private_or_loopback_blocked", ip_str)
        for net in _DEFAULT_PRIVATE_NETWORKS:
            if addr in net:
                raise SSRFBlockedError(f"blocked_private_network:{net}", ip_str)


def _resolve_host_sync(hostname: str, port: int) -> tuple[str, ...]:
    """Blocking DNS lookup executed inside asyncio.to_thread."""
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for _fam, _type, _proto, _canon, sockaddr in infos:
        ip = sockaddr[0]
        if ip not in ips:
            ips.append(ip)
    return tuple(ips)


class AsyncSSRFGuard:
    """Asyncio-first SSRF guard with per-host asyncio.Lock and TTL DNS cache."""

    def __init__(
        self,
        positive_ttl: float = POSITIVE_TTL_SECONDS,
        negative_ttl: float = NEGATIVE_TTL_SECONDS,
    ) -> None:
        self._positive_ttl = positive_ttl
        self._negative_ttl = negative_ttl
        self._cache: dict[str, _CacheEntry] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def clear_cache(self) -> None:
        self._cache.clear()

    async def validate_and_resolve(
        self,
        url: str,
        *,
        admin_allowlist: Optional[Iterable[str]] = None,
        allowed_schemes: tuple[str, ...] = ("http", "https"),
    ) -> ResolvedTarget:
        """Resolve DNS once, validate all IPs, and return a literal-IP target."""
        parsed = urlparse(url)
        scheme = (parsed.scheme or "").lower()
        if scheme not in allowed_schemes:
            raise SSRFBlockedError(f"disallowed_scheme:{scheme}", url)

        hostname = (parsed.hostname or "").strip().lower()
        if not hostname:
            raise SSRFBlockedError("missing_hostname", url)

        port = parsed.port or (443 if scheme == "https" else 80)
        allowlist = _load_admin_allowlist(admin_allowlist)
        allow_internal = hostname in allowlist

        # Direct literal IP check (no DNS needed)
        try:
            ipaddress.ip_address(hostname)
            validate_ip_address(hostname, allow_internal=allow_internal)
            pinned_ip = hostname
        except ValueError:
            pinned_ip = await self._resolve_and_cache(
                hostname, port, allow_internal=allow_internal
            )

        ip_obj = ipaddress.ip_address(pinned_ip)
        formatted_ip = f"[{pinned_ip}]" if ip_obj.version == 6 else pinned_ip
        netloc = f"{formatted_ip}:{port}" if parsed.port else formatted_ip
        literal_url = urlunparse(
            (scheme, netloc, parsed.path or "", parsed.params, parsed.query, parsed.fragment)
        )
        host_header = f"{hostname}:{port}" if parsed.port else hostname

        return ResolvedTarget(
            original_url=url,
            scheme=scheme,
            hostname=hostname,
            port=port,
            pinned_ip=pinned_ip,
            literal_url=literal_url,
            host_header=host_header,
        )

    async def _resolve_and_cache(
        self,
        hostname: str,
        port: int,
        *,
        allow_internal: bool,
    ) -> str:
        cache_key = f"{hostname}:{port}:{int(allow_internal)}"
        now = time.monotonic()
        cached = self._cache.get(cache_key)
        if cached is not None and cached.expires_at > now:
            if not cached.allowed:
                raise SSRFBlockedError(cached.reason, hostname)
            return cached.ips[0]

        lock = self._get_lock(cache_key)
        async with lock:
            now = time.monotonic()
            cached = self._cache.get(cache_key)
            if cached is not None and cached.expires_at > now:
                if not cached.allowed:
                    raise SSRFBlockedError(cached.reason, hostname)
                return cached.ips[0]

            try:
                ips = await asyncio.to_thread(_resolve_host_sync, hostname, port)
            except OSError as exc:
                self._cache[cache_key] = _CacheEntry(
                    ips=(),
                    allowed=False,
                    reason=f"dns_resolution_failed:{type(exc).__name__}",
                    expires_at=now + self._negative_ttl,
                )
                raise SSRFBlockedError("dns_resolution_failed", hostname) from exc

            if not ips:
                self._cache[cache_key] = _CacheEntry(
                    ips=(),
                    allowed=False,
                    reason="dns_empty_result",
                    expires_at=now + self._negative_ttl,
                )
                raise SSRFBlockedError("dns_empty_result", hostname)

            try:
                for ip in ips:
                    validate_ip_address(ip, allow_internal=allow_internal)
            except SSRFBlockedError as exc:
                self._cache[cache_key] = _CacheEntry(
                    ips=ips,
                    allowed=False,
                    reason=exc.reason,
                    expires_at=now + self._negative_ttl,
                )
                raise

            self._cache[cache_key] = _CacheEntry(
                ips=ips,
                allowed=True,
                reason="ok",
                expires_at=now + self._positive_ttl,
            )
            return ips[0]


_default_guard = AsyncSSRFGuard()


async def validate_outbound_url(
    url: str,
    *,
    admin_allowlist: Optional[Iterable[str]] = None,
) -> ResolvedTarget:
    """Validate and DNS-pin an outbound URL using the shared AsyncSSRFGuard."""
    return await _default_guard.validate_and_resolve(url, admin_allowlist=admin_allowlist)


def get_ssrf_guard() -> AsyncSSRFGuard:
    """Return the shared AsyncSSRFGuard instance."""
    return _default_guard
