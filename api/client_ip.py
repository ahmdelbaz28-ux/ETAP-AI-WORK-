"""api/client_ip.py — Canonical trusted-proxy-aware client IP resolution.

Single source of truth for extracting the client IP from a request, used by
api/rate_limit.py, api/routes.py, api/cloudflare_protection.py and
api/akamai_protection.py.

Spoofing invariant (F-475ab048b3 / X-3356442b79 / F-4d127be2c8 / F-5eb14bb3d4
/ F-2332941420):
    Forwarding headers (X-Forwarded-For, CF-Connecting-IP, True-Client-IP)
    are attacker-controlled when the direct socket peer is not a trusted
    proxy. They are honored ONLY when the immediate peer is a trusted proxy:

      - ``TRUSTED_PROXY_HOPS`` / ``TRUSTED_PROXY_COUNT`` > 0 declares that the
        origin is reached through N trusted reverse-proxy hops; the XFF chain
        is then walked from the RIGHT, skipping those trusted hops
        (rightmost-untrusted-hop). When the chain is SHORTER than the number
        of trusted hops, the header cannot be trusted and we fall back to the
        socket peer — never to ``parts[0]``.
      - ``TRUSTED_PROXIES`` / ``ENGINEERING_SERVICE_TRUSTED_PROXIES`` is a
        comma-separated list of trusted proxy IPs/CIDRs; when the immediate
        peer matches, at least one XFF hop is trusted.

    Otherwise the only trustworthy address is ``request.client.host``.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Any

_TRUSTED_HOPS_ENV_KEYS = ("TRUSTED_PROXY_HOPS", "TRUSTED_PROXY_COUNT")
_TRUSTED_PROXIES_ENV_KEYS = (
    "TRUSTED_PROXIES",
    "CLOUDFLARE_TRUSTED_PROXIES",
    "AKAMAI_TRUSTED_PROXIES",
    "ENGINEERING_SERVICE_TRUSTED_PROXIES",
)

_XFF_HEADER = "x-forwarded-for"


def _trusted_proxy_hops() -> int:
    """Return the configured number of trusted reverse-proxy hops (default 0)."""
    for key in _TRUSTED_HOPS_ENV_KEYS:
        raw = os.environ.get(key, "").strip()
        if raw:
            try:
                hops = int(raw)
            except ValueError:
                continue
            if hops > 0:
                return hops
    return 0


def _trusted_proxy_networks() -> tuple[Any, ...]:
    """Parse the trusted-proxy allow-list into ipaddress networks."""
    networks: list[Any] = []
    for key in _TRUSTED_PROXIES_ENV_KEYS:
        raw = os.environ.get(key, "").strip()
        if not raw:
            continue
        for entry in raw.split(","):
            entry = entry.strip()
            if not entry:
                continue
            try:
                # Bare IP or CIDR — strict=False allows a bare host network.
                networks.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                continue
    return tuple(networks)


def _matches_trusted_proxy(ip_str: str, networks: tuple[Any, ...]) -> bool:
    """Return True when *ip_str* is inside one of the trusted proxy networks."""
    if not ip_str or not networks:
        return False
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    for net in networks:
        if addr.version == net.version and addr in net:
            return True
    return False


def socket_peer(request: Any) -> str:
    """Return the direct socket peer address, or "" when unavailable."""
    client = getattr(request, "client", None)
    if client is None:
        return ""
    peer = getattr(client, "host", None)
    return str(peer) if peer else ""


def peer_is_trusted_proxy(request: Any) -> bool:
    """True when the immediate socket peer is a configured trusted proxy.

    Trusted means either:
      - ``TRUSTED_PROXY_HOPS``/``TRUSTED_PROXY_COUNT`` > 0 (the deployment
        declares N trusted proxy hops in front of the origin), or
      - the peer address matches ``TRUSTED_PROXIES`` /
        ``ENGINEERING_SERVICE_TRUSTED_PROXIES`` (IP or CIDR entry).
    """
    if _trusted_proxy_hops() > 0:
        return True
    peer = socket_peer(request)
    return bool(peer) and _matches_trusted_proxy(peer, _trusted_proxy_networks())


def _validated_ip(value: str) -> str | None:
    """Return *value* when it is a valid IP literal (also sanitizes log input)."""
    candidate = (value or "").strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def resolve_client_ip(
    request: Any,
    forwarded_headers: tuple[str, ...] = (_XFF_HEADER,),
) -> str:
    """Resolve the client IP for *request* (canonical, spoof-resistant).

    Parameters
    ----------
    request:
        Starlette/FastAPI request (or any object with ``headers``/``client``).
    forwarded_headers:
        Explicit per-request forwarding headers to honor (in priority order)
        when the immediate peer is a trusted proxy — e.g.
        ``("cf-connecting-ip", "true-client-ip")`` for Cloudflare or
        ``("true-client-ip",)`` for Akamai. The X-Forwarded-For chain is
        always evaluated last with rightmost-untrusted-hop semantics.

    Returns
    -------
    The resolved client IP, or ``"unknown"`` when neither the socket peer nor
    a trusted forwarding header is available.
    """
    peer = socket_peer(request)

    if not peer_is_trusted_proxy(request):
        # The socket peer is not a trusted proxy: every forwarding header is
        # attacker-controlled. Use the peer address only.
        return peer or "unknown"

    # 1. Explicit forwarding headers set by the trusted edge itself.
    for header_name in forwarded_headers:
        ip = _validated_ip(request.headers.get(header_name, ""))
        if ip:
            return ip

    # 2. X-Forwarded-For chain — walk from the RIGHT, skipping trusted hops.
    xff = request.headers.get(_XFF_HEADER, "")
    parts = [p.strip() for p in xff.split(",") if p.strip()]
    if parts:
        skip = max(_trusted_proxy_hops(), 1)
        if len(parts) < skip:
            # Chain shorter than the configured trusted hops: the header
            # cannot identify the client — fall back to the socket peer,
            # never to parts[0] (client-controlled leftmost entry).
            return peer or "unknown"
        candidate = parts[len(parts) - skip]
        return _validated_ip(candidate) or candidate.strip()

    return peer or "unknown"


__all__ = [
    "peer_is_trusted_proxy",
    "resolve_client_ip",
    "socket_peer",
]
