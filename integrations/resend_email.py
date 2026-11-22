"""
integrations/resend_email.py — Resend Email Client for AhmedETAP
===============================================================

Async wrapper around the Resend HTTP API for transactional email delivery.

Features
--------
* Pure-stdlib HTTP client (no extra dependency — uses stdlib httpx-async
  if available, falls back to urllib for HF Space cpu-basic).
* Template rendering via ``templates/emails/*.html`` (Jinja2-style placeholders).
* Per-recipient rate-limit guard (prevents resend-storms).
* Structured logging + structured error handling.
* Domain auto-detection: uses ``RESEND_FROM_EMAIL`` if a custom domain is
  verified, otherwise falls back to ``onboarding@resend.dev`` (Resend's
  shared testing sender — useful for HF Space without verified domain).

Endpoints used
--------------
* POST https://api.resend.com/emails  — send email
  (the API key is restricted to this endpoint — that's fine)

Environment variables
---------------------
RESEND_API_KEY          — Required. Your Resend API key (re_...)
RESEND_FROM_EMAIL       — Optional. Verified sender (default: onboarding@resend.dev)
RESEND_FROM_NAME        — Optional. Sender display name (default: "AhmedETAP")
RESEND_REPLY_TO         — Optional. Reply-to address
RESEND_TIMEOUT_SECONDS  — Optional. HTTP timeout (default: 15)
RESEND_MAX_RETRIES      — Optional. Retry count on 5xx (default: 3)
RESEND_ENABLED          — Optional. Master switch (default: true if API key set)

Usage
-----
    from integrations.resend_email import resend_client, EmailParams

    await resend_client.send(EmailParams(
        to="user@example.com",
        subject="Your verification code",
        html="<h1>Code: 123456</h1>",
    ))

Author: ETAP Integration Team
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from email.utils import formataddr
from typing import Any

logger = logging.getLogger("etap.resend")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

RESEND_API_URL = "https://api.resend.com/emails"

# Resend's shared testing sender — works without domain verification
# but is rate-limited (≈ 100 emails/day to any single recipient).
DEFAULT_FROM_EMAIL = "onboarding@resend.dev"
DEFAULT_FROM_NAME = "AhmedETAP"

# Per-recipient rate limit (avoid accidental storms during incidents).
# Default: max 10 emails / 60 seconds per recipient.
RATE_LIMIT_MAX_EMAILS = int(os.getenv("RESEND_RATE_LIMIT_MAX", "10"))
RATE_LIMIT_WINDOW_SEC = int(os.getenv("RESEND_RATE_LIMIT_WINDOW", "60"))


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class EmailParams:
    """Parameters for a single email send."""

    to: str | list[str]
    subject: str
    html: str | None = None
    text: str | None = None
    from_email: str | None = None
    from_name: str | None = None
    reply_to: str | None = None
    cc: list[str] | None = None
    bcc: list[str] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    tags: list[dict[str, str]] = field(default_factory=list)
    # Internal: set by client
    _attempt: int = 0


@dataclass
class EmailResult:
    """Result of an email send attempt."""

    success: bool
    message_id: str | None = None
    error: str | None = None
    status_code: int | None = None
    raw_response: dict[str, Any] | None = None
    elapsed_ms: int = 0


class ResendError(Exception):
    """Raised when Resend API returns a non-retryable error."""

    def __init__(self, message: str, status_code: int = 0, raw: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.raw = raw


# ---------------------------------------------------------------------------
# HTTP client (stdlib-first, optional httpx)
# ---------------------------------------------------------------------------

try:
    import httpx  # type: ignore

    _HAS_HTTPX = True
except ImportError:  # pragma: no cover
    _HAS_HTTPX = False


async def _http_post_json(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,  # NOSONAR S7483: transport timeout passed to httpx/urllib client, not asyncio timeout
) -> tuple[int, dict[str, Any]]:
    """POST JSON and return (status_code, json_body)."""
    if _HAS_HTTPX:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=headers, json=payload)
            try:
                body = resp.json()
            except Exception:
                body = {"_raw": resp.text}
            return resp.status_code, body
    # Fallback: use urllib in a thread (asyncio.to_thread)
    import urllib.error
    import urllib.request

    def _sync_post() -> tuple[int, dict[str, Any]]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read().decode("utf-8"))
                return r.status, body
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8"))
            except Exception:
                body = {"_raw": str(e)}
            return e.code, body

    return await asyncio.to_thread(_sync_post)


# ---------------------------------------------------------------------------
# Rate-limit guard (per recipient, in-memory)
# ---------------------------------------------------------------------------


class _RateLimiter:
    """Simple sliding-window rate limiter per recipient."""

    def __init__(self) -> None:
        self._hits: dict[str, list[float]] = {}

    def check(self, recipient: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        window = RATE_LIMIT_WINDOW_SEC
        max_n = RATE_LIMIT_MAX_EMAILS
        hits = self._hits.setdefault(recipient, [])
        # purge old hits
        hits[:] = [t for t in hits if now - t < window]
        if len(hits) >= max_n:
            retry_after = int(window - (now - hits[0])) + 1
            return False, max(retry_after, 1)
        hits.append(now)
        return True, 0


# ---------------------------------------------------------------------------
# Main client
# ---------------------------------------------------------------------------


class ResendEmailClient:
    """Async Resend email client."""

    def __init__(
        self,
        api_key: str | None = None,
        from_email: str | None = None,
        from_name: str | None = None,
        reply_to: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        enabled: bool | None = None,
    ) -> None:
        self._api_key: str | None = api_key
        self._from_email: str = from_email or DEFAULT_FROM_EMAIL
        self._from_name: str = from_name or DEFAULT_FROM_NAME
        self._reply_to: str | None = reply_to
        self._timeout: float = timeout if timeout is not None else 15.0
        self._max_retries: int = max_retries if max_retries is not None else 3
        self._enabled: bool | None = enabled
        self._rate_limiter = _RateLimiter()
        self._is_sandbox_restricted: bool = False
        self._last_error_code: str | None = None
        self._last_error_details: str | None = None

    # -- Configuration ---------------------------------------------------

    def configure(
        self,
        api_key: str | None = None,
        from_email: str | None = None,
        from_name: str | None = None,
        reply_to: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        enabled: bool | None = None,
    ) -> None:
        """Explicit configuration (overrides env vars)."""
        if api_key is not None:
            self._api_key = api_key
        if from_email is not None:
            self._from_email = from_email
        if from_name is not None:
            self._from_name = from_name
        if reply_to is not None:
            self._reply_to = reply_to
        if timeout is not None:
            self._timeout = timeout
        if max_retries is not None:
            self._max_retries = max_retries
        if enabled is not None:
            self._enabled = enabled

    def _load_from_env(self) -> None:
        """Load configuration from environment variables on first use."""
        self._api_key = self._api_key or os.getenv("RESEND_API_KEY", "").strip() or None
        self._from_email = (
            os.getenv("RESEND_FROM_EMAIL", self._from_email).strip() or self._from_email
        )
        self._from_name = os.getenv("RESEND_FROM_NAME", self._from_name).strip() or self._from_name
        self._reply_to = os.getenv("RESEND_REPLY_TO", "").strip() or None
        self._timeout = float(os.getenv("RESEND_TIMEOUT_SECONDS", str(self._timeout)))
        self._max_retries = int(os.getenv("RESEND_MAX_RETRIES", str(self._max_retries)))
        env_enabled = os.getenv("RESEND_ENABLED", "").strip().lower()
        if env_enabled:
            self._enabled = env_enabled in ("1", "true", "yes", "on")

    @property
    def is_enabled(self) -> bool:
        """True if Resend should be used."""
        if self._enabled is None:
            self._load_from_env()
        # Explicit disabled → False
        if self._enabled is False:
            return False
        # Otherwise enabled iff API key is present
        return bool(self._api_key)

    @property
    def from_address(self) -> str:
        """Return the formatted From header value."""
        return formataddr((self._from_name, self._from_email))

    # -- Send ------------------------------------------------------------

    @staticmethod
    def _extract_flow_from_tags(tags: list) -> str:
        """Extract the 'flow' value from email tags."""
        if not tags:
            return "unknown"
        for tag in tags:
            if isinstance(tag, dict) and tag.get("name") == "flow":
                return tag.get("value", "unknown")
        return "unknown"

    @staticmethod
    def _log_send_async(
        recipient: str,
        subject: str,
        flow: str,
        success: bool,
        message_id: str | None,
        error: str | None,
        status_code: int | None,
        elapsed_ms: int,
        tags: list,
    ) -> None:
        """Fire-and-forget async log to email_send_log (best-effort)."""
        try:
            from services.email_send_log import log_email_send

            _log_task = asyncio.create_task(
                log_email_send(
                    recipient=recipient,
                    subject=subject,
                    flow=flow,
                    success=success,
                    message_id=message_id,
                    error=error,
                    status_code=status_code,
                    elapsed_ms=elapsed_ms,
                    tags=tags,
                )
            )
            _log_task.add_done_callback(
                lambda t: t.exception() if not t.cancelled() and t.exception() else None
            )
        except Exception:
            pass  # logging is best-effort

    def _build_payload(self, params: EmailParams, recipients: list[str]) -> dict[str, Any]:
        """Build the Resend API request payload."""
        from_addr = formataddr(
            (params.from_name or self._from_name, params.from_email or self._from_email)
        )
        reply_to = params.reply_to or self._reply_to

        payload: dict[str, Any] = {
            "from": from_addr,
            "to": recipients,
            "subject": params.subject,
        }
        # Add optional fields
        optional_fields = [
            ("html", params.html),
            ("text", params.text),
            ("reply_to", reply_to),
            ("cc", params.cc),
            ("bcc", params.bcc),
            ("headers", params.headers),
            ("tags", params.tags),
        ]
        for key, value in optional_fields:
            if value:
                payload[key] = value
        return payload

    def _handle_success(
        self,
        body: dict,
        recipients: list,
        params: EmailParams,
        attempt: int,
        elapsed: int,
        status: int,
    ) -> EmailResult:
        """Handle a successful (200) API response."""
        logger.info(
            "resend_send_ok id=%s recipient=%s subject=%r attempt=%d ms=%d",
            body.get("id"),
            recipients[0],
            params.subject[:80],
            attempt,
            elapsed,
        )
        result = EmailResult(
            success=True,
            message_id=body.get("id"),
            status_code=status,
            raw_response=body,
            elapsed_ms=elapsed,
        )
        flow = self._extract_flow_from_tags(params.tags)
        self._log_send_async(
            recipient=recipients[0],
            subject=params.subject,
            flow=flow,
            success=True,
            message_id=result.message_id,
            error=None,
            status_code=status,
            elapsed_ms=elapsed,
            tags=params.tags,
        )
        return result

    def _handle_client_error(
        self,
        status: int,
        body: Any,
        recipients: list,
        params: EmailParams,
        elapsed: int,
    ) -> EmailResult:
        """Handle a 4xx (non-retryable) API response."""
        msg = (body.get("message") if isinstance(body, dict) else str(body)) or f"HTTP {status}"
        logger.error("resend_send_4xx status=%s recipient=%s msg=%s", status, recipients[0], msg)

        # Classify sandbox restriction
        is_sandbox = (
            "Invalid `to` field" in msg
            or "Invalid 'to' field" in msg
            or "testing email address" in msg
            or (status == 403 and "restricted" in msg.lower())
        )
        if is_sandbox:
            self._is_sandbox_restricted = True
            self._last_error_code = "resend_sandbox_restricted"
            self._last_error_details = (
                f"Resend sandbox active: {msg}"
            )

        fail_result = EmailResult(
            success=False,
            error=msg,
            status_code=status,
            raw_response=body if isinstance(body, dict) else {"_raw": str(body)},
            elapsed_ms=elapsed,
        )
        flow = self._extract_flow_from_tags(params.tags)
        self._log_send_async(
            recipient=recipients[0],
            subject=params.subject,
            flow=flow,
            success=False,
            message_id=None,
            error=msg,
            status_code=status,
            elapsed_ms=elapsed,
            tags=params.tags,
        )
        return fail_result

    async def send(self, params: EmailParams) -> EmailResult:
        """Send an email via Resend.

        Returns EmailResult. Never raises (errors are returned in result).
        """
        if not self.is_enabled:
            return EmailResult(success=False, error="resend_disabled", status_code=0)

        # Normalize recipients
        recipients = params.to if isinstance(params.to, list) else [params.to]
        if not recipients:
            return EmailResult(success=False, error="no_recipients")

        # Rate-limit check
        allowed, retry_after = self._rate_limiter.check(recipients[0].lower())
        if not allowed:
            logger.warning(
                "resend_rate_limited recipient=%s retry_after=%ds", recipients[0], retry_after
            )
            return EmailResult(success=False, error=f"rate_limited (retry after {retry_after}s)")

        # Build request
        payload = self._build_payload(params, recipients)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        # Send with retries
        return await self._send_with_retries(payload, headers, recipients, params)

    async def _send_with_retries(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
        recipients: list[str],
        params: EmailParams,
    ) -> EmailResult:
        """Execute the HTTP request with retry logic."""
        start = time.monotonic()
        last_error: str | None = None
        last_status: int | None = None
        last_body: dict[str, Any] | None = None

        for attempt in range(1, self._max_retries + 1):
            params._attempt = attempt
            try:
                status, body = await _http_post_json(
                    RESEND_API_URL, headers, payload, self._timeout
                )
                last_status = status
                last_body = body
                elapsed = int((time.monotonic() - start) * 1000)

                # Success
                if status == 200 and isinstance(body, dict) and "id" in body:
                    return self._handle_success(body, recipients, params, attempt, elapsed, status)

                # Client error (4xx) — non-retryable
                if 400 <= status < 500:
                    return self._handle_client_error(status, body, recipients, params, elapsed)

                # Server error (5xx) — retry
                last_error = (
                    body.get("message") if isinstance(body, dict) else str(body)
                ) or f"HTTP {status}"
                logger.warning(
                    "resend_send_5xx status=%s attempt=%d/%d msg=%s",
                    status,
                    attempt,
                    self._max_retries,
                    last_error,
                )

            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
                last_status = 0
                logger.warning(
                    "resend_send_exception attempt=%d/%d err=%s",
                    attempt,
                    self._max_retries,
                    last_error,
                )

            # Exponential backoff
            if attempt < self._max_retries:
                await asyncio.sleep(min(2 ** (attempt - 1), 8))

        return EmailResult(
            success=False,
            error=last_error or "unknown_error",
            status_code=last_status or 0,
            raw_response=last_body,
            elapsed_ms=int((time.monotonic() - start) * 1000),
        )

    async def check_health(self) -> dict[str, Any]:
        """Check email provider status without sending an email (diagnostics).

        Returns:
            dict with 'status': 'ok' | 'invalid_key' | 'disabled' | 'error' | 'sandbox_restricted',
                      'provider': 'resend',
                      'details': str,
                      'last_error_code': str | None
        """
        if not self.is_enabled:
            return {
                "status": "disabled",
                "provider": "resend",
                "details": "RESEND_API_KEY not configured or Resend disabled",
                "last_error_code": None,
            }

        try:
            import httpx

            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    "https://api.resend.com/api-keys",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                )
                if resp.status_code == 200:
                    from_addr = (self._from_email or "").strip().lower()
                    if self._is_sandbox_restricted or from_addr.endswith("@resend.dev") or from_addr == "onboarding@resend.dev":
                        return {
                            "status": "sandbox_restricted",
                            "provider": "resend",
                            "details": (
                                "Resend sandbox active: sending restricted to account owner until custom domain is verified (O-1)"
                            ),
                            "last_error_code": "resend_sandbox_restricted",
                        }
                    return {
                        "status": "ok",
                        "provider": "resend",
                        "details": "API key valid",
                        "last_error_code": None,
                    }
                elif resp.status_code in (400, 401, 403):
                    return {
                        "status": "invalid_key",
                        "provider": "resend",
                        "details": "API key rejected by Resend",
                        "last_error_code": f"HTTP_{resp.status_code}",
                    }
                else:
                    return {
                        "status": "error",
                        "provider": "resend",
                        "details": f"HTTP {resp.status_code}",
                        "last_error_code": f"HTTP_{resp.status_code}",
                    }
        except Exception as exc:
            return {
                "status": "error",
                "provider": "resend",
                "details": str(exc),
                "last_error_code": type(exc).__name__,
            }


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

resend_client = ResendEmailClient()


async def send_email(params: EmailParams) -> EmailResult:
    """Convenience function — equivalent to ``resend_client.send(params)``."""
    return await resend_client.send(params)


__all__ = [
    "EmailParams",
    "EmailResult",
    "ResendError",
    "ResendEmailClient",
    "resend_client",
    "send_email",
]
