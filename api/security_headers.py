"""
api/security_headers.py — Security Headers & Host Validation Middleware.

Implements defense-in-depth HTTP security headers and Host header validation
for all endpoints in the AhmedETAP platform.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

logger = logging.getLogger("api.security_headers")

_HOST_PATTERN = re.compile(r"^[a-zA-Z0-9._\-]+(:\d+)?$")
_IPV6_HOST_PATTERN = re.compile(r"^\[[\da-fA-F:]+\](:\d+)?$")

# SECURITY (F-6d26745c19): syntactic validation alone accepts ANY
# attacker-chosen authority, which is then reflected into the HTTPS-redirect
# Location (open-redirect / cache-poisoning primitive behind proxies that
# forward the client Host, as the shipped docker/nginx.conf does). The
# middleware therefore validates Host against an explicit allow-list:
#   ETAP_ALLOWED_HOSTS   — comma-separated host authorities (optionally with
#                          port, e.g. "etap-ai-work.vercel.app,api.example.com:8443").
#   ETAP_PUBLIC_BASE_URL — optional canonical base URL used to construct the
#                          HTTPS redirect instead of the request Host.
# Strict production (production/prod/prd) FAILS CLOSED: when the allow-list
# is empty, no Host can be validated and requests are rejected until
# operators configure ETAP_ALLOWED_HOSTS.
_ALLOWED_HOSTS_ENV = "ETAP_ALLOWED_HOSTS"
_PUBLIC_BASE_URL_ENV = "ETAP_PUBLIC_BASE_URL"


def _get_allowed_hosts() -> frozenset[str]:
    """Parse ETAP_ALLOWED_HOSTS into a normalized lowercase host set."""
    raw = os.environ.get(_ALLOWED_HOSTS_ENV, "")
    hosts: set[str] = set()
    for entry in raw.split(","):
        entry = entry.strip().lower().rstrip(".")
        if entry:
            hosts.add(entry)
    return frozenset(hosts)


def host_is_allowed(host: str, allowed_hosts: frozenset[str]) -> bool:
    """Return True when *host* matches an entry of the allow-list.

    Matching rules (case-insensitive):
      - exact authority match ("example.com:8443" matches a request Host of
        "example.com:8443");
      - when the allow-list entry has no port, the request Host's hostname
        part must match exactly ("example.com" matches "example.com",
        "example.com:80", and IPv6 "[example.com]" forms are compared by
        hostname).
    """
    if not allowed_hosts:
        return False
    candidate = (host or "").strip().lower().rstrip(".")
    if not candidate:
        return False
    if candidate in allowed_hosts:
        return True
    hostname = candidate
    if "]" in candidate:  # IPv6 literal, e.g. "[::1]:8080"
        hostname = candidate.split("]", 1)[0].lstrip("[")
        if hostname in allowed_hosts:
            return True
    elif ":" in candidate:
        hostname = candidate.rsplit(":", 1)[0]
        if hostname in allowed_hosts:
            return True
    return False


def _host_validation_enabled() -> bool:
    """True when the Host allow-list must be enforced.

    Enforced whenever ETAP_ALLOWED_HOSTS is configured; additionally FORCED
    ON in strict production, where an empty allow-list rejects every Host
    (fail-closed) until operators configure the deployment authorities.
    """
    if os.environ.get(_ALLOWED_HOSTS_ENV, "").strip():
        return True
    try:
        from api.environment import is_strict_production_environment

        return is_strict_production_environment()
    except Exception:
        return False


def _validate_host_or_reject(scope: Any) -> JSONResponse | None:
    """Validate the request Host against the allow-list.

    Returns a 400 JSONResponse when the Host is missing/malformed or does not
    match the allow-list; returns None when the request may proceed.
    """
    headers = Headers(scope=scope)
    host = headers.get("host", "")
    if not host or (not _HOST_PATTERN.match(host) and not _IPV6_HOST_PATTERN.match(host)):
        return JSONResponse(
            status_code=400,
            content={"detail": "Invalid Host header"},
        )
    if _host_validation_enabled() and not host_is_allowed(host, _get_allowed_hosts()):
        logger.warning(
            "Rejected request with non-allowlisted Host header: %s",
            host[:100],
        )
        return JSONResponse(
            status_code=400,
            content={"detail": "Invalid Host header"},
        )
    return None


class HostValidationMiddleware:
    """Validate incoming Host headers to mitigate DNS rebinding and Host injection attacks.

    Hosts are checked against the ETAP_ALLOWED_HOSTS allow-list (strict
    production fails closed when it is unset) in addition to the syntactic
    pattern check.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            response = _validate_host_or_reject(scope)
            if response is not None:
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


_HSTS_MAX_AGE = os.environ.get("HSTS_MAX_AGE", "31536000")
_X_FRAME_OPTIONS = os.environ.get("X_FRAME_OPTIONS", "SAMEORIGIN")
_DEFAULT_PERMISSIONS_POLICY = "geolocation=(), microphone=(self), camera=()"


def _get_permissions_policy() -> str:
    """Return configured Permissions-Policy, allowing mic on same-origin for voice control."""
    override = os.environ.get("PERMISSIONS_POLICY_OVERRIDE", "").strip()
    return override if override else _DEFAULT_PERMISSIONS_POLICY


class SecurityHeadersMiddleware:
    """Inject strict security headers into all HTTP responses.

    Implemented as pure ASGI middleware to maintain full compatibility with
    SSE (StreamingResponse) and WebSockets without memory buffering.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if os.environ.get("ENFORCE_HTTPS", "false").lower() in ("true", "1"):
            req_headers = Headers(scope=scope)
            proto = req_headers.get("x-forwarded-proto", scope.get("scheme", "http"))
            if proto == "http":
                host = req_headers.get("host", "localhost")
                # SECURITY (F-6d26745c19): never echo an attacker-chosen Host
                # into the Location header. Reject hosts that fail the
                # allow-list, and prefer the configured canonical base URL
                # (ETAP_PUBLIC_BASE_URL) when set.
                reject = _validate_host_or_reject(scope)
                if reject is not None:
                    await reject(scope, receive, send)
                    return
                path = scope.get("raw_path", b"").decode("latin-1")
                query = scope.get("query_string", b"").decode("latin-1")
                base_url = os.environ.get(_PUBLIC_BASE_URL_ENV, "").strip().rstrip("/")
                redirect_url = f"{base_url}{path}" if base_url else f"https://{host}{path}"
                if query:
                    redirect_url = f"{redirect_url}?{query}"
                response = JSONResponse(
                    status_code=301,
                    headers={
                        "Location": redirect_url,
                        "Strict-Transport-Security": f"max-age={_HSTS_MAX_AGE}; includeSubDomains; preload",
                    },
                    content={"detail": "HTTPS required"},
                )
                await response(scope, receive, send)
                return

        async def send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                # FIX-RC5: HSTS يُرسَل فقط عبر HTTPS — إرساله عبر HTTP يلوّث سجلات التطوير
                # ويمكن أن يُثبّت HSTS على localhost لمدة سنة كاملة.
                is_https = (
                    scope.get("scheme", "http") == "https"
                    or any(
                        k == b"x-forwarded-proto" and v == b"https"
                        for k, v in scope.get("headers", [])
                    )
                )
                if is_https:
                    headers["Strict-Transport-Security"] = (
                        f"max-age={_HSTS_MAX_AGE}; includeSubDomains; preload"
                    )
                if "x-content-type-options" not in headers:
                    headers["X-Content-Type-Options"] = "nosniff"
                if "x-frame-options" not in headers:
                    headers["X-Frame-Options"] = _X_FRAME_OPTIONS
                if "permissions-policy" not in headers:
                    headers["Permissions-Policy"] = _get_permissions_policy()
                if "referrer-policy" not in headers:
                    headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                if "content-security-policy" not in headers:
                    headers["Content-Security-Policy"] = (
                        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                        "img-src 'self' data:; font-src 'self'; connect-src 'self' wss: https:; "
                        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
                    )
            await send(message)

        await self.app(scope, receive, send_with_headers)


_SecurityHeadersMiddleware = SecurityHeadersMiddleware
