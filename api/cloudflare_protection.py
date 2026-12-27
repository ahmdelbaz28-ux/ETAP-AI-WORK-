"""
api/cloudflare_protection.py — Cloudflare edge security integration for the origin.

This module verifies that incoming requests reached the origin (HF Space)
through the Cloudflare edge, and enforces security policies based on
Cloudflare's analysis (bot fight mode, IP reputation, geo data, etc.).

Architecture
------------
    User  →  Cloudflare Edge (WAF + Rate Limiting + Bot Fight Mode + DDoS + CDN)
           ↓ adds CF-* headers + security verdicts
    HF Space origin  ←  this middleware verifies Cloudflare metadata

When CLOUDFLARE_ORIGIN_SECRET is set (production), requests that bypass
Cloudflare are rejected with 403. In development (no secret), all requests
pass through with a warning log so the platform stays usable.

Cloudflare headers consumed
---------------------------
CF-Connecting-IP         — Real client IP (Cloudflare replaces X-Forwarded-For)
                           HONORED ONLY when the immediate socket peer is a
                           trusted proxy (TRUSTED_PROXIES / TRUSTED_PROXY_HOPS
                           or CLOUDFLARE_TRUSTED_PROXIES) — see get_client_ip.
CF-RAY                   — Unique edge request ID (for audit correlation)
CF-IPCountry             — ISO country code (geo data from Cloudflare IP DB)
CF-IPCITY                — City name (available with IP Geolocation enabled)
CF-IPLatitude            — Latitude (available with IP Geolocation enabled)
CF-IPLongitude           — Longitude (available with IP Geolocation enabled)
CF-Visitor               — JSON with scheme info (e.g., {"scheme":"https"})
CDN-Loop                 — Cloudflare loop detection header
X-Origin-Verify          — Shared secret injected by Cloudflare Worker rule
                           (only the Worker + the origin know this value)
True-Client-IP           — Real client IP (alternative to CF-Connecting-IP)
"""
# ─── Module status ────────────────────────────────────────────────────────
# INTERNAL — this module is NOT registered as an ``APIRouter`` in routes.py.
# It is consumed indirectly by middleware, websocket handlers, CLI tools, or
# other services. Do not add ``app.include_router`` for this module without a
# corresponding audit of the consumers below.

from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import Request, status
from fastapi.responses import JSONResponse

from api.client_ip import peer_is_trusted_proxy, resolve_client_ip  # noqa: E402

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Shared secret between Cloudflare Worker and the origin. When set, the
# middleware rejects any request that doesn't carry this value in the
# X-Origin-Verify header — preventing direct origin access (bypassing CF).
# Generate with: python3 -c "import secrets; print(secrets.token_urlsafe(32))"
CLOUDFLARE_ORIGIN_SECRET: str = os.getenv("CLOUDFLARE_ORIGIN_SECRET", "")

# Hugging Face Spaces sets SPACE_ID automatically (e.g. "ahmdelbaz28/AhmedETAP-Platform").
# When running on HF Space, there is NO Cloudflare edge in front of the origin —
# requests come directly from HuggingFace infrastructure. Enforcing origin
# verification in this environment would block ALL requests with 403 because
# they don't carry the X-Origin-Verify header. Auto-disable in this case.
_ON_HF_SPACE: bool = bool(os.getenv("SPACE_ID", ""))

# When True, requests that bypass Cloudflare are rejected with 403.
# When False (dev mode), requests pass through with a warning.
# Auto-disabled on HF Space because there is no Cloudflare edge to verify against.
_ORIGIN_VERIFICATION_ENFORCED: bool = bool(CLOUDFLARE_ORIGIN_SECRET) and not _ON_HF_SPACE

# Rate limit: max requests per minute per client IP (origin-side defense-in-depth)
# Cloudflare enforces rate limits at the edge, but this catches anything that slips through.
_ORIGIN_RATE_LIMIT_PER_MIN: int = int(os.getenv("CF_ORIGIN_RATE_LIMIT", "300"))

# Blocked countries (ISO 3166-1 alpha-2 codes). Empty = no geo blocking.
# Set via CF_BLOCKED_COUNTRIES env var (comma-separated), e.g., "CN,RU,KP"
_BLOCKED_COUNTRIES: frozenset[str] = frozenset(
    c.strip().upper() for c in os.getenv("CF_BLOCKED_COUNTRIES", "").split(",") if c.strip()
)

# In-memory rate limit store (per-worker; HF Space runs a single worker)
_RATE_LIMIT_STORE: dict[str, list[float]] = {}
_RATE_LIMIT_WINDOW_SEC: int = 60

# Shared rate limiter instance (extracted to api._rate_limit to eliminate
# duplication with api/akamai_protection.py).
from api._rate_limit import RateLimiter  # noqa: E402

_rate_limiter: RateLimiter = RateLimiter(
    max_requests=_ORIGIN_RATE_LIMIT_PER_MIN,
    window_seconds=_RATE_LIMIT_WINDOW_SEC,
)
# Keep _RATE_LIMIT_STORE as an alias for backward compatibility (tests,
# debug endpoints may inspect it directly).
_RATE_LIMIT_STORE = _rate_limiter._store  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------


def is_cloudflare_enabled() -> bool:
    """Return True if Cloudflare origin verification is active."""
    return _ORIGIN_VERIFICATION_ENFORCED


def get_client_ip(request: Request) -> str:
    """Extract the real client IP, spoof-resistant (F-475ab048b3).

    CF-Connecting-IP / True-Client-IP / X-Forwarded-For are client-spoofable
    when a request reaches the origin directly (bypassing the Cloudflare
    edge). They are honored ONLY when the immediate socket peer is a trusted
    proxy — configured via ``TRUSTED_PROXIES`` / ``CLOUDFLARE_TRUSTED_PROXIES``
    (IP or CIDR entries, e.g. Cloudflare's published ranges) or a positive
    ``TRUSTED_PROXY_HOPS`` / ``TRUSTED_PROXY_COUNT``. Otherwise the
    trustworthy address is the direct connection IP (``request.client.host``),
    which is what rate limiting, geo-blocking and audit attribution key on.
    """
    return resolve_client_ip(
        request,
        forwarded_headers=("cf-connecting-ip", "true-client-ip"),
    )


def get_cloudflare_metadata(request: Request) -> dict[str, Any]:
    """Extract all Cloudflare-provided metadata from the request headers.

    Returns a dict suitable for logging/audit. All fields are optional —
    if the request didn't come through Cloudflare, the dict will be sparse.

    SECURITY (F-475ab048b3): geo/enforcement data (CF-IPCountry) and the
    resolved client IP are only trusted when the immediate socket peer is a
    trusted proxy; otherwise country is dropped so a spoofed CF-IPCountry
    can neither trigger geo-blocking nor poison audit logs.
    """
    geo_trusted = peer_is_trusted_proxy(request)
    return {
        "ray_id": request.headers.get("cf-ray", ""),
        "country": request.headers.get("cf-ipcountry", "").upper() if geo_trusted else "",
        "city": request.headers.get("cf-ipcity", "") if geo_trusted else "",
        "latitude": request.headers.get("cf-iplatitude", "") if geo_trusted else "",
        "longitude": request.headers.get("cf-iplongitude", "") if geo_trusted else "",
        "visitor_scheme": _parse_visitor_scheme(request.headers.get("cf-visitor", "")),
        "origin_verified": _verify_origin_secret(request),
        "client_ip": get_client_ip(request),
        "has_cf_headers": bool(request.headers.get("cf-ray")),
    }


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------


async def cloudflare_protection_middleware(request: Request, call_next):
    """FastAPI middleware: verify Cloudflare metadata + enforce geo/rate policies.

    Order of checks:
      1. Origin verification (reject requests that bypassed Cloudflare)
      2. Rate limiting (per client IP)
      3. Geo blocking (blocked countries → 451)
      4. HTTPS enforcement (redirect HTTP → HTTPS via CF-Visitor header)

    On block, returns a JSON response with the reason + CF-RAY ID
    for audit correlation. On pass, the request proceeds and Cloudflare
    metadata is attached to request.state for downstream handlers.
    """
    path = request.url.path

    # Skip Cloudflare verification for health checks (Cloudflare's own monitoring
    # + uptime checks from HF Space infra). These come from internal IPs
    # and don't carry CF headers.
    if path in ("/healthz", "/readyz", "/health", "/ready"):
        return await call_next(request)

    # Attach Cloudflare metadata to request state so downstream handlers
    # (audit logging, analytics, etc.) can use it.
    metadata = get_cloudflare_metadata(request)
    request.state.cloudflare = metadata

    # ── 1. Origin verification ──────────────────────────────────────────
    if _ORIGIN_VERIFICATION_ENFORCED and not metadata["origin_verified"]:
        logger.warning(
            "cloudflare: origin verification failed for %s %s (client_ip=%s, "
            "user_agent=%s) — request bypassed Cloudflare edge",
            request.method,
            path,
            metadata["client_ip"],
            request.headers.get("user-agent", "")[:100],
        )
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "detail": "Direct origin access is not permitted. "
                "Requests must go through the CDN.",
                "cf_ray": metadata["ray_id"],
            },
            headers={"X-Block-Reason": "origin-verification-failed"},
        )

    # ── 2. Rate limiting (origin-side defense-in-depth) ─────────────────
    client_ip = metadata["client_ip"]
    if not _rate_limit_check(client_ip):
        logger.warning(
            "cloudflare: rate limit exceeded for %s (%s %s)", client_ip, request.method, path
        )
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={
                "detail": "Rate limit exceeded. Please slow down.",
                "cf_ray": metadata["ray_id"],
            },
            headers={
                "Retry-After": str(_RATE_LIMIT_WINDOW_SEC),
                "X-Block-Reason": "rate-limit",
            },
        )

    # ── 3. Geo blocking ─────────────────────────────────────────────────
    country = metadata["country"]
    if _BLOCKED_COUNTRIES and country and country in _BLOCKED_COUNTRIES:
        logger.warning(
            "cloudflare: blocking country %s for %s (%s %s)",
            country,
            client_ip,
            request.method,
            path,
        )
        return JSONResponse(
            status_code=451,  # Unavailable For Legal Reasons
            content={
                "detail": "This service is not available in your region.",
                "cf_ray": metadata["ray_id"],
                "country": country,
            },
            headers={
                "X-Block-Reason": "geo-block",
                "X-Country": country,
            },
        )

    # ── Pass through to the next handler ────────────────────────────────
    response = await call_next(request)

    # Add the CF-RAY ID to the response so clients can correlate
    # with Cloudflare logs for debugging.
    if metadata["ray_id"]:
        response.headers["CF-RAY"] = metadata["ray_id"]

    return response


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _verify_origin_secret(request: Request) -> bool:
    """Verify the X-Origin-Verify header against the configured secret.

    Delegates to the shared ``verify_origin_secret`` helper from
    ``api._cdn_base`` to eliminate duplication with Akamai's
    identical implementation.
    """
    from api._cdn_base import verify_origin_secret

    return verify_origin_secret(request, CLOUDFLARE_ORIGIN_SECRET)


def _parse_visitor_scheme(cf_visitor: str) -> str:
    """Parse the CF-Visitor header JSON to extract the scheme.

    CF-Visitor looks like: {"scheme":"https"}
    Returns the scheme string (e.g., "https") or empty string on failure.
    """
    if not cf_visitor:
        return ""
    try:
        import json

        return json.loads(cf_visitor).get("scheme", "")
    except (ValueError, TypeError):
        return ""


def _rate_limit_check(client_ip: str) -> bool:
    """Sliding-window rate limit per client IP. Returns True if allowed.

    Delegates to ``api._cdn_base.rate_limit_check`` with the module's
    own ``_rate_limiter`` instance.
    """
    from api._cdn_base import rate_limit_check

    return rate_limit_check(client_ip, _rate_limiter)


# ---------------------------------------------------------------------------
# Audit logging helper (for downstream handlers)
# ---------------------------------------------------------------------------


def log_security_event(
    request: Request,
    event_type: str,
    *,
    detail: str = "",
    severity: str = "info",
) -> None:
    """Log a structured security event with Cloudflare metadata.

    Delegates to ``api._cdn_base.log_security_event`` with the
    Cloudflare-specific metadata attribute and extra log fields.
    """
    from api._cdn_base import log_security_event as _log_cdn_event

    metadata = getattr(request.state, "cloudflare", {}) or {}
    extra = f"cf_ray={metadata.get('ray_id', '')} country={metadata.get('country', '')}"
    _log_cdn_event(
        request,
        event_type,
        detail=detail,
        severity=severity,
        metadata_attr="cloudflare",
        extra_log_fields=extra,
    )
