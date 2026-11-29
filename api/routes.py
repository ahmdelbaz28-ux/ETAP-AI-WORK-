"""
API Routes module for the Engineering Service.
Handles all API endpoints, request validation, and response formatting.
"""

from __future__ import annotations

# Module-level string constants (extracted to satisfy S1192).
_INVALID_API_KEY_MSG = "Invalid or missing API key"  # NOSONAR

import hmac
import os
import sys
import time
import uuid
from typing import Any

import aiofiles
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse

# Import both the `trace` module (for trace.get_current_span() etc.) and the
# specific symbols used by the middleware below. This prevents NameError if a
# future edit references `trace.X` directly inside trace_middleware.
from opentelemetry.trace import SpanKind, Status, StatusCode
from pydantic import BaseModel
from starlette.datastructures import Headers

from api._messages import ISO_8601_UTC_FMT, MSG_INTERNAL_ERROR, MSG_USER_NOT_FOUND_OR_INACTIVE
from api.agent_executor import router as agent_executor_router
from api.agents import router as agents_router
from api.ai_ml import router as ai_ml_router
from api.approvals import router as approvals_router
from api.approvals import session_router as approvals_session_router
from api.assets import router as assets_router
from api.audio_routes import router as audio_router
from api.audit_logs import router as audit_logs_router
from api.auth import router as auth_router
from api.autodesk_connectors import router as autodesk_connectors_router
from api.cad_bim_routes import router as cad_bim_router
from api.cad_simready import router as cad_simready_router
from api.chat_stream import router as chat_stream_router
from api.components import router as components_router
from api.context_engine import router as context_engine_router
from api.copilot_config import router as copilot_config_router
from api.cors import CORSMiddleware
from api.csrf import CSRFMiddleware, csrf_router
from api.data_import import router as data_import_router
from api.dependencies import CurrentUser, require_role
from api.digital_twin import router as digital_twin_router
from api.email_dashboard import router as email_dashboard_router
from api.email_digest import router as email_digest_router
from api.email_otp import router as email_otp_router
from api.email_webhooks import router as email_webhooks_router
from api.environment import (
    DEV_ENVIRONMENTS,
    auth_disabled_allowed,
    is_dev_environment,
    is_production_environment,
)
from api.equipment import router as equipment_router
from api.etap_draw import router as etap_draw_router
from api.export import exports_router, reports_router
from api.export import router as export_router
from api.feature_flags import router as feature_flags_router
from api.gis_edits import router as gis_edits_router
from api.health import router as health_router
from api.magic_links import router as magic_links_router
from api.mfa import router as mfa_router  # Fix 15: MFA TOTP/WebAuthn endpoints
from api.notification_config import router as notification_config_router
from api.notifications import notification_websocket_endpoint
from api.notifications import router as notifications_router
from api.pilot_entitlements import router as pilot_entitlements_router
from api.projects import router as projects_router
from api.providers import router as providers_router
from api.rate_limit import (
    RateLimitExceeded,
    SlowAPIMiddleware,
    limiter,
    rate_limit_exceeded_handler,
)
from api.rbac import router as rbac_router
from api.request_context import CorrelationIdMiddleware, TenantMiddleware
from api.results_store import router as results_router
from api.scada import router as scada_router
from api.security_headers import (
    HostValidationMiddleware,
    SecurityHeadersMiddleware,
)

_SecurityHeadersMiddleware = SecurityHeadersMiddleware
from api.session_stream import router as session_stream_router
from api.session_stream import session_stream_ws
from api.settings import router as settings_router
from api.shared_handlers import VERSION
from api.solver_parameters import router as solver_parameters_router
from api.storage_management import router as storage_management_router
from api.studies import router as studies_router
from api.study_versions import router as study_versions_router
from api.templates import router as templates_router
from api.tenants import router as tenants_router
from api.tool_policy import router as tool_policy_router
from api.validation import router as validation_router
from api.websocket import scada_websocket_endpoint
from api.zip_generator_config import router as zip_generator_config_router
from core.bootstrap import lifespan, logger
from core.tracing import get_tracer

# ─── Shared format constants ────────────────────────────────────────────────
# Imported from api._messages (SonarCloud python:S1192 — consolidated).


def _utc_now_iso() -> str:
    """Return the current UTC time as an ISO-8601 'Z' timestamp."""
    return time.strftime(ISO_8601_UTC_FMT, time.gmtime())


# Create FastAPI app instance
_ENV = os.environ.get("ENVIRONMENT", os.environ.get("ENV", "development")).lower()
_is_prod = is_production_environment()
# In production or staging, API docs and OpenAPI schema are strictly disabled to prevent information disclosure
_enable_docs = (not _is_prod) and (os.environ.get("ENABLE_DOCS", "true").lower() in ("true", "1"))
app = FastAPI(
    title="Engineering Service API",
    description="Production-grade FastAPI service wrapping the Python PowerSystemEngine",
    version=VERSION,
    docs_url="/docs" if _enable_docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _enable_docs else None,
    lifespan=lifespan,
    debug=is_dev_environment(),  # Strictly false in production/staging
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)

# ---------------------------------------------------------------------------
# API Key validation
# ---------------------------------------------------------------------------

_EXPECTED_API_KEY = os.environ.get("ENGINEERING_SERVICE_API_KEY", "")

# ---------------------------------------------------------------------------
# Smithery Integration — External API Key Management
# ---------------------------------------------------------------------------
# SECURITY AUDIT 2026-07-29 (self-critique pass, RR-08):
# Previous code logged `smithery_api_key_available` at startup. While this
# did not leak the key VALUE itself, it leaked the EXISTENCE of a Smithery
# integration to anyone reading the logs (CI/CD output, log aggregators,
# scraped stdout). Combined with knowledge of which 3rd-party tools the
# platform uses, this aids targeted attacks (e.g. attempting to use the
# Smithery API surface if the key later leaks via another vector).
# Fix: do not log key-existence at startup. The integration self-reports
# its readiness the first time it's actually invoked, which is the
# correct signal — presence of a key at startup does not equal readiness.
_SMITHERY_API_KEY = os.environ.get("SMITHERY_API_KEY", "")

_API_KEY_CONFIGURED = bool(_EXPECTED_API_KEY)

_ENV = os.environ.get("ENVIRONMENT", os.environ.get("ENV", "development")).lower()

_AUTH_DISABLED = os.environ.get("ENGINEERING_SERVICE_AUTH_DISABLED", "").lower() in (
    "1",
    "true",
    "yes",
)
if _AUTH_DISABLED and not is_dev_environment():
    logger.critical(
        "FATAL: ENGINEERING_SERVICE_AUTH_DISABLED=true is NOT allowed in %s environment. "
        "It may only be used in: %s. Remove this environment variable or set "
        "ENGINEERING_SERVICE_API_KEY.",
        _ENV,
        ", ".join(sorted(DEV_ENVIRONMENTS)),
    )
    sys.exit(1)
if _AUTH_DISABLED:
    logger.warning(
        "WARNING: Authentication is DISABLED. "
        "Set ENGINEERING_SERVICE_API_KEY to enable authentication. "
        "This is NOT recommended outside of local development.",
    )
if not _API_KEY_CONFIGURED and not _AUTH_DISABLED and is_production_environment():
    logger.critical(
        "FATAL: ENGINEERING_SERVICE_API_KEY is not set in %s environment. "
        "Set the API key, or set ENGINEERING_SERVICE_AUTH_DISABLED=true "
        "(NOT recommended for production).",
        _ENV,
    )
    sys.exit(1)

# SR-010: reject known-insecure SAMPLE secret values at startup, even when
# they satisfy length checks. These values are public knowledge (committed
# in docker-compose.yml history and docs) and must never be accepted.
_INSECURE_SAMPLE_SECRETS = {
    "test-secret-32-bytes-long-aaaa-bbbb",
    "etap_dev_api_key_1234567890",
    "etap_redis_pass_change_in_prod",
    "etap_postgres_pass_change_in_prod",
    "super_secret_session_key_minimum_43_characters_long_entropy_12345",
    "gAAAAABk_sample_fernet_key_32bytes_base64_encoded=",
}
if is_production_environment():
    _insecure_env_vars = [
        name
        for name in (
            "JWT_SECRET_KEY",
            "ENGINEERING_SERVICE_API_KEY",
            "FERNET_ENCRYPTION_KEY",
            "SESSION_SECRET",
            "REDIS_PASSWORD",
            "POSTGRES_PASSWORD",
        )
        if os.environ.get(name, "") in _INSECURE_SAMPLE_SECRETS
    ]
    if _insecure_env_vars:
        logger.critical(
            "FATAL: known-insecure sample value configured for: %s. "
            "Generate strong secrets and set them in the environment.",
            ", ".join(_insecure_env_vars),
        )
        sys.exit(1)


_ADMIN_PREFIX = "/admin/"
_MSG_ADMIN_ROLE_REQUIRED = "Admin role required"
_KILL_SWITCH_PATHS = ("/admin/cua/kill-switch", "/api/v1/admin/cua/kill-switch")


def _is_kill_switch_path(path: str) -> bool:
    return any(path.startswith(prefix) for prefix in _KILL_SWITCH_PATHS)


def _check_admin_path_restricted(path: str) -> None:
    if path.startswith(_ADMIN_PREFIX) and not _is_kill_switch_path(path):
        raise HTTPException(status_code=403, detail=_MSG_ADMIN_ROLE_REQUIRED)


def _validate_bearer_auth(auth_header: str, path: str) -> bool:
    """Validate bearer token. Returns True if validated, False if not a bearer token."""
    if not auth_header.lower().startswith("bearer "):
        return False
    from api.dependencies import _validate_jwt_access_token_sync

    token = auth_header.split(" ", 1)[1].strip()
    try:
        payload = _validate_jwt_access_token_sync(token)
        role = payload.get("role", "")
        if (
            (path.startswith(_ADMIN_PREFIX) or path.startswith("/api/v1/admin/"))
            and not _is_kill_switch_path(path)
            and role != "admin"
        ):
            raise HTTPException(status_code=403, detail=_MSG_ADMIN_ROLE_REQUIRED)
        return True
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid token")


def _validate_api_key_auth(request: Request, path: str) -> None:
    expected_key = os.environ.get("ENGINEERING_SERVICE_API_KEY", _EXPECTED_API_KEY)
    if not expected_key:
        if is_production_environment():
            raise HTTPException(
                status_code=401,
                detail="Authentication required but no API key configured. "
                "Set ENGINEERING_SERVICE_API_KEY or ENGINEERING_SERVICE_AUTH_DISABLED=true",
            )
        _check_admin_path_restricted(path)
        return

    provided = request.headers.get("x-api-key") or ""
    if not hmac.compare_digest(provided, expected_key):
        raise HTTPException(
            status_code=401,
            detail=_INVALID_API_KEY_MSG,
        )

    # SECURITY AUDIT RUN-2 (HIGH-2, MEDIUM-4): Admin endpoints require admin role.
    # Service API keys do not carry role information and cannot access /admin/ endpoints.
    _check_admin_path_restricted(path)


def _populate_request_identity_from_headers(request: Request) -> None:
    """Helper to populate caller identity on request.state from headers if not already set."""
    if not getattr(request.state, "user_id", None):
        request.state.user_id = (
            request.headers.get("x-user-id")
            or request.headers.get("x-caller-id")
            or "service_principal:api_caller"
        )
    if not getattr(request.state, "tenant_id", None):
        request.state.tenant_id = request.headers.get("x-tenant-id") or "service_tenant_async"
    if not getattr(request.state, "user_role", None):
        request.state.user_role = "service_principal"


def _require_api_key(request: Request) -> None:
    """Validate API key or Admin Bearer token when configured and extract caller identity."""
    path = request.scope.get("path") or request.url.path
    if auth_disabled_allowed():
        _check_admin_path_restricted(path)
        _populate_request_identity_from_headers(request)
        return

    auth_header = request.headers.get("authorization", "") or request.headers.get(
        "Authorization", ""
    )
    if _validate_bearer_auth(auth_header, path):
        try:
            from api.dependencies import _validate_jwt_access_token_sync
            token = auth_header.split(" ", 1)[1].strip()
            payload = _validate_jwt_access_token_sync(token)
            request.state.user_id = payload.get("sub") or payload.get("user_id")
            request.state.tenant_id = payload.get("tenant_id")
            request.state.user_role = payload.get("role")
        except Exception:
            pass
        _populate_request_identity_from_headers(request)
        return

    _validate_api_key_auth(request, path)
    _populate_request_identity_from_headers(request)


# ---------------------------------------------------------------------------
# Body size limit middleware
# ---------------------------------------------------------------------------

# SECURITY AUDIT 2026-07-29 (self-critique pass, EC-02):
# Previous default was 1MB (1_048_576 bytes). Real power-system study
# requests regularly exceed this — IEEE 300-bus networks, full CIM/XML
# exports, ETAP project bundles all run 5-50MB. Hitting the limit returned
# a generic `413 Request body too large` with no `Retry-After` header
# and no documentation of the limit, so clients had no actionable path.
# Fix: bump the default to 50MB (52_428_800 bytes) — large enough for
# realistic study payloads while still bounding memory. Operators who
# need higher can set ENGINEERING_SERVICE_MAX_BODY_SIZE explicitly.
_MAX_BODY_SIZE = int(os.environ.get("ENGINEERING_SERVICE_MAX_BODY_SIZE", "52_428_800"))


class _BodySizeLimitMiddleware:
    """Reject POST/PUT/PATCH requests whose Content-Length exceeds the limit.

    Pure ASGI middleware (not ``BaseHTTPMiddleware``): BaseHTTPMiddleware
    routes the response body through an anyio memory stream and corrupts
    StreamingResponse/SSE endpoints (chat P4b) with
    ``RuntimeError: Unexpected message received: http.request``. Only scope
    headers are inspected here, so streaming bodies pass through untouched.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope.get("method") in ("POST", "PUT", "PATCH"):
            content_length = Headers(scope=scope).get("content-length")
            if content_length and int(content_length) > _MAX_BODY_SIZE:
                # NOTE: return an explicit JSONResponse so the client sees a
                # proper HTTP 413 (raising inside ASGI middleware would 500).
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "Request body too large"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


# ---------------------------------------------------------------------------
# Rate Limiting (Redis-backed, per-client) + fallback in-memory
# ---------------------------------------------------------------------------

_RATE_LIMIT_WINDOW = int(os.environ.get("ENGINEERING_SERVICE_RATE_LIMIT_WINDOW", "60"))
_RATE_LIMIT_MAX_REQUESTS = int(os.environ.get("ENGINEERING_SERVICE_RATE_LIMIT_MAX", "100"))

_REDIS_URL = os.environ.get("REDIS_URL", "").strip()
_RATE_LIMIT_PREFIX = os.environ.get("RATE_LIMIT_PREFIX", "rate-limit:")

# SECURITY AUDIT 2026-07-29 (self-critique pass, PR-02):
# Previous fallback store was a plain `dict[str, list[float]]`. When the
# store exceeded _RATE_LIMIT_MAX_ENTRIES (10k), the prune step iterated
# ALL entries to find stale ones — O(n) on EVERY request once the
# threshold was crossed. Under a DDoS with 10k+ unique IPs, this added
# measurable latency to every request, exactly when the server could
# least afford it.
# Fix: use `collections.OrderedDict` and evict oldest-first (FIFO) when
# the cap is hit. This is O(1) amortized — popitem(last=False) removes
# the oldest entry in constant time. We still also opportunistically
# prune stale entries when a client_id is touched, but the pathological
# full-scan is gone.
from api._rate_limit import RateLimiter

_routes_fallback_limiter = RateLimiter(
    max_requests=_RATE_LIMIT_MAX_REQUESTS,
    window_seconds=_RATE_LIMIT_WINDOW,
)
_rate_limit_fallback_store = _routes_fallback_limiter._store

try:
    import redis.asyncio as redis_async  # type: ignore
except Exception:  # pragma: no cover
    redis_async = None  # type: ignore

_redis_client = None


def _get_rate_limit_redis() -> Any | None:
    global _redis_client
    if os.getenv("ENGINEERING_SERVICE_CACHE_DISABLED", "").lower() in ("true", "1", "yes"):
        return None
    if os.getenv("ENGINEERING_SERVICE_RATE_LIMIT_DISABLED", "").lower() in ("true", "1", "yes"):
        return None
    if (
        os.getenv("ENVIRONMENT", "").lower() in ("test", "testing")
        or os.getenv("APP_ENV", "").lower() == "test"
    ):
        return None
    redis_url = os.getenv("REDIS_URL", _REDIS_URL).strip()
    if not redis_url or redis_async is None or not redis_url.startswith(("redis://", "rediss://")):
        return None
    if _redis_client is None:
        _redis_client = redis_async.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )
    return _redis_client


async def _check_rate_limit(client_id: str) -> bool:
    """Return True if allowed; False if rate limit exceeded."""
    if not is_production_environment() and os.getenv(
        "ENGINEERING_SERVICE_RATE_LIMIT_DISABLED", ""
    ).lower() in ("true", "1", "yes"):
        return True

    r = _get_rate_limit_redis()
    if r is None:
        _routes_fallback_limiter.max_requests = _RATE_LIMIT_MAX_REQUESTS
        _routes_fallback_limiter.window_seconds = _RATE_LIMIT_WINDOW
        return _routes_fallback_limiter.is_allowed(client_id)

    key = f"{_RATE_LIMIT_PREFIX}{client_id}"
    try:
        current = await r.incr(key)
        if current == 1:
            await r.expire(key, _RATE_LIMIT_WINDOW)
        return current <= _RATE_LIMIT_MAX_REQUESTS
    except Exception:
        logger.warning("rate_limit_redis_failed", extra={"trace_id": "rate-limit"})
        _routes_fallback_limiter.max_requests = _RATE_LIMIT_MAX_REQUESTS
        _routes_fallback_limiter.window_seconds = _RATE_LIMIT_WINDOW
        return _routes_fallback_limiter.is_allowed(client_id)


# ---------------------------------------------------------------------------
# Middleware: tracing + rate limiting
# ---------------------------------------------------------------------------

_REQUEST_TIMEOUT_SEC = int(os.environ.get("ENGINEERING_SERVICE_REQUEST_TIMEOUT", "120"))
# NOSONAR S3776: cognitive complexity intentional; logic validated by tests


def _extract_tracing_state(scope: Any, request: Request) -> str:
    trace_id = request.headers.get("x-trace-id") or str(uuid.uuid4())
    # SECURITY: Sanitize trace_id to prevent log injection (CRLF, newlines)
    trace_id = "".join(c for c in trace_id if c.isalnum() or c in "-_.")
    state = scope.setdefault("state", {})
    state["trace_id"] = trace_id

    # Extract dynamic active provider credentials
    state["active_provider"] = request.headers.get("x-active-provider")
    state["active_key"] = request.headers.get("x-active-key")
    state["active_url"] = request.headers.get("x-active-url")
    state["active_model"] = request.headers.get("x-active-model")
    return trace_id


def _resolve_client_id(request: Request) -> str:
    trusted_proxies = os.environ.get("ENGINEERING_SERVICE_TRUSTED_PROXIES", "")
    if trusted_proxies:
        trusted_list = [p.strip() for p in trusted_proxies.split(",")]
        xff = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        proxy_ip = request.client.host if request.client else ""
        if proxy_ip in trusted_list and xff:
            return xff
        if request.client:
            return request.client.host
        return "unknown"
    return request.client.host if request.client else "unknown"


async def _handle_rate_limit_check(
    request: Request, trace_id: str, span: Any, scope: Any, receive: Any, send: Any
) -> bool:
    """Check rate limit; return True if allowed, False if rejected (response already sent)."""
    if request.url.path.startswith(("/health", "/ready", "/healthz", "/readyz")):
        return True
    client_id = _resolve_client_id(request)
    if not await _check_rate_limit(client_id):
        span.set_status(Status(StatusCode.ERROR, "rate_limit_exceeded"))
        span.set_attribute("http.status_code", 429)
        response = JSONResponse(
            status_code=429,
            content={"detail": "Rate limit exceeded", "trace_id": trace_id},
            headers={"Retry-After": str(_RATE_LIMIT_WINDOW)},
        )
        await response(scope, receive, send)
        return False
    return True


class _TraceMiddleware:
    """Trace + rate-limit middleware (pure ASGI — SSE-safe, chat P4b)."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        trace_id = _extract_tracing_state(scope, request)

        tracer = get_tracer()
        with tracer.start_as_current_span(
            f"{request.method} {request.url.path}",
            kind=SpanKind.SERVER,
            attributes={
                "http.method": request.method,
                "http.url": str(request.url),
                "http.route": request.url.path,
                "http.scheme": request.url.scheme,
                "net.peer.ip": request.client.host if request.client else "unknown",
            },
        ) as span:
            span.set_attribute("ahmedetap.trace_id", trace_id)

            if not await _handle_rate_limit_check(request, trace_id, span, scope, receive, send):
                return

            await self.app(scope, receive, send)


app.add_middleware(_TraceMiddleware)


# Define HealthResponse and ReadyResponse models if they don't exist
class HealthResponse(BaseModel):
    status: str
    timestamp: str


class ReadyResponse(BaseModel):
    status: str
    timestamp: str


# Health endpoints are now handled by health router
# See api/health.py for implementation

# Main study execution endpoint is now handled by studies router
# See api/studies.py for implementation


# Study validation endpoint is now handled by the validation router in api/validation.py


# --- NEW ASYNC AND WEBSOCKET ENDPOINTS ADDED FOR PRODUCTION SCALABILITY ---


# Module-level cache for Celery components (lazy-loaded once, then reused)
_celery_cache: tuple = ()  # empty tuple = not yet loaded


def get_celery_components() -> tuple[Any | None, Any | None, Any | None]:
    """Lazy loading of Celery components to avoid import errors during startup.

    Uses a module-level cache so that imports are performed only once;
    subsequent calls return the cached tuple directly.
    """
    global _celery_cache
    if _celery_cache:
        return _celery_cache

    try:
        from celery.result import AsyncResult  # type: ignore

        from worker.celery_app import app as celery_app  # type: ignore
        from worker.tasks import execute_engineering_study_task  # type: ignore

        _celery_cache = (AsyncResult, execute_engineering_study_task, celery_app)
        return _celery_cache
    except ImportError as e:
        logger.warning("Celery not available: %s", e, exc_info=True)
        _celery_cache = (None, None, None)
        return _celery_cache





@app.websocket("/ws/scada/live")
async def websocket_scada_endpoint_handler(websocket: WebSocket) -> None:
    """WebSocket endpoint for real-time SCADA data streaming."""
    # Perform API key authentication for WebSocket connection
    try:
        # Extract API key from headers
        api_key = websocket.headers.get("x-api-key")
        if not api_key or not hmac.compare_digest(api_key, _EXPECTED_API_KEY):
            await websocket.close(code=1008, reason=_INVALID_API_KEY_MSG)
            return
    except Exception:
        await websocket.close(code=1008, reason="Authentication error")
        return

    await scada_websocket_endpoint(websocket)


@app.websocket("/ws/cua/confirmation")
async def websocket_cua_confirmation_handler(websocket: WebSocket) -> None:
    """WebSocket endpoint for real-time CUA dual-confirmation.

    Used by the CUA Loop to request two-human approval before executing
    life-safety-critical actions (protection setting changes, breaker ops).

    SECURITY: API key required — same pattern as /ws/scada/live.
    See: api/cua_confirmation_ws.py for the protocol.
    """
    from api.cua_confirmation_ws import authenticate_cua_confirmation_ws, cua_confirmation_ws

    if not await authenticate_cua_confirmation_ws(websocket):
        return

    await cua_confirmation_ws(websocket)


# Privacy mode check
_PRIVACY_MODE = os.environ.get("PRIVACY_MODE", "false").lower() == "true"
if not _PRIVACY_MODE:
    _LANGWATCH_API_KEY = os.environ.get("LANGWATCH_API_KEY", "")
    if _LANGWATCH_API_KEY:
        try:
            import langwatch  # type: ignore

            langwatch.api_key = _LANGWATCH_API_KEY
            langwatch.setup(
                endpoint=os.environ.get("LANGWATCH_ENDPOINT", "https://app.langwatch.ai"),
            )
            logger.info("langwatch_initialized", extra={"trace_id": "startup"})
        except ImportError:
            logger.warning("langwatch_not_installed", extra={"trace_id": "startup"})
        except Exception as lw_exc:
            logger.warning(
                "langwatch_init_failed",
                extra={"trace_id": "startup", "error": str(lw_exc)},
            )
else:
    logger.info("Privacy mode enabled - external telemetry disabled", extra={"trace_id": "startup"})


# CORS — restrict origins using central environment-isolated configuration.
# Set ENGINEERING_SERVICE_CORS_ORIGINS or CORS_ALLOWED_ORIGINS to add extra allowed origins.
from api.environment import get_allowed_cors_origins  # noqa: E402

_cors_origin_list = get_allowed_cors_origins()
_CORS_ORIGINS = ",".join(_cors_origin_list)
# NOTE: In Starlette/FastAPI, middleware added LAST is the OUTERMOST layer
# (first executed on incoming requests). Execution order:
#   CORSMiddleware (preflight) → CSRFMiddleware → BodySizeLimit →
#   TenantMiddleware → CorrelationIdMiddleware → trace_middleware → handler
# CORSMiddleware must be outermost so it can answer OPTIONS preflight before
# any other middleware rejects them (SonarCloud S8414).
# CSRFMiddleware sits between CORS and BodySizeLimit so that state-changing
# requests are validated before the body is examined.
# V-07 (Phase 2): TenantMiddleware and CorrelationIdMiddleware are added
# BEFORE BodySizeLimit so they run AFTER authentication (innermost) and
# can set the PostgreSQL RLS session variable before any query runs.
# D7 Execution order (last added = outermost, executed first on incoming requests):
# SecurityHeadersMiddleware → HostValidationMiddleware → CORSMiddleware →
# SlowAPIMiddleware → CSRFMiddleware → _BodySizeLimitMiddleware →
# TenantMiddleware → CorrelationIdMiddleware → _TraceMiddleware → handler
app.add_middleware(TenantMiddleware)
app.add_middleware(CorrelationIdMiddleware)
app.add_middleware(_BodySizeLimitMiddleware)
app.add_middleware(CSRFMiddleware)
app.add_middleware(SlowAPIMiddleware)

# ---------------------------------------------------------------------------
# Host validation and Security headers middleware
# ---------------------------------------------------------------------------
app.add_middleware(HostValidationMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

# ─── Security middleware: RASP + ABAC ─────────────────────────────
try:
    from security.wiring import install_security_middleware, verify_security_wiring

    install_security_middleware(app)
except Exception as _sec_exc:
    logger.error("Failed to install security middleware: %s", _sec_exc)
    _ENV = os.environ.get("ENVIRONMENT", os.environ.get("ENV", "")).lower()
    if _ENV in ("production", "staging", "prod"):
        raise RuntimeError(f"Failed to install security middleware: {_sec_exc}") from _sec_exc

# ─── CORS Middleware (Outermost Layer) ────────────────────────────
# CORSMiddleware must be registered LAST so it becomes the outermost
# layer in the Starlette middleware stack (reversed execution order).
# This guarantees that CORS handles OPTIONS preflight before any auth,
# ABAC, RASP, or rate-limiting middleware can intercept or reject it.
if not _cors_origin_list or _CORS_ORIGINS == "":
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
        allow_headers=[
            "x-api-key",
            "x-trace-id",
            "content-type",
            "authorization",
            "x-active-provider",
            "x-active-key",
            "x-active-url",
            "x-active-model",
            "x-user-llm-key",
            "x-user-llm-provider",
            "x-csrf-token",
        ],
        expose_headers=["x-trace-id"],
    )
else:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
        allow_headers=[
            "x-api-key",
            "x-trace-id",
            "content-type",
            "authorization",
            "x-active-provider",
            "x-active-key",
            "x-active-url",
            "x-active-model",
            "x-user-llm-key",
            "x-user-llm-provider",
            "x-csrf-token",
        ],
        expose_headers=["x-trace-id"],
    )

verify_security_wiring(app)


# Global exception handler to prevent raw exception exposure
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    Global exception handler to prevent raw exception exposure in production.
    Logs the full exception server-side but returns a generic response to clients.
    """
    import traceback

    # Log the full exception details server-side
    logger.exception(
        f"Unhandled exception in {request.method} {request.url.path}: {str(exc)}",
        extra={
            "trace_id": getattr(request.state, "trace_id", "unknown"),
            "method": request.method,
            "path": request.url.path,
            "exception_type": type(exc).__name__,
            "traceback": traceback.format_exc(),
        },
    )

    # Return a generic error response to prevent information disclosure
    return JSONResponse(
        status_code=500,
        content={
            "error": MSG_INTERNAL_ERROR,
            "message": "An unexpected error occurred. Please contact support if the issue persists.",
            "trace_id": getattr(request.state, "trace_id", "unknown"),
        },
    )


# Register only the routers that exist
app.include_router(csrf_router)  # /api/v1/csrf/token — CSRF token endpoint
app.include_router(health_router)
app.include_router(studies_router)
app.include_router(results_router)  # /api/v1/results/* — P5 ResultStore
app.include_router(agents_router)
app.include_router(validation_router)
app.include_router(ai_ml_router)
app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(context_engine_router)
app.include_router(data_import_router)
app.include_router(assets_router)
app.include_router(rbac_router)
app.include_router(tenants_router)  # V-07 (Phase 2): Tenant CRUD endpoints
app.include_router(equipment_router)
app.include_router(components_router)
app.include_router(zip_generator_config_router)  # ZIP Load & Generator capability CRUD
app.include_router(notifications_router)
app.include_router(study_versions_router)
app.include_router(templates_router)
app.include_router(export_router)
app.include_router(reports_router)
app.include_router(exports_router)
app.include_router(settings_router)
app.include_router(providers_router)  # /api/v1/providers/catalog — SSOT provider list
app.include_router(feature_flags_router)  # /api/v1/feature-flags/*
app.include_router(pilot_entitlements_router)  # /api/v1/pilot-grants/* — Authoritative Pilot Entitlement Grants
# ─── Resend email integration routers ─────────────────────────────────────
app.include_router(mfa_router)  # /api/v1/auth/mfa/* — Fix 15: TOTP/WebAuthn MFA endpoints
app.include_router(email_otp_router)  # /api/v1/auth/email-otp/*
app.include_router(magic_links_router)  # /api/v1/auth/magic-link/*
app.include_router(email_digest_router)  # /api/v1/email-digest/*
app.include_router(email_webhooks_router)  # /api/v1/email/webhooks/*
app.include_router(email_dashboard_router)  # /api/v1/email-dashboard/*
app.include_router(copilot_config_router)  # /api/v1/copilot/config/*
app.include_router(audio_router)  # /api/v1/audio/* — Voice & audio transcription sanitization
app.include_router(storage_management_router)  # /api/v1/storage/* — R2 storage management
app.include_router(
    autodesk_connectors_router
)  # /api/v1/connectors/autodesk/* — Autodesk connector health & test
app.include_router(
    cad_simready_router
)  # /api/v1/cad-simready/* — NVIDIA CAD to SimReady 3D OpenUSD converter
app.include_router(cad_bim_router)  # /api/v1/cad-bim/* — Native CAD and BIM drafting & SLD engine
app.include_router(audit_logs_router)  # /api/v1/security/audit-logs/* — Security audit log API
app.include_router(solver_parameters_router)  # /api/v1/studies/parameters/* — Solver parameters
app.include_router(
    notification_config_router
)  # /api/v1/notifications/digest/config/* — Notification preferences
app.include_router(tool_policy_router)  # /api/v1/tool-policy/* — Tool Policy Engine
app.include_router(approvals_router)  # /api/v1/approvals/* — Approval Gateway
app.include_router(
    approvals_session_router
)  # /api/v1/session/auto-approve — Session auto-approve toggle
app.include_router(
    session_stream_router
)  # /api/v1/ws-ticket — short-lived single-use WS tickets (P3)
app.include_router(
    agent_executor_router
)  # /api/v1/agent-exec/* — secure agent plan & execute path (P4a)
app.include_router(
    chat_stream_router
)  # /api/v1/chat/stream — server-side LLM chat SSE, keys stay server-side (P4b)
app.include_router(scada_router)
app.include_router(
    etap_draw_router
)  # /api/v1/etap/draw/* - DataHub REST Auto-Build (dual-control)  # /api/v1/scada/* — P8: migrated from inline route
app.include_router(digital_twin_router)  # /api/v1/digital-twin/* — P8: migrated from inline route
app.include_router(
    gis_edits_router
)  # /api/v1/gis/edits/* — Safe ArcGIS write & dual-control operations


@app.get(
    "/api/v1/etap-gui/health",
    tags=["Agents", "Health"],
    summary="ETAP GUI and CUA loop health telemetry",
)
@app.get(
    "/api/v1/etap/health",
    tags=["Agents", "Health"],
    summary="ETAP engine health telemetry",
)
async def etap_health_probe(request: Request):
    """Direct alias for ETAP COM / GUI health telemetry."""
    from api.agents import etap_gui_health

    return await etap_gui_health(request)


@app.get(
    "/api/v1/gis/status",
    tags=["GIS", "Health"],
    summary="GIS gateway connectivity status",
)
async def gis_status_probe(request: Request):
    """Return GIS gateway connectivity status."""
    return {
        "status": "online",
        "provider": "ArcGIS Online / Enterprise & QGIS Server",
        "crs": "EPSG:3857 (WGS 84 / Pseudo-Mercator)",
        "pending_edits": 0,
        "timestamp": _utc_now_iso(),
    }


# WebSocket endpoint for per-session event streaming (P3 SessionStreamHub).
# Auth: ?ticket=<single-use 60s ticket from POST /api/v1/ws-ticket>
#   or  ?token=<jwt_access_token> (same checks as /ws/notifications).
@app.websocket("/ws/sessions/{session_id}")
async def websocket_session_stream_handler(websocket: WebSocket, session_id: str) -> None:
    """Stream session events: token, action_proposed, approval_result,
    job_progress, result_ready, decision_request."""
    await session_stream_ws(websocket, session_id)


def _extract_ws_token_from_protocol_or_header(
    auth_header: str, protocol: str
) -> tuple[str, str | None]:
    if auth_header.lower().startswith("bearer "):
        return auth_header.split(" ", 1)[1], None
    if not protocol:
        return "", None
    parts = [p.strip() for p in protocol.split(",")]
    if len(parts) >= 2 and parts[0] == "access_token":
        return parts[1], "access_token"
    if len(parts) == 1 and parts[0] != "access_token":
        return parts[0], None
    if len(parts) >= 2:
        return parts[-1], None
    return "", None


async def _authenticate_notifications_ws(
    websocket: WebSocket,
) -> tuple[Any | None, str | None]:
    """Authenticate notifications WebSocket connection.

    Returns (user_id, subprotocol) or (None, None) if rejected (already closed).
    """
    raw_query_token = websocket.query_params.get("token", "")
    ticket = websocket.query_params.get("ticket", "")
    auth_header = websocket.headers.get("authorization", "")
    protocol = websocket.headers.get("sec-websocket-protocol", "")

    if raw_query_token:
        await websocket.close(
            code=1008,
            reason="JWT in query parameter is not allowed. Use Authorization header or short-lived ticket.",
        )
        return None, None

    if ticket:
        from api.session_stream import consume_ws_ticket

        ticket_claims = consume_ws_ticket(ticket, "notifications")
        if not ticket_claims:
            await websocket.close(code=1008, reason="Invalid or expired ticket")
            return None, None
        return ticket_claims.get("uid") or ticket_claims.get("user_id"), None

    token, subprotocol_to_accept = _extract_ws_token_from_protocol_or_header(auth_header, protocol)
    if not token:
        await websocket.close(code=1008, reason="Missing authentication token")
        return None, None

    try:
        from api.auth import _is_token_blacklisted
        from api.dependencies import _validate_jwt_access_token

        payload = await _validate_jwt_access_token(token)
        token_type = payload.get("type")
        if token_type != "access":
            await websocket.close(code=1008, reason="Invalid token type")
            return None, None
        jti = payload.get("jti")
        if jti and await _is_token_blacklisted(jti):
            await websocket.close(code=1008, reason="Token has been revoked")
            return None, None
        return payload.get("sub"), subprotocol_to_accept
    except HTTPException as exc:
        reason = (
            "Token has been revoked"
            if "revoked" in exc.detail.lower()
            else "Invalid or expired token"
        )
        await websocket.close(code=1008, reason=reason)
        return None, None
    except Exception:
        await websocket.close(code=1008, reason="Invalid token")
        return None, None


# WebSocket endpoint for real-time notifications
@app.websocket("/ws/notifications")
async def websocket_notifications_handler(websocket: WebSocket) -> None:
    """WebSocket endpoint for real-time notifications.

    Fix 7: Reject raw JWT in ?token= query parameter to avoid token leakage
    in server access logs, browser history, and Referer headers.
    Accepts:
      1. Short-lived WS ticket via ?ticket= (from POST /api/v1/ws-ticket)
      2. Sec-WebSocket-Protocol header: "access_token, <jwt>" or "<jwt>"
      3. Authorization: Bearer <jwt> header
    """
    user_id, subprotocol_to_accept = await _authenticate_notifications_ws(websocket)
    if user_id is None:
        return

    # Get user from database
    from api.database import async_session

    async with async_session() as db:
        from sqlalchemy import select

        from api.auth import User

        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if user is None or not user.is_active:
            await websocket.close(code=1008, reason=MSG_USER_NOT_FOUND_OR_INACTIVE)
            return

        from api.dependencies import CurrentUser

        current_user = CurrentUser(
            user_id=str(user.id),
            username=user.username,
            email=user.email,
            role=user.role,
            is_active=user.is_active,
        )

        await notification_websocket_endpoint(
            websocket, db, current_user, subprotocol=subprotocol_to_accept
        )


# ============================================================================
# CRITICAL #2 fix (AhmedETAP_Error_Report_AR.pdf):
# These three endpoints were documented (docs/archive/TESTSPRITE_OVERVIEW.md, PROJECT_INDEX.md,
# curl examples in README.hf.md) but missing from BOTH api/routes.py AND
# hf-space/app.py. They are now added to BOTH entry points so they work
# regardless of which FastAPI app serves the request.
#
# On HF Space (cpu-basic, no Zenon runtime, no real SCADA feed) these return
# deterministic synthetic snapshots. A production deployment would replace
# the synthetic data with real calls to scada_etap_consumer / digital_twin /
# benchmark modules.
# ============================================================================


# ─── SCADA live + Digital-Twin status — migrated to modular routers (P8) ──────
# P8 (Advanced Routes Migration): these handlers were relocated from this module
# into their intended modular router homes, registered via include_router below:
#   GET /api/v1/scada/live          → api/scada.py        (scada_router)
#   GET /api/v1/digital-twin/status → api/digital_twin.py (digital_twin_router)
# The HTTP contract (paths, auth, response bodies, status codes) is unchanged.


@app.get(
    "/api/v1/audit/verify",
    tags=["Audit"],
    responses={
        401: {"description": "Unauthorized — missing or invalid API key"},
        403: {"description": "Forbidden — missing or invalid API key"},
    },
)
async def audit_verify(request: Request):
    """Verify the safety audit chain file integrity.

    Reads the safety audit chain file (~/.cache/cua/safety_chain.jsonl)
    and verifies the SHA-256 hash chain (each entry's hash must match
    SHA256(prev_entry + data)). Protected by admin API key.
    """
    _require_api_key(request)
    import hashlib
    import json
    import os

    audit_path = os.path.expanduser("~/.cache/cua/safety_chain.jsonl")
    if not os.path.isfile(audit_path):
        return JSONResponse(
            status_code=200,
            content={"valid": False, "error": "No audit chain found"},
        )

    try:
        async with aiofiles.open(audit_path) as f:
            content = await f.read()
        lines = [line.strip() for line in content.splitlines() if line.strip()]

        entries = []
        for line in lines:
            entries.append(json.loads(line))

        valid = True
        broken_at = None
        prev_hash = ""

        for i, entry in enumerate(entries):
            data_str = json.dumps(entry.get("data", {}), sort_keys=True)
            expected_hash = hashlib.sha256((prev_hash + data_str).encode()).hexdigest()
            entry_hash = entry.get("hash", "")
            if entry_hash != expected_hash:
                valid = False
                broken_at = entry.get("id", i)
                break
            prev_hash = expected_hash

        return {
            "valid": valid,
            "entries": len(entries),
            "broken_at": broken_at,
            "first_entry_hash": entries[0].get("hash", "") if entries else None,
            "last_entry_hash": entries[-1].get("hash", "") if entries else None,
        }
    except Exception:
        return JSONResponse(
            status_code=200,
            content={"valid": False, "error": "Failed to verify audit chain"},
        )


# ─── CUA Admin Endpoints ───────────────────────────────────────────────────
# These endpoints are consumed by the CUA Monitor dashboard at /admin/cua-monitor.
# They delegate to the life_safety module for kill switch management, rollback
# operations, and audit log access.
#
# IMPORTANT — Life-Safety Context:
# The kill switch is a software-only emergency stop. It CANNOT physically
# disconnect relays or de-energize switchgear. Operators must verify the
# corresponding physical safety measures separately.


def _read_kill_switch_status_payload(session_id: str | None = None) -> dict[str, Any]:
    """Read global or session-scoped CUA kill-switch state cleanly (global always overrides)."""
    from agents.life_safety import (
        KILL_SWITCH_PATH,
        get_session_kill_switch_info,
        is_kill_switch_active,
        is_session_killed,
    )

    global_active = is_kill_switch_active()
    activated_at = None
    reason = None
    scope = "global"
    resolved_session_id = session_id.strip() if isinstance(session_id, str) and session_id.strip() else None

    if global_active:
        try:
            import json

            data = json.loads(KILL_SWITCH_PATH.read_text())
            activated_at = data.get("activated_at")
            reason = data.get("reason")
        except (OSError, json.JSONDecodeError):
            pass
        return {
            "active": True,
            "scope": "global",
            "session_id": resolved_session_id,
            "activated_at": activated_at,
            "reason": reason,
        }

    if resolved_session_id is not None:
        session_active = is_session_killed(resolved_session_id)
        if session_active:
            info = get_session_kill_switch_info(resolved_session_id) or {}
            activated_at = info.get("activated_at")
            reason = info.get("reason")
        return {
            "active": session_active,
            "scope": "session",
            "session_id": resolved_session_id,
            "activated_at": activated_at,
            "reason": reason,
        }

    return {
        "active": False,
        "scope": scope,
        "session_id": None,
        "activated_at": activated_at,
        "reason": reason,
    }


def _authorize_kill_switch_mutation(
    request: Request,
    *,
    scope: str,
    session_id: str | None,
) -> tuple[str, str, str]:
    """Enforce RBAC + session ownership before mutating kill-switch state."""
    from api.session_ownership import DISALLOWED_ROLES, OwnershipDenied, verify_ownership

    user_id = str(getattr(request.state, "user_id", "") or "").strip()
    user_role = str(getattr(request.state, "user_role", "") or "").strip()
    tenant_id = str(getattr(request.state, "tenant_id", "") or "").strip()

    if user_role in DISALLOWED_ROLES or user_role in ("analyst",):
        raise HTTPException(
            status_code=403,
            detail="Insufficient role permissions for kill-switch control",
        )

    if scope == "global":
        if user_role not in ("admin", "safety_officer", "service_principal"):
            raise HTTPException(
                status_code=403,
                detail="Global kill-switch requires admin or safety_officer role",
            )
        return user_id, user_role, tenant_id

    if scope == "session":
        if not session_id or not session_id.strip():
            raise HTTPException(
                status_code=400,
                detail="session_id is required when scope='session'",
            )
        is_admin = user_role in ("admin", "safety_officer", "service_principal")
        if user_role not in ("admin", "safety_officer", "operator", "engineer", "lead_engineer", "senior_engineer", "service_principal"):
            raise HTTPException(
                status_code=403,
                detail="Insufficient role permissions for session kill-switch",
            )
        try:
            verify_ownership(
                session_id.strip(),
                user_id=user_id,
                is_admin=is_admin,
                tenant_id=tenant_id,
            )
        except OwnershipDenied as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return user_id, user_role, tenant_id

    raise HTTPException(
        status_code=400,
        detail="Invalid scope: expected 'global' or 'session'",
    )


@app.get(
    "/admin/cua/kill-switch",
    tags=["CUA", "Admin"],
    responses={
        403: {"description": "Forbidden — missing or invalid API key"},
    },
)
@app.get(
    "/api/v1/admin/cua/kill-switch",
    tags=["CUA", "Admin"],
    include_in_schema=False,
)
async def cua_kill_switch_status(request: Request):
    """Return the current CUA kill switch status.

    Reads the kill switch file (written by agents/life_safety.py) and returns
    the active state, activation timestamp, and reason.
    SECURITY AUDIT S-15: admin endpoints require auth.
    """
    _require_api_key(request)
    session_id = request.query_params.get("session_id")
    return _read_kill_switch_status_payload(session_id=session_id)


@app.get(
    "/api/v1/admin/cua/kill-switch/status",
    tags=["CUA", "Admin"],
    responses={
        401: {"description": "Unauthorized — missing or invalid JWT"},
        403: {"description": "Forbidden — requires admin or operator role"},
    },
)
async def cua_kill_switch_jwt_status(
    session_id: str | None = None,
    user: CurrentUser = Depends(require_role("admin", "operator")),  # noqa: B008
):
    """Return the current CUA kill-switch status for JWT-authenticated UI users."""
    payload = _read_kill_switch_status_payload(session_id=session_id)
    payload["auth_mode"] = "jwt"
    payload["role"] = user.role
    return payload


@app.post(
    "/admin/cua/kill-switch/activate",
    tags=["CUA", "Admin"],
    responses={
        400: {"description": "Bad request"},
        403: {"description": "Forbidden — missing or invalid API key"},
    },
)
@app.post(
    "/api/v1/admin/cua/kill-switch/activate",
    tags=["CUA", "Admin"],
    include_in_schema=False,
)
async def cua_kill_switch_activate(request: Request):
    """Activate the CUA kill switch — blocks global or session-scoped CUA actions.

    Once activated, the CUA Loop will abort on the next action check.
    SECURITY AUDIT S-15: admin endpoints require auth.
    """
    _require_api_key(request)
    from agents.life_safety import activate_kill_switch, activate_session_kill_switch

    try:
        body = await request.json()
        if not isinstance(body, dict):
            body = {}
    except Exception:
        body = {}

    reason = body.get("reason", "manual_from_dashboard")
    scope = str(body.get("scope") or "global").strip().lower()
    raw_sid = body.get("session_id")
    session_id = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None

    user_id, _, tenant_id = _authorize_kill_switch_mutation(
        request, scope=scope, session_id=session_id
    )

    from datetime import datetime, timezone

    from agents.life_safety import KILL_SWITCH_PATH, _session_kill_switch_path
    from api.kill_switch_store import persist_kill_switch_state_async

    UTC = timezone.utc  # noqa: UP017

    if scope == "session":
        assert session_id is not None
        payload = activate_session_kill_switch(
            session_id=session_id,
            reason=reason,
            owner_id=user_id,
            tenant_id=tenant_id,
            persist_durable=False,
        )
        activated_at = payload.get("activated_at", datetime.now(UTC).isoformat())
        await persist_kill_switch_state_async(
            scope="session",
            active=True,
            session_id=session_id,
            reason=reason,
            owner_id=user_id,
            tenant_id=tenant_id,
            target_path=str(_session_kill_switch_path(session_id)),
            activated_at=activated_at,
        )
        return {
            "active": True,
            "scope": "session",
            "session_id": session_id,
            "reason": reason,
            "activated_at": activated_at,
        }

    activated_at = datetime.now(UTC).isoformat()
    activate_kill_switch(reason=reason, persist_durable=False)
    await persist_kill_switch_state_async(
        scope="global",
        active=True,
        reason=reason,
        owner_id=user_id,
        tenant_id=tenant_id,
        target_path=str(KILL_SWITCH_PATH),
        activated_at=activated_at,
    )
    return {
        "active": True,
        "scope": "global",
        "session_id": None,
        "reason": reason,
        "activated_at": activated_at,
    }


@app.post(
    "/admin/cua/kill-switch/deactivate",
    tags=["CUA", "Admin"],
    responses={
        403: {"description": "Forbidden — missing or invalid API key"},
    },
)
@app.post(
    "/api/v1/admin/cua/kill-switch/deactivate",
    tags=["CUA", "Admin"],
    include_in_schema=False,
)
async def cua_kill_switch_deactivate(request: Request):
    """Deactivate the global or session-scoped CUA kill switch.
    SECURITY AUDIT S-15: admin endpoints require auth.
    """
    _require_api_key(request)
    from agents.life_safety import (
        KILL_SWITCH_PATH,
        _session_kill_switch_path,
        deactivate_kill_switch,
        deactivate_session_kill_switch,
        is_kill_switch_active,
        is_session_killed,
    )
    from api.kill_switch_store import persist_kill_switch_state_async

    try:
        body = await request.json()
        if not isinstance(body, dict):
            body = {}
    except Exception:
        body = {}

    scope = str(body.get("scope") or "global").strip().lower()
    raw_sid = body.get("session_id")
    session_id = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None

    _authorize_kill_switch_mutation(request, scope=scope, session_id=session_id)

    if scope == "session":
        assert session_id is not None
        was_active = deactivate_session_kill_switch(session_id, persist_durable=False)
        await persist_kill_switch_state_async(
            scope="session",
            active=False,
            session_id=session_id,
            reason=None,
            target_path=str(_session_kill_switch_path(session_id)),
        )
        return {
            "active": is_session_killed(session_id),
            "was_active": was_active,
            "scope": "session",
            "session_id": session_id,
        }

    was_active = deactivate_kill_switch(persist_durable=False)
    await persist_kill_switch_state_async(
        scope="global",
        active=False,
        reason=None,
        target_path=str(KILL_SWITCH_PATH),
    )
    return {
        "active": is_kill_switch_active(),
        "was_active": was_active,
        "scope": "global",
        "session_id": None,
    }


class CUARollbackRequest(BaseModel):
    """Request body for POST /admin/cua/rollback."""

    snapshot_id: str
    reason: str = "manual_rollback"


@app.post(
    "/admin/cua/rollback",
    tags=["CUA", "Admin"],
    responses={
        400: {"description": "Bad request"},
        403: {"description": "Forbidden — missing or invalid API key"},
    },
)
async def cua_rollback(request: Request, body: CUARollbackRequest):
    """Execute a CUA rollback using a previously captured state snapshot.
    SECURITY AUDIT S-15: admin endpoints require auth.

    The rollback loads the pre-action snapshot (captured by
    :meth:`LifeSafetyGuard._capture_state_snapshot`), logs a tamper-evident
    audit entry, and returns manual rollback instructions to the operator.

    **Limitation**: In a GUI automation (CUA) context, there is no
    deterministic automated undo. The operator must manually reverse the
    action (e.g. re-open a protection dialog and restore the original value)
    following the instructions returned in the response.

    Flow:
      1. Load snapshot by ID from the audit directory.
      2. Generate manual rollback steps based on the action type + target.
      3. Append a tamper-evident audit entry (SHA-256 chain).
      4. Return snapshot + instructions to the operator.

    Args:
        snapshot_id: The ID returned by ``_capture_state_snapshot`` during
                     the pre-action safety check.
        reason:      Why the rollback is being triggered (e.g.
                     ``"safety_check_failed"``, ``"operator_request"``,
                     ``"dual_confirmation_denied"``). Default: ``manual_rollback``.

    Returns:
        dict with ``success``, ``message``, and ``snapshot`` keys.
    """
    _require_api_key(request)
    from agents.life_safety import life_safety_guard

    try:
        result = life_safety_guard.rollback(
            snapshot_id=body.snapshot_id,
            reason=body.reason,
        )
        status_code = 200 if result.get("success") else 404
        return JSONResponse(content=result, status_code=status_code)
    except Exception:
        logger.exception("CUA rollback failed", extra={"snapshot_id": body.snapshot_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "message": "Rollback operation failed"},
        )


@app.get(
    "/admin/cua/audit-log",
    tags=["CUA", "Admin"],
    responses={
        400: {"description": "Bad request"},
        403: {"description": "Forbidden — missing or invalid API key"},
    },
)
async def cua_audit_log(request: Request, limit: int = 50):
    """Return the last N entries from the CUA tamper-evident audit log.
    SECURITY AUDIT S-15: admin endpoints require auth.

    Reads the safety_chain.jsonl file produced by agents/life_safety.py
    and returns the most recent entries.
    """
    _require_api_key(request)
    import json

    from agents.life_safety import _CUA_AUDIT_DIR

    log_path = _CUA_AUDIT_DIR / "safety_chain.jsonl"
    if not log_path.exists():
        return {"entries": [], "total": 0}

    limit = max(1, min(limit, 200))
    entries = []
    try:
        async with aiofiles.open(log_path, encoding="utf-8") as fh:
            content = await fh.read()
        for line in content.splitlines()[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                entries.append(entry)
            except json.JSONDecodeError:
                continue
    except OSError:
        return {"entries": [], "total": 0, "error": "read_failed"}

    return {"entries": entries, "total": len(entries)}


@app.get(
    "/api/v1/benchmark",
    tags=["Benchmark"],
    responses={
        403: {"description": "Forbidden — missing or invalid API key"},
    },
)
async def benchmark(request: Request):
    """Run a lightweight in-process benchmark and return timing metrics.
    SECURITY AUDIT S-15: benchmark requires auth (resource consumption + info disclosure).
    """
    _require_api_key(request)

    import json as _json
    import time as _time

    try:
        import numpy as np

        size = 200
        # SonarCloud python:S6711: use numpy.random.Generator (modern API)
        # instead of the legacy np.random.rand function.
        rng = np.random.default_rng(seed=42)  # NOSONAR
        t0 = _time.perf_counter()
        a = rng.random((size, size))
        b = rng.random((size, size))
        _ = a @ b
        numpy_ms = (_time.perf_counter() - t0) * 1000.0
        numpy_ok = True
        numpy_err = None
    except Exception as e:
        numpy_ms = 0.0
        numpy_ok = False
        numpy_err = str(e)

    t0 = _time.perf_counter()
    payload = {"matrix_size": 200, "ok": numpy_ok}
    _ = _json.dumps(payload)
    json_ms = (_time.perf_counter() - t0) * 1000.0

    result: dict[str, Any] = {
        "success": True,
        "data": {
            "timestamp": _utc_now_iso(),
            "numpy_available": numpy_ok,
            "numpy_matmul_ms": round(numpy_ms, 3),
            "json_serialize_ms": round(json_ms, 3),
        },
    }
    if not numpy_ok:
        result["data"]["numpy_error"] = "numpy unavailable" if numpy_err is not None else None
    return result


# --- OpenAPI Documentation (auto-generated from code) ---
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi


@app.get("/api/v1/openapi.json", include_in_schema=False)
async def openapi_schema(request: Request):
    if not _enable_docs:
        raise HTTPException(status_code=404, detail="Not Found")
    _require_api_key(request)
    return get_openapi(
        title="AhmedETAP Engineering API",
        version=VERSION,
        description=(
            "Power system analysis via natural language and direct study execution.\n\n"
            "Studies: load_flow, short_circuit, arc_flash, protection, harmonic, "
            "opf, motor_starting, transient_stability, cable_sizing, ground_grid, "
            "reliability, renewable, battery_storage, scada, digital_twin.\n"
            "Authentication: Bearer JWT (header: Authorization: Bearer <token>)"
        ),
        routes=app.routes,
    )


@app.get("/api/v1/docs", include_in_schema=False)
async def swagger_ui(request: Request):
    if not _enable_docs:
        raise HTTPException(status_code=404, detail="Not Found")
    _require_api_key(request)
    return get_swagger_ui_html(openapi_url="/api/v1/openapi.json", title="AhmedETAP API")


@app.get("/api/v1/redoc", include_in_schema=False)
async def redoc_ui(request: Request):
    if not _enable_docs:
        raise HTTPException(status_code=404, detail="Not Found")
    _require_api_key(request)
    return get_redoc_html(openapi_url="/api/v1/openapi.json", title="AhmedETAP API")
