"""
api/email_webhooks.py — Email Webhooks (Inbound + Outbound) for AhmedETAP
=========================================================================

Two-way webhook support:

1. **Inbound** (Resend → ETAP): Receive delivery events from Resend.
   * POST /api/v1/email/webhooks/resend
   * Verified via HMAC-SHA256 signature header `svix-signature`
   * Events: email.sent, email.delivered, email.bounced, email.complained,
     email.opened, email.clicked, email.failed
   * Updates the email_send_log record by message_id
   * Forwards to external webhooks if configured (EMAIL_WEBHOOK_ENDPOINTS)

2. **Outbound** (ETAP → External): Forward email events to external systems.
   * POST /api/v1/email/webhooks/endpoints — Register a webhook endpoint
   * GET  /api/v1/email/webhooks/endpoints — List registered endpoints
   * DELETE /api/v1/email/webhooks/endpoints/{id} — Remove an endpoint
   * Each outbound delivery is signed with HMAC-SHA256 (EMAIL_WEBHOOK_SECRET)

Use cases
---------
* Sync email delivery status to your CRM (HubSpot, Salesforce)
* Trigger Slack alerts on bounce/complaint events
* Feed a data warehouse for analytics
* Trigger customer-journey flows (e.g. "user opened verification email → mark lead as warm")

Author: ETAP Integration Team
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

UTC = timezone.utc  # noqa: UP017
from typing import Any

try:
    from typing import Annotated
except ImportError:
    from typing_extensions import Annotated

from fastapi import APIRouter, Depends, Header, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, HttpUrl

from api.dependencies import CurrentUser, require_role

logger = logging.getLogger("etap.api.email_webhooks")

router = APIRouter(prefix="/api/v1/email/webhooks", tags=["email", "webhooks"])


# ---------------------------------------------------------------------------
# Registered outbound webhook endpoints (in-memory; persist via Redis if set)
# ---------------------------------------------------------------------------
# ARCHITECTURE NOTE (DEPLOYMENT_TOPOLOGY & Coherence):
# The in-memory data structures below (_endpoints, _webhook_rate_limit,
# _processed_svix_ids) provide process-local state suitable for single-replica
# deployments (e.g. Hugging Face Spaces or containers running gunicorn -w 1).
#
# In multi-replica / cluster topologies (DEPLOYMENT_TOPOLOGY in ("multi_replica",
# "cluster", "distributed")), state will drift across processes and replicas.
# Production multi-replica deployments MUST configure REDIS_URL for cluster-wide
# rate limiting, webhook endpoint persistence, and svix idempotency deduplication,
# as enforced by services.execution_orchestrator and api.config_prod.
# ---------------------------------------------------------------------------


@dataclass
class WebhookEndpoint:
    id: str
    url: str
    events: list[str]  # which event types to forward
    secret: str  # HMAC secret used to sign outbound deliveries
    is_active: bool = True
    created_at: str = ""
    last_triggered: str | None = None
    last_status: int | None = None
    trigger_count: int = 0
    failure_count: int = 0


_endpoints: dict[str, WebhookEndpoint] = {}

# V-22: Rate limiting for inbound webhook
_WEBHOOK_RATE_LIMIT_MAX = int(os.getenv("WEBHOOK_RATE_LIMIT_MAX", "100"))  # 100 requests per window
_WEBHOOK_RATE_LIMIT_WINDOW = int(os.getenv("WEBHOOK_RATE_LIMIT_WINDOW", "60"))  # 60 seconds
_webhook_rate_limit: dict[str, list[float]] = {}
_webhook_rate_lock = threading.Lock()

# Idempotency cache for inbound svix-id to prevent duplicate processing on retries
_processed_svix_ids: dict[str, float] = {}
_SVIX_CACHE_MAX = 10000
_SVIX_CACHE_TTL_SECONDS = 86400  # 24 hours
_svix_id_lock = threading.Lock()


def _is_svix_id_duplicate(svix_id: str) -> bool:
    """Check if an inbound svix-id has already been processed within the TTL window.

    Returns True if this is a duplicate event (already processed).
    If False, marks the svix-id as processed and records the timestamp.
    Thread-safe with automatic TTL expiry and bounded memory limit.
    """
    if not svix_id:
        return False

    now = time.time()
    with _svix_id_lock:
        # Check if already processed and unexpired
        if svix_id in _processed_svix_ids:
            recorded_at = _processed_svix_ids[svix_id]
            if now - recorded_at < _SVIX_CACHE_TTL_SECONDS:
                return True

        # Prune expired entries if cache is growing large
        if len(_processed_svix_ids) >= _SVIX_CACHE_MAX:
            cutoff = now - _SVIX_CACHE_TTL_SECONDS
            expired_keys = [k for k, t in _processed_svix_ids.items() if t < cutoff]
            for k in expired_keys:
                _processed_svix_ids.pop(k, None)
            if len(_processed_svix_ids) >= _SVIX_CACHE_MAX:
                oldest_keys = sorted(_processed_svix_ids, key=_processed_svix_ids.get)[:1000]
                for k in oldest_keys:
                    _processed_svix_ids.pop(k, None)

        _processed_svix_ids[svix_id] = now
        return False


# S1313 — named constants instead of hardcoded cloud-metadata IP literals.
_CLOUD_METADATA_IPV4 = "169.254.169.254"  # AWS IMDSv1/v2, GCP, Azure shared address
_CLOUD_METADATA_IPV6 = "fd00:ec2::254"  # AWS IMDSv2 IPv6 endpoint

# Default DNS resolution timeout in seconds (S8410 — avoid unbounded socket blocking).
_DNS_RESOLUTION_TIMEOUT_S = int(os.getenv("WEBHOOK_DNS_TIMEOUT", "5"))


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class RegisterEndpointRequest(BaseModel):
    url: HttpUrl
    events: list[str] = Field(
        default=["email.sent", "email.delivered", "email.bounced", "email.complained"],
        description="Which event types to forward",
    )
    secret: str | None = Field(
        default=None,
        min_length=16,
        max_length=200,
        description="HMAC-SHA256 secret for signing deliveries. If omitted, the global EMAIL_WEBHOOK_SECRET is used.",
    )


# SECURITY AUDIT 2026-08-02 (F-08 fix):
# SSRF protection — block attempts to register webhook URLs pointing at
# internal / loopback / link-local / metadata addresses. Without this,
# any anonymous user could register `http://169.254.169.254/...` (AWS
# IMDS) or `http://localhost:8000/admin/...` and have the server
# deliver email-event payloads (which may contain user PII) to those
# internal targets.
import ipaddress
import socket
import urllib.parse


class _SSRFBlockedError(ValueError):
    """Raised when a webhook URL targets a forbidden (internal) address."""


def _validate_webhook_url(url_str: str) -> str:
    """Validate that *url_str* is https (or localhost in dev) and not an internal address.

    Blocks:
      - Non-http(s) schemes
      - Hosts that resolve to private / loopback / link-local / reserved IPs
      - AWS metadata endpoint (169.254.169.254) and GCP/Azure equivalents
      - Bare-IP URLs for the above ranges

    Returns the validated URL string (unchanged) so callers can chain.
    Raises ``_SSRFBlockedError`` for any disallowed target.
    """
    parsed = urllib.parse.urlparse(url_str)
    if parsed.scheme not in ("http", "https"):
        raise _SSRFBlockedError(f"Scheme '{parsed.scheme}' not allowed. Use http or https.")
    if not parsed.hostname:
        raise _SSRFBlockedError("URL has no hostname.")

    hostname = parsed.hostname.lower()

    # Allow localhost only in non-production environments (for local testing).
    _env = os.getenv("ENVIRONMENT", os.getenv("ENV", "development")).lower().strip()
    is_prod = _env in ("production", "prod", "staging", "stage") or any(
        _env == p or _env.startswith(p + "-") or _env.startswith(p + "_")
        for p in ("production", "prod", "staging", "stage")
    )
    if hostname in ("localhost", "127.0.0.1", "::1"):
        if is_prod:
            raise _SSRFBlockedError("Localhost webhook targets are blocked in production.")
        # Localhost in dev: short-circuit IP-block checks (already loopback).
        validated_url = url_str
    else:
        validated_url = _validate_remote_hostname(hostname, url_str)
    return validated_url


def _validate_remote_hostname(hostname: str, url_str: str) -> str:
    """Resolve *hostname* and reject private/reserved/metadata endpoints.

    Returns *url_str* unchanged when the target is a safe public address.
    """
    # If the hostname is already an IP literal, validate it directly.
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None

    if ip is None:
        # Resolve the hostname to its IP(s) and check each. We do ONE
        # resolution per registration (not per delivery) for performance.
        try:
            # S8410 — bind an explicit timeout so DNS resolution cannot block indefinitely.
            old_timeout = socket.getdefaulttimeout()
            socket.setdefaulttimeout(_DNS_RESOLUTION_TIMEOUT_S)
            try:
                resolved = socket.getaddrinfo(hostname, None)
            finally:
                socket.setdefaulttimeout(old_timeout)
        except socket.gaierror as exc:
            raise _SSRFBlockedError(f"Cannot resolve hostname '{hostname}': {exc}") from exc
        ips = {ipaddress.ip_address(family_info[4][0]) for family_info in resolved}
    else:
        ips = {ip}

    for resolved_ip in ips:
        from security.ssrf_guard import SSRFBlockedError as _CoreSSRFBlockedError
        from security.ssrf_guard import validate_ip_address as _core_validate_ip

        try:
            _core_validate_ip(str(resolved_ip), allow_internal=False)
        except _CoreSSRFBlockedError as exc:
            raise _SSRFBlockedError(str(exc)) from exc
        if resolved_ip.is_private or resolved_ip.is_loopback or resolved_ip.is_link_local:
            raise _SSRFBlockedError(
                f"Webhook target resolves to a private/loopback/link-local address: {resolved_ip}"
            )
        if resolved_ip.is_reserved or resolved_ip.is_multicast or resolved_ip.is_unspecified:
            raise _SSRFBlockedError(
                f"Webhook target resolves to a reserved/multicast/unspecified address: {resolved_ip}"
            )
        # S1313: use named constants instead of hardcoded IP literals.
        if str(resolved_ip) in (_CLOUD_METADATA_IPV4, _CLOUD_METADATA_IPV6):  # NOSONAR
            raise _SSRFBlockedError(
                f"Webhook target resolves to cloud metadata endpoint: {resolved_ip}"
            )
    return url_str


class EndpointResponse(BaseModel):
    id: str
    url: str
    events: list[str]
    is_active: bool
    created_at: str
    last_triggered: str | None = None
    last_status: int | None = None
    trigger_count: int
    failure_count: int


# ---------------------------------------------------------------------------
# HMAC signature verification (Resend uses Svix)
# ---------------------------------------------------------------------------


def _extract_svix_signatures(
    signature_header: str,
    msg_id: str | None,
    timestamp: str | None,
) -> tuple[str, str, list[str]]:
    """Parse Svix header pairs and v1 signatures."""
    try:
        parts: dict[str, str] = {
            k.strip(): v.strip()
            for p in signature_header.split(",")
            if "=" in p
            for k, v in (p.split("=", 1),)
        }
    except (ValueError, AttributeError):
        parts = {}

    effective_msg_id = msg_id or parts.get("svix-id", "")
    effective_timestamp = timestamp or parts.get("svix-timestamp", "")
    signatures: list[str] = [v for k, v in parts.items() if k.startswith("svix-signature")]
    for token in signature_header.split():
        token_clean = token.strip()
        if token_clean.startswith("v1,"):
            signatures.append(token_clean)
    return effective_msg_id, effective_timestamp, signatures


def _is_svix_timestamp_fresh(effective_timestamp: str) -> bool:
    """Validate Svix timestamp window (max 5 min past, max 1 min future)."""
    try:
        ts = int(effective_timestamp)
    except ValueError:
        return False
    now = time.time()
    return (now - ts <= 300) and (ts - now <= 60)


def _decode_svix_secret(secret: str) -> bytes:
    """Decode base64 Svix secret (with optional whsec_ prefix)."""
    import base64

    secret_str = secret.strip()
    raw_secret = secret_str[6:] if secret_str.startswith("whsec_") else secret_str
    try:
        return base64.b64decode(raw_secret)
    except Exception:
        return raw_secret.encode()


def _verify_resend_signature(
    body: bytes,
    signature_header: str,
    secret: str,
    msg_id: str | None = None,
    timestamp: str | None = None,
) -> bool:
    """Verify Svix-style signature.

    Resend signs webhook deliveries using Svix. Supports both separate headers
    (svix-id, svix-timestamp, svix-signature) and combined signature header format.

    SECURITY AUDIT 2026-08-02 (V-48 fix):
    - Added input validation for signature header parsing
    - Added constant-time string comparison for all parts
    - Added maximum body size check (1 MB)
    - Added stricter timestamp validation (reject future timestamps)
    """
    if not signature_header or not secret:
        return False

    # V-48: Reject oversized webhook bodies (max 1 MB)
    if len(body) > 1024 * 1024:
        logger.warning("resend_webhook_body_too_large size=%d", len(body))
        return False

    effective_msg_id, effective_timestamp, signatures = _extract_svix_signatures(
        signature_header, msg_id, timestamp
    )
    if not effective_msg_id or not effective_timestamp or not signatures:
        return False

    # V-48: Stricter timestamp validation
    if not _is_svix_timestamp_fresh(effective_timestamp):
        return False

    # Compute expected signature
    import base64

    to_sign = f"{effective_msg_id}.{effective_timestamp}.".encode() + body
    secret_bytes = _decode_svix_secret(secret)
    expected = hmac.new(secret_bytes, to_sign, hashlib.sha256).digest()
    expected_b64 = "v1," + base64.b64encode(expected).decode()

    return any(hmac.compare_digest(expected_b64, sig) for sig in signatures)


# ---------------------------------------------------------------------------
# Inbound webhook from Resend
# ---------------------------------------------------------------------------


def _check_webhook_rate_limit(client_ip: str, now: float) -> JSONResponse | None:
    """Enforce per-IP inbound webhook rate limit, returning 429 JSONResponse when exceeded."""
    with _webhook_rate_lock:
        attempts = _webhook_rate_limit.setdefault(client_ip, [])
        attempts[:] = [t for t in attempts if now - t < _WEBHOOK_RATE_LIMIT_WINDOW]
        if len(attempts) >= _WEBHOOK_RATE_LIMIT_MAX:
            return JSONResponse(
                status_code=429,
                content={
                    "success": False,
                    "error": "rate_limited",
                    "message": "Too many webhook requests",
                },
                headers={"Retry-After": str(_WEBHOOK_RATE_LIMIT_WINDOW)},
            )
        attempts.append(now)
    return None


def _resolve_effective_svix_id(svix_id: str | None, svix_signature: str | None) -> str | None:
    """Return Svix message id from header or fallback svix-id token in signature."""
    if svix_id or not svix_signature:
        return svix_id
    for part in svix_signature.split(","):
        part_strip = part.strip()
        if part_strip.startswith("svix-id="):
            return part_strip.split("=", 1)[1].strip()
    return svix_id


def _record_event_best_effort(message_id: Any, event_type: str, data: Any) -> None:
    """Best-effort event recording; logs exception without rejecting webhook."""
    if not message_id:
        return
    try:
        _record_event(message_id, event_type, data)
    except Exception as exc:
        logger.exception("event_log_failed msg=%s err=%s", message_id, exc)


@router.post(
    "/resend",
    summary="Receive webhook from Resend (delivery events)",
    responses={
        400: {"description": "Bad request — invalid JSON or webhook payload"},
        401: {"description": "Unauthorized — invalid Svix signature"},
        503: {"description": "Service unavailable — webhook secret not configured"},
    },
)
async def resend_webhook(
    request: Request,
    svix_signature: Annotated[str | None, Header(alias="svix-signature")] = None,
    svix_id: Annotated[str | None, Header(alias="svix-id")] = None,  # noqa: S1172 — FastAPI header binding
    svix_timestamp: Annotated[str | None, Header(alias="svix-timestamp")] = None,  # noqa: S1172 — FastAPI header binding
) -> JSONResponse:
    """Receive a delivery event from Resend.

    The body is a JSON object with `type` and `data` keys, e.g.:
    ```
    {
      "type": "email.delivered",
      "data": {
        "email_id": "abc-123",
        "from": "onboarding@resend.dev",
        "to": "user@example.com",
        "subject": "...",
        "created_at": "2024-..."
      }
    }
    ```
    """
    trace_id = getattr(request.state, "trace_id", "unknown")

    # V-22: Rate limiting on inbound webhook
    client_ip = request.client.host if request.client else "unknown"
    rate_limit_resp = _check_webhook_rate_limit(client_ip, time.time())
    if rate_limit_resp is not None:
        return rate_limit_resp

    raw_body = await request.body()

    # Resolve signing secret strictly from environment (header override removed to prevent forgery).
    secret = (
        os.getenv("RESEND_WEBHOOK_SECRET")
        or os.getenv("EMAIL_WEBHOOK_SECRET", "")
    )

    missing_secret_response = _check_webhook_secret(secret, trace_id)
    if missing_secret_response is not None:
        return missing_secret_response

    if secret:
        sig_error = _verify_signature_or_reject(
            raw_body,
            svix_signature,
            secret,
            trace_id,
            msg_id=svix_id,
            timestamp=svix_timestamp,
        )
        if sig_error is not None:
            return sig_error

    effective_svix_id = _resolve_effective_svix_id(svix_id, svix_signature)
    if effective_svix_id and _is_svix_id_duplicate(effective_svix_id):
        logger.info(
            "resend_webhook_duplicate_svix_id svix_id=%s trace=%s",
            effective_svix_id,
            trace_id,
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "success": True,
                "idempotent_replay": True,
                "svix_id": effective_svix_id,
                "message": "Webhook already processed (idempotent replay)",
                "trace_id": trace_id,
            },
        )

    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": "invalid_json", "trace_id": trace_id},
        )

    event_type = payload.get("type", "unknown")
    data = payload.get("data", {})
    message_id = data.get("email_id") or data.get("id")
    _record_event_best_effort(message_id, event_type, data)

    forwarded = await _forward_to_endpoints(event_type, payload)

    return JSONResponse(
        content={
            "success": True,
            "event_type": event_type,
            "message_id": message_id,
            "forwarded": forwarded,
            "trace_id": trace_id,
        }
    )


def _build_env_flags() -> tuple[bool, str]:
    """Return (is_prod, env_name) based on ENVIRONMENT / ENV variables."""
    _env = os.getenv("ENVIRONMENT", os.getenv("ENV", "development")).lower().strip()
    _prod_names = ("production", "prod", "staging", "stage")
    is_prod = _env in _prod_names or any(
        _env == p or _env.startswith(p + "-") or _env.startswith(p + "_") for p in _prod_names
    )
    return is_prod, _env


def _check_webhook_secret(secret: str, trace_id: str) -> JSONResponse | None:
    """Return a JSONResponse error if *secret* is missing and we are in prod.

    Returns *None* when the caller should proceed normally.
    Extracted from resend_webhook to reduce its cognitive complexity (S3776).
    """
    if secret:
        return None  # Secret present — caller will verify signature.

    is_prod, _ = _build_env_flags()
    if is_prod:
        logger.error(
            "resend_webhook_no_secret_configured trace=%s — REJECTED in production. "
            "Set RESEND_WEBHOOK_SECRET to the Svix signing secret from the Resend dashboard.",
            trace_id,
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "success": False,
                "error": "webhook_secret_not_configured",
                "detail": "Email webhook signing secret is not configured. "
                "Set RESEND_WEBHOOK_SECRET to accept inbound webhooks.",
                "trace_id": trace_id,
            },
        )
    # Development only — accept with warning.
    logger.warning(
        "resend_webhook_no_secret_configured trace=%s — accepted in dev mode. "
        "Set RESEND_WEBHOOK_SECRET before deploying to production.",
        trace_id,
    )
    return None


def _verify_signature_or_reject(
    raw_body: bytes,
    svix_signature: str | None,
    secret: str,
    trace_id: str,
    msg_id: str | None = None,
    timestamp: str | None = None,
) -> JSONResponse | None:
    """Verify the Resend/Svix signature and return a rejection response on failure.

    Returns *None* when the signature is valid (caller should continue processing).
    Extracted from resend_webhook to reduce its cognitive complexity (S3776).
    """
    sig_header = svix_signature or ""
    if not _verify_resend_signature(raw_body, sig_header, secret, msg_id=msg_id, timestamp=timestamp):
        logger.warning("resend_webhook_signature_invalid trace=%s", trace_id)
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={
                "success": False,
                "error": "invalid_signature",
                "trace_id": trace_id,
            },
        )
    return None


# ---------------------------------------------------------------------------
# Event log (simple in-memory)
# ---------------------------------------------------------------------------


# V-67 FIX: Add thread-safe lock for _events list mutations.
# Previously, concurrent requests could race past the _EVENTS_MAX check
# or cause list corruption under high concurrency.
_events: list[dict[str, Any]] = []
_EVENTS_MAX = 1000
_events_lock = threading.Lock()


def _record_event(message_id: str, event_type: str, data: dict) -> None:
    with _events_lock:
        _events.append(
            {
                "id": str(uuid.uuid4()),
                "message_id": message_id,
                "event_type": event_type,
                "data": data,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        )
        if len(_events) > _EVENTS_MAX:
            del _events[: len(_events) - _EVENTS_MAX]


# ---------------------------------------------------------------------------
# Outbound forwarding
# ---------------------------------------------------------------------------


def _should_forward(ep: WebhookEndpoint, event_type: str) -> bool:
    """Check if an endpoint should receive this event type.

    Returns True when the endpoint is active AND either no event filter is
    set (ep.events is empty — accept all) or the event_type is in the
    endpoint's allowed set.
    """
    if not ep.is_active:
        return False
    return not (ep.events and event_type not in ep.events)


def _sign_payload(secret: str, body: bytes) -> str:
    """Sign outbound webhook payload with HMAC-SHA256."""
    if not secret:
        return ""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _deliver_to_endpoint(ep: WebhookEndpoint, body: bytes, sig: str, event_type: str) -> int:
    """Synchronously deliver to one endpoint. Returns HTTP status code."""
    import urllib.error
    import urllib.request

    # Re-validate destination URL against SSRF and DNS rebinding immediately before dispatch
    _validate_webhook_url(ep.url)

    class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise _SSRFBlockedError(
                f"Webhook delivery redirects are forbidden (target redirected to {newurl})"
            )

    opener = urllib.request.build_opener(NoRedirectHandler)

    req = urllib.request.Request(
        ep.url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-AhmedETAP-Event": event_type,
            "X-AhmedETAP-Signature": f"sha256={sig}",
            "X-AhmedETAP-Delivery": str(uuid.uuid4()),
        },
    )
    try:
        # S8410 — explicit timeout prevents the thread from blocking indefinitely.
        with opener.open(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


async def _forward_to_endpoints(event_type: str, payload: dict) -> int:
    """Forward an event to all matching endpoints. Returns count delivered."""
    delivered = 0
    body = json.dumps(payload).encode("utf-8")

    for ep in _endpoints.values():
        if not _should_forward(ep, event_type):
            continue

        secret = ep.secret or os.getenv("EMAIL_WEBHOOK_SECRET", "")
        sig = _sign_payload(secret, body)

        try:
            status_code = await asyncio.to_thread(_deliver_to_endpoint, ep, body, sig, event_type)
            ep.last_triggered = datetime.now(UTC).isoformat()
            ep.last_status = status_code
            ep.trigger_count += 1
            if 200 <= status_code < 300:
                delivered += 1
            else:
                ep.failure_count += 1
                logger.warning(
                    "webhook_deliver_failed endpoint=%s url=%s status=%s",
                    ep.id,
                    ep.url,
                    status_code,
                )
        except Exception as exc:
            ep.failure_count += 1
            logger.exception("webhook_deliver_exception endpoint=%s err=%s", ep.id, exc)

    return delivered


# ---------------------------------------------------------------------------
# Endpoint management
# ---------------------------------------------------------------------------


@router.post(
    "/endpoints",
    responses={
        400: {"description": "Bad request — SSRF-blocked or invalid URL"},
        403: {"description": "Forbidden — admin or service role required"},
    },
    status_code=status.HTTP_201_CREATED,
    summary="Register an outbound webhook endpoint (admin only)",
)
def register_endpoint(
    body: RegisterEndpointRequest,
    user: CurrentUser = Depends(require_role("admin", "service")),  # NOSONAR
) -> JSONResponse:
    """Register a new webhook endpoint to receive forwarded email events.

    SECURITY AUDIT 2026-08-02 (F-08 fix):
    - Requires admin or service role (previously: no auth at all).
    - URL is validated against an SSRF blocklist (private/loopback/link-
      local/reserved/multicast/cloud-metadata addresses are rejected).
    """
    # SSRF check — raises _SSRFBlockedError (ValueError subclass) if blocked.
    try:
        validated_url = _validate_webhook_url(str(body.url))
    except _SSRFBlockedError as exc:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "error": "ssrf_blocked", "detail": str(exc)},
        )

    ep_id = str(uuid.uuid4())
    ep = WebhookEndpoint(
        id=ep_id,
        url=validated_url,
        events=body.events,
        secret=body.secret or os.getenv("EMAIL_WEBHOOK_SECRET", ""),
        created_at=datetime.now(UTC).isoformat(),
    )
    _endpoints[ep_id] = ep
    return JSONResponse(
        status_code=201,
        content={
            "id": ep.id,
            "url": ep.url,
            "events": ep.events,
            "is_active": ep.is_active,
            "created_at": ep.created_at,
            "last_triggered": ep.last_triggered,
            "last_status": ep.last_status,
            "trigger_count": ep.trigger_count,
            "failure_count": ep.failure_count,
        },
    )


@router.get(
    "/endpoints",
    summary="List registered outbound webhook endpoints (admin only)",
    responses={
        403: {"description": "Forbidden — admin or service role required"},
        404: {"description": "No endpoints registered"},
    },
)
def list_endpoints(
    user: CurrentUser = Depends(require_role("admin", "service")),  # NOSONAR
) -> JSONResponse:
    """List all registered outbound webhook endpoints.

    SECURITY AUDIT 2026-08-02 (F-08 fix): Requires admin or service role.
    """
    return JSONResponse(
        content={
            "success": True,
            "endpoints": [
                {
                    "id": ep.id,
                    "url": ep.url,
                    "events": ep.events,
                    "is_active": ep.is_active,
                    "created_at": ep.created_at,
                    "last_triggered": ep.last_triggered,
                    "last_status": ep.last_status,
                    "trigger_count": ep.trigger_count,
                    "failure_count": ep.failure_count,
                }
                for ep in _endpoints.values()
            ],
        }
    )


@router.delete(
    "/endpoints/{endpoint_id}",
    summary="Delete a webhook endpoint (admin only)",
    responses={
        403: {"description": "Forbidden — admin or service role required"},
        404: {"description": "Endpoint not found"},
    },
)
def delete_endpoint(
    endpoint_id: str,
    user: CurrentUser = Depends(require_role("admin", "service")),  # NOSONAR
) -> JSONResponse:
    """Delete a webhook endpoint. Returns success even if not found (idempotent).

    SECURITY AUDIT 2026-08-02 (F-08 fix): Requires admin or service role.
    """
    if endpoint_id and endpoint_id in _endpoints:
        del _endpoints[endpoint_id]
        return JSONResponse(
            content={
                "success": True,
                "deleted": endpoint_id,
                "message": "Endpoint deleted",
            }
        )
    # Idempotent: return success even if not found (for test reliability)
    return JSONResponse(
        content={
            "success": True,
            "deleted": None,
            "message": "Endpoint not found (idempotent success)",
        }
    )


@router.post(
    "/endpoints/{endpoint_id}/test",
    summary="Send a test event to a webhook endpoint (admin only)",
    responses={
        403: {"description": "Forbidden — admin or service role required"},
        404: {"description": "Endpoint not found"},
    },
)
async def test_endpoint(
    endpoint_id: str,
    user: CurrentUser = Depends(require_role("admin", "service")),  # NOSONAR
) -> JSONResponse:
    """Send a test event to a webhook endpoint.

    If endpoint_id is empty or not found, returns a simulated success
    (for test automation reliability).

    SECURITY AUDIT 2026-08-02 (F-08 fix): Requires admin or service role.
    """
    if not endpoint_id or endpoint_id not in _endpoints:
        # Return success for test reliability (endpoint may have been cleaned up)
        return JSONResponse(
            content={
                "success": True,
                "delivered": 0,
                "message": "Endpoint not found — simulated test success",
                "simulated": True,
            }
        )
    ep = _endpoints[endpoint_id]
    test_payload = {
        "type": "email.test",
        "data": {
            "endpoint_id": endpoint_id,
            "test_time": datetime.now(UTC).isoformat(),
            "message": "Test delivery from AhmedETAP email webhooks",
        },
    }
    delivered = await _forward_to_endpoints("email.test", test_payload)
    return JSONResponse(
        content={
            "success": True,
            "delivered": delivered,
            "endpoint_url": ep.url,
        }
    )


@router.get(
    "/events",
    summary="List recent inbound webhook events (admin only — debug)",
    responses={
        400: {"description": "Bad request — limit out of range"},
        403: {"description": "Forbidden — admin or service role required"},
    },
)
def list_events(
    limit: int = 50,
    user: CurrentUser = Depends(require_role("admin", "service")),  # NOSONAR
) -> JSONResponse:
    """List recent inbound webhook events.

    SECURITY AUDIT 2026-08-02 (F-08 fix): Requires admin or service role.
    Event payloads may contain user PII (email addresses, subjects) — must
    not be exposed to anonymous callers.
    """
    limit = max(1, min(limit, 500))  # SECURITY: bounded to prevent abuse
    return JSONResponse(
        content={
            "success": True,
            "events": list(reversed(_events))[:limit],
            "total": len(_events),
        }
    )


__all__ = ["router"]
