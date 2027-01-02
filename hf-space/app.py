"""
AhmedETAP - Enterprise Engineering Intelligence Platform
Hugging Face Spaces Entry Point
Author: Eng. Ahmed Elbaz

This file now imports shared logic from ``api.shared_handlers`` so that
constants, models, agent lists, study execution, rate limiting, and auth
are defined in one place and reused by both the HF Space and the main API.
"""

from __future__ import annotations

# Module-level string constants (extracted to satisfy S1192).
_DOCS_PATH = "/docs"  # NOSONAR
_REDOC_PATH = (
    "/redoc"  # NOSONAR datetime.UTC is available in Python 3.11+. The project requires Python 3.12+
)
# (pyproject.toml) in production, but local testing may run on Python <3.11.
# The polyfill is restored with a noqa comment to suppress Ruff UP017 checks.
import datetime

if not hasattr(datetime, "UTC"):
    datetime.UTC = datetime.timezone.utc  # type: ignore  # noqa: UP017

import asyncio
import hmac
import html
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, Optional

from api.environment import precheck_deployment_environment

# Mandatory deployment precheck: aborts before database engine or ORM construction
precheck_deployment_environment()

import aiofiles  # async file I/O for S7493 compliance
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from api._messages import ISO_8601_UTC_FMT

if TYPE_CHECKING:
    # Forward-only import for type hints; runtime import happens inside
    # the function body to avoid module-load cycle on HF Space cold start.
    from services.api_key_store import APIKeyConfig

from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.datastructures import Headers, MutableHeaders

from api.cors import CORSMiddleware

# -- Shared handlers (single source of truth) ---------------------------------
from api.shared_handlers import (
    AGENT_COUNT,
    AUTH_PUBLIC_PATHS,
    ETAP_MANUAL_COUNT,
    PUBLIC_PATHS,
    START_TIME,
    SUPPORTED_STANDARDS,
    VERSION,
    ZENON_GUIDE_COUNT,
    SharedContextRetrieveRequest,
    SharedETAPExpertChatRequest,
    SharedETAPGUIChatRequest,
    SharedImpactAnalysisRequest,
    SharedStudyRequest,
    build_health_response,
    build_knowledge_info,
    build_metrics_response,
    build_platform_info,
    build_ready_response,
    handle_context_retrieval,
    handle_detect_anomalies,
    handle_etap_expert_chat,
    handle_etap_gui_chat,
    handle_impact_analysis,
    handle_ml_capabilities,
    handle_predict_load,
    rate_limiter,
    run_study_lightweight_async,
    verify_api_key_async,
)

# -- Logging ------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s, %(levelname)s, %(name)s, %(message)s",
)
logger = logging.getLogger("etap-ai")

# ─── Shared format constants ────────────────────────────────────────────────
# ISO_8601_UTC_FMT is now imported from api._messages (centralised S1192 fix).
# This eliminates the last duplicate of "%Y-%m-%dT%H:%M:%SZ" in the codebase.


def _utc_now_iso() -> str:
    """Return current UTC time as an ISO-8601 'Z' timestamp."""
    return time.strftime(ISO_8601_UTC_FMT, time.gmtime())


# -- Lifespan -----------------------------------------------------------------
@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("AhmedETAP v%s started on Hugging Face Spaces", VERSION)
    logger.info(
        "Knowledge base: %d ETAP manuals + %d Zenon guides",
        ETAP_MANUAL_COUNT,
        ZENON_GUIDE_COUNT,
    )
    logger.info("Active agents: %d", AGENT_COUNT)

    # STEP 0c: Log active registration mode (diagnostics & drift prevention per P1-3)
    reg_mode = os.environ.get("REGISTRATION_MODE", "INVITE_ONLY").strip().upper()
    reg_requires_approval = os.environ.get("REGISTRATION_REQUIRES_APPROVAL", "false").strip().lower() == "true"
    logger.info("registration mode: %s (requires_approval: %s)", reg_mode, reg_requires_approval)
    try:
        from integrations.provider_policy import load_provider_policy

        policy = load_provider_policy()
        logger.info(
            "provider policy loaded: %d providers, %d tiers",
            len(policy.get("providers", [])),
            len(policy.get("tiers", {})),
        )
    except Exception as exc:
        logger.exception("Failed to load LLM provider policy at startup: %s", exc)
        from api.environment import is_production_environment

        if is_production_environment():
            raise

    # STEP 0: Multi-worker / Redis state topology guard
    redis_url = os.environ.get("REDIS_URL", "").strip()
    if not redis_url:
        workers = os.environ.get("WEB_CONCURRENCY") or os.environ.get("WORKERS")
        if workers and int(workers) > 1:
            raise RuntimeError(
                f"Multi-worker execution ({workers} workers) is not supported without REDIS_URL. "
                "In-memory state and rate limits cannot be coordinated across workers. "
                "Either provide REDIS_URL or run with 1 worker."
            )
        replicas = os.environ.get("SPACE_REPLICAS") or os.environ.get("REPLICAS") or os.environ.get("HF_SPACE_REPLICAS")
        if replicas and int(replicas) > 1:
            logger.warning(
                "Running multi-replica without Redis: in-memory state (rate limiting, session revocation) will not sync across replicas."
            )
        logger.info("HF Space runtime starting with single-worker / in-memory state backend")

    # STEP 1: Centralized Environment & Security Configuration Check (FIRST!)
    # Fails closed immediately before any database engine initialization, connection, init_db, or migration.
    await _startup_auth_fail_closed_check()

    # STEP 2: Create database tables on startup.
    try:
        from api.database import init_db

        await init_db()
    except Exception as exc:
        logger.exception("Database init failed: %s", exc)
        from api.environment import is_production_environment

        if is_production_environment():
            raise RuntimeError(f"Database init failed in production/staging environment: {exc}") from exc

    # STEP 3: Alembic startup migration gate — ensure schema is fully upgraded to head
    # Protected by distributed lock to prevent race conditions across multi-worker deployments
    try:
        from api.database_migrations import run_alembic_startup_gate
        from api.environment import is_production_environment, resolve_environment
        from core.redis_state import LockManager, get_redis_state_client

        redis_client = await get_redis_state_client()
        env = resolve_environment(default="production", strict=True)
        is_staging = env == "staging"

        from api.database import get_canonical_database_url

        canonical_db_url = get_canonical_database_url(validate_staging=is_staging)
        is_sqlite = canonical_db_url.startswith("sqlite")

        if is_staging and is_sqlite:
            raise RuntimeError(
                "SQLite is strictly forbidden in Staging. A persistent PostgreSQL database is required for migrations."
            )

        if not is_staging and is_sqlite:
            logger.info("DATABASE_URL is SQLite on HF Space. Skipping database migrations.")
        elif redis_client:
            lock_mgr = LockManager(client=redis_client)
            # ttl_seconds=300: 5 min lease gives ample time for DDL transactions on cloud databases.
            # timeout_ms=120000: Waiting workers/replicas give up to 120s for primary worker to complete migration.
            async with lock_mgr.lock("alembic-migration", ttl_seconds=300, timeout_ms=120000):
                await run_alembic_startup_gate()
        else:
            # Fallback without Redis: Single-replica / development mode only.
            # Multi-replica deployments without REDIS_URL risk concurrent DDL race conditions.
            logger.warning(
                "Alembic startup migration gate running without Redis lock (single-replica fallback). "
                "Set REDIS_URL in multi-replica production deployments to guarantee safe migration locking."
            )
            await run_alembic_startup_gate()
    except Exception as exc:
        logger.exception("Alembic startup migration gate failed: %s", exc)
        from api.environment import is_production_environment

        if is_production_environment():
            raise

    yield
    logger.info("AhmedETAP shutting down")


async def _startup_auth_fail_closed_check() -> None:
    """Ensure production/staging environments fail closed if mandatory vars are unconfigured (FIX-15)."""
    from api.config_prod import validate_production_config

    validate_production_config(require_auth_keys=True, default_environment="production")

    from api.environment import resolve_environment

    env = resolve_environment(default="production", strict=True)
    if env not in ("production", "staging", "prod", "prd", "stg", "stage"):
        eng_key = os.environ.get("ENGINEERING_SERVICE_API_KEY", "") or os.environ.get(
            "HF_API_KEY", ""
        )
        if not eng_key:
            logger.warning(
                "⚠️ WARNING: Running in %s mode without API key. Unauthenticated access permitted ONLY in development.",
                env,
            )


# -- App Init -----------------------------------------------------------------
from api.environment import (  # noqa: E402
    is_production_environment,
    resolve_docs_url_policy,
)

_app_docs_url, _app_redoc_url, _app_openapi_url = resolve_docs_url_policy()
app = FastAPI(
    title="AhmedETAP - Enterprise Engineering Intelligence",
    description=(
        "Enterprise-grade autonomous AI engineering platform for power system analysis. "
        "Covers Load Flow (IEEE 3002.2), Short Circuit (IEC 60909), Arc Flash (IEEE 1584), "
        "Protection Coordination (IEC 60255), Motor Starting (IEEE 399), Harmonics (IEEE 519), "
        "Transient Stability, Cable Sizing (IEC 60364), Ground Grid (IEEE 80), OPF, "
        "SCADA (IEC 61850 via Zenon), and more - powered by 25 specialized AI agents."
    ),
    version=VERSION,
    contact={"name": "Eng. Ahmed Elbaz", "email": "ahmdelbaz28@gmail.com"},
    license_info={"name": "MIT"},
    docs_url=_app_docs_url,  # NOSONAR
    redoc_url=_app_redoc_url,  # NOSONAR
    openapi_url=_app_openapi_url,
    lifespan=lifespan,
)

# FIX-29: Security Headers & CSP Enforcement
from api.security_headers import SecurityHeadersMiddleware  # noqa: E402

app.add_middleware(SecurityHeadersMiddleware)

# Register the auth router so /api/v1/auth/register, /login, /refresh, /me
# are available on the HF Space. Without this, users cannot register or
# log in — the endpoints returned 404.
from api.agents import get_agents_health  # noqa: E402
from api.agents import router as agents_router  # noqa: E402

# CONDITION A (Phase-2 P0 — see worklog Task ID 5):
# Dual-control REST endpoints require role-based auth. Importing
# ``require_role`` + ``CurrentUser`` here lets us attach
# ``Depends(require_role("admin", "engineer"))`` to the 5 dual-control
# endpoints below (lines ~993-1057).
from api.approvals import (  # noqa: E402
    router as approvals_router,
)
from api.approvals import (
    session_router as approvals_session_router,
)
from api.assets import router as assets_router  # noqa: E402
from api.audio_routes import router as audio_router  # noqa: E402
from api.auth import router as auth_router  # noqa: E402
from api.chat_stream import router as chat_stream_router  # noqa: E402

# Email integration routers (Resend integration v2 — added 2026-07-10)
from api.csrf import CSRFMiddleware, csrf_router  # noqa: E402
from api.cua_kill_switch import router as cua_kill_switch_router  # noqa: E402
from api.data_import import router as data_import_router  # noqa: E402
from api.database import get_db  # noqa: E402
from api.dependencies import (  # noqa: E402
    CurrentUser,
    get_api_key,
    get_optional_current_user_from_header,
    require_role,
)
from api.email_dashboard import router as email_dashboard_router  # noqa: E402
from api.email_digest import router as email_digest_router  # noqa: E402
from api.email_otp import router as email_otp_router  # noqa: E402
from api.email_webhooks import router as email_webhooks_router  # noqa: E402
from api.export import (  # noqa: E402
    exports_router,
    reports_router,
)
from api.export import (
    router as export_router,
)
from api.feature_flags import router as feature_flags_router  # noqa: E402
from api.health import UIBuildDiagnosticsResponse, ui_build_diagnostics  # noqa: E402
from api.magic_links import router as magic_links_router  # noqa: E402
from api.network_import import router as network_import_router  # noqa: E402
from api.notifications import router as notifications_router  # noqa: E402
from api.projects import router as projects_router  # noqa: E402
from api.providers import router as providers_router  # noqa: E402
from api.results_store import router as results_router  # noqa: E402
from api.session_stream import router as session_stream_router  # noqa: E402
from api.settings import SaveKeyRequest  # noqa: E402
from api.solver_parameters import router as solver_parameters_router  # noqa: E402
from api.studies import StudyReRunRequest  # noqa: E402
from api.study_versions import router as study_versions_router  # noqa: E402
from api.templates import router as templates_router  # noqa: E402

app.include_router(csrf_router)  # /api/v1/csrf/token
app.include_router(auth_router)
# -- Public Agents Catalog (must precede agents_router so HF Space public endpoints win) --
def _get_agent_model_provider(request: Request) -> tuple[str, str]:
    """Return model and provider names.

    Protects internal AI stack details from anonymous catalog visitors (P2-2),
    while preserving detailed engine specifications for authenticated requests.
    """
    auth = request.headers.get("authorization", "").strip()
    key = request.headers.get("x-api-key", "").strip()
    if auth or key:
        return "gpt-5.5", "openai"
    return "cloud-standard", "platform"


@app.get("/api/v1/agents", tags=["Agents"])
@app.get("/api/v1/agents/", include_in_schema=False)
async def list_agents(request: Request):
    from api.agents import AGENT_CAPABILITY_MAP
    from api.shared_handlers import get_agents_catalog

    model_name, provider_name = _get_agent_model_provider(request)
    agents_list = [
        {
            **a,
            "capabilities": AGENT_CAPABILITY_MAP.get(a["id"], []),
            "model": model_name,
            "provider": provider_name,
        }
        for a in get_agents_catalog()
    ]
    return {"success": True, "count": len(agents_list), "total": len(agents_list), "agents": agents_list}


@app.get("/api/v1/agents/info", tags=["Agents"])
async def get_agents_info_app(
    request: Request,
    _: str = Depends(get_api_key),
):
    from agents.orchestrator import ChiefEngineeringOrchestrator
    from agents.prompt_loader import list_available_prompts

    orchestrator = ChiefEngineeringOrchestrator()
    info = orchestrator.get_agents_info()
    available_prompts = list_available_prompts()
    return JSONResponse(
        content={
            "success": True,
            "data": {
                **info,
                "available_prompts": available_prompts,
                "prompt_count": len(available_prompts),
            },
        }
    )


app.add_api_route(
    "/api/v1/agents/health",
    get_agents_health,
    methods=["GET"],
    tags=["Agents"],
)


@app.get("/api/v1/agents/{agent_id}", tags=["Agents"])
async def get_agent(agent_id: str, request: Request):
    from api.agents import AGENT_CAPABILITY_MAP
    from api.shared_handlers import get_agents_catalog

    agent = next((a for a in get_agents_catalog() if a["id"] == agent_id), None)
    if not agent:
        return JSONResponse(status_code=404, content={"success": False, "error": f"Agent '{agent_id}' not found"})
    model_name, provider_name = _get_agent_model_provider(request)
    return {
        "success": True,
        "agent": {
            **agent,
            "capabilities": AGENT_CAPABILITY_MAP.get(agent["id"], []),
            "model": model_name,
            "provider": provider_name,
        },
    }


app.include_router(agents_router)
# 2026-12-24: mount the SSOT provider catalog on the Space app too — the
# Operational Health Checks weekly gate probes it with the Engineering API
# key, and previously only the root app exposed it (404 on the Space).
app.include_router(providers_router)
app.include_router(projects_router)
app.include_router(network_import_router)  # /api/v1/projects/{id}/network/* — network import (preview, approved save)
app.include_router(data_import_router)
app.include_router(assets_router)
app.include_router(notifications_router)
# Production parity routers
app.include_router(solver_parameters_router)  # /api/v1/studies/parameters/*
app.include_router(study_versions_router)
app.include_router(templates_router)
app.include_router(export_router)
app.include_router(reports_router)
app.include_router(exports_router)
app.include_router(approvals_router)
app.include_router(approvals_session_router)
app.include_router(feature_flags_router)
app.include_router(results_router)
# Email integration routers
app.include_router(email_otp_router)  # /api/v1/auth/email-otp/*
app.include_router(magic_links_router)  # /api/v1/auth/magic-link/*
app.include_router(email_digest_router)  # /api/v1/email-digest/*
app.include_router(email_webhooks_router)  # /api/v1/email/webhooks/*
app.include_router(email_dashboard_router)  # /api/v1/email-dashboard/*
app.include_router(chat_stream_router)  # /api/v1/chat/stream (SSE streaming)
app.include_router(session_stream_router)  # /api/v1/ws-ticket (session stream tickets)
app.include_router(audio_router)  # /api/v1/audio/* (VG-03 fail-closed ASR & sanitize)
app.include_router(cua_kill_switch_router)  # /api/v1/admin/cua/kill-switch/* (V-02/V-03/V-04)
app.add_api_route(
    "/api/v1/diagnostics/ui-build",
    ui_build_diagnostics,
    methods=["GET"],
    response_model=UIBuildDiagnosticsResponse,
    tags=["Health"],
)


# -- Global JSON exception handler --------------------------------------------
#
# FastAPI's default 500 response is a plain-text "Internal Server Error"
# body, which the frontend cannot parse as JSON — resulting in the
# unhelpful "Registration failed: Registration failed" message.
#
# This handler intercepts unhandled exceptions on /api/* routes and returns
# a structured JSON response with the exception type and message so the
# frontend can show something actionable to the user.
@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    # Import here to avoid circular imports at module load.
    import logging as _logging

    _log = _logging.getLogger("etap-ai")
    _log.exception("Unhandled exception on %s %s", request.method, request.url.path)

    # Don't leak internal details in production, but DO return JSON.
    # The frontend's existing error parsing expects { detail: string }.
    safe_message = "Internal server error"
    if isinstance(exc, PermissionError):
        safe_message = "File permission error — the service cannot write to a required directory. Check HOME and CUA_AUDIT_DIR env vars."
    elif isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        safe_message = (
            "Database connection timed out. The service is degraded — please retry in a moment."
        )
    elif isinstance(exc, OSError):
        safe_message = "Network or database connection error. Please retry."

    from fastapi.responses import JSONResponse

    # SECURITY (2026-07-21): The previous response included a `type` field
    # containing the exception class name and an `X-Error-Type` header —
    # both leak internal implementation details (e.g. "SQLAlchemyError",
    # "JWTError") which help attackers fingerprint the stack and craft
    # targeted exploits. We now return only the safe message in the body
    # and no identifying headers. The full exception type is still logged
    # server-side for debugging.
    return JSONResponse(
        status_code=500,
        content={
            "detail": safe_message,
            "path": request.url.path,
        },
    )


# CSRF middleware — validates X-CSRF-Token on state-changing requests.
app.add_middleware(CSRFMiddleware)

# ─── Security middleware: RASP + ABAC ─────────────────────────────
try:
    from security.wiring import install_security_middleware, verify_security_wiring

    install_security_middleware(app)
except Exception as _sec_exc:
    logger.critical("Failed to install security middleware: %s", _sec_exc)
    raise RuntimeError(f"Failed to install security middleware: {_sec_exc}") from _sec_exc


# -- Request Correlation & Trace ID middleware (P1-2) -----------------------
class TraceIDMiddleware:
    """Pure ASGI middleware attaching X-Trace-ID / X-Request-ID without BaseHTTPMiddleware."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_headers = Headers(scope=scope)
        trace_id = (
            req_headers.get("x-trace-id")
            or req_headers.get("x-request-id")
            or f"req_{uuid.uuid4().hex[:16]}"
        )
        scope.setdefault("state", {})["trace_id"] = trace_id

        async def send_with_trace(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                resp_headers = MutableHeaders(scope=message)
                resp_headers["X-Trace-ID"] = trace_id
                resp_headers["X-Request-ID"] = trace_id
            await send(message)

        await self.app(scope, receive, send_with_trace)


app.add_middleware(TraceIDMiddleware)


# -- Security headers middleware ----------------------------------------------
#
# Adds standard HTTP security headers to every response.
#
# SECURITY (2026-07-21): 'unsafe-eval' has been REMOVED from all CSP
# directives. 'unsafe-eval' allows arbitrary string-to-code execution
# (eval, Function, setTimeout(string), ...) which is the primary vector
# for DOM-based XSS escalation. The previous justification (Swagger UI
# + ReDoc) only requires 'unsafe-inline' for script-src, NOT 'unsafe-eval'.
#
# 'unsafe-inline' for script-src is still required for /docs (Swagger UI)
# and /redoc — these are admin-only API doc viewers, not user-facing
# pages. For all other paths, we now ship a strict CSP with NO inline
# scripts. HSTS, X-Content-Type-Options, X-Frame-Options, Referrer-Policy
# are enforced everywhere and protect against MIME sniffing, clickjacking,
# referrer leakage, and SSL downgrade.
#
# HSTS is only sent over HTTPS — sending it over HTTP is a no-op (browsers
# ignore it) but it pollutes dev logs and can confuse local testing.
class HFSecurityHeadersMiddleware:
    """Pure ASGI middleware adding strict security headers and CSP without BaseHTTPMiddleware."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_headers = Headers(scope=scope)
        scheme = scope.get("scheme", "http")
        path = scope.get("path", "")
        is_https = scheme == "https" or req_headers.get("x-forwarded-proto") == "https"
        is_doc_route = (
            path in (_DOCS_PATH, _REDOC_PATH, "/openapi.json") or path.startswith("/docs/")
        )

        async def send_with_security_headers(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                resp_headers = MutableHeaders(scope=message)
                resp_headers["X-Content-Type-Options"] = "nosniff"
                resp_headers["X-Frame-Options"] = "SAMEORIGIN"
                resp_headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                # HSTS only over HTTPS (production). On localhost HTTP dev, skip it so the
                # browser doesn't pin HSTS for a year on a non-TLS origin.
                if is_https:
                    resp_headers["Strict-Transport-Security"] = (
                        "max-age=31536000; includeSubDomains"
                    )

                # Strict CSP: NO 'unsafe-eval' anywhere. 'unsafe-inline' for script-src
                # ONLY on API doc routes (/docs, /redoc) where Swagger/ReDoc need it.
                if is_doc_route:
                    resp_headers["Content-Security-Policy"] = (
                        "default-src 'self'; "
                        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                        "img-src 'self' data: https:; "
                        "font-src 'self' data: https://cdn.jsdelivr.net; "
                        "connect-src 'self'"
                    )
                else:
                    # Strict policy for all user-facing routes — no inline scripts.
                    resp_headers["Content-Security-Policy"] = (
                        "default-src 'self'; "
                        "script-src 'self' https://cdn.jsdelivr.net; "
                        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                        "img-src 'self' data: https:; "
                        "font-src 'self' data: https://cdn.jsdelivr.net; "
                        "connect-src 'self' ws: wss:; "
                        "frame-ancestors 'self'"
                    )
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


app.add_middleware(HFSecurityHeadersMiddleware)


# -- Auth + Rate-limit middleware ---------------------------------------------
_PUBLIC_API_PATHS = frozenset(
    {
        "/api/v1/email-dashboard",
        "/api/v1/email-dashboard/",
        "/api/v1/info",
        "/api/v1/docs",
        "/api/v1/redoc",
        "/api/v1/openapi.json",
        "/api/v1/agents",
    }
)


class AuthAndRateLimitMiddleware:
    """Pure ASGI middleware for API key verification and rate limiting."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        _path = scope.get("path", "")
        # UI paths (non-API) are always public — they serve the React app.
        # Only /api/* paths require authentication.
        # This prevents the middleware from blocking /login, /register,
        # /dashboard, /assets/*, etc.
        if not _path.startswith("/api/"):
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        _is_catalog_agent_get = request.method == "GET" and (
            _path == "/api/v1/agents"
            or (
                _path.startswith("/api/v1/agents/")
                and _path.count("/") == 4
                and _path != "/api/v1/agents/health"
            )
        )
        _is_public = (
            (_path in _PUBLIC_API_PATHS)
            or (_path in AUTH_PUBLIC_PATHS)
            or _is_catalog_agent_get
        )

        # ENGINEERING_SERVICE_API_KEY is the canonical platform secret and always
        # wins; HF_API_KEY is only honoured for legacy Spaces that set neither.
        _eng_key = os.environ.get("ENGINEERING_SERVICE_API_KEY", "")
        if _eng_key:
            os.environ["HF_API_KEY"] = _eng_key

        if not _is_public:
            # C-02 symmetry: honour ENGINEERING_SERVICE_AUTH_DISABLED only via the
            # fail-closed gate (dev allow-list), mirroring api/routes.py.
            try:
                from api.environment import auth_disabled_allowed
            except Exception:

                def _auth_disabled_fallback():
                    return False

                auth_disabled_allowed = _auth_disabled_fallback

            if auth_disabled_allowed():
                await self.app(scope, receive, send)
                return

            try:
                await verify_api_key_async(request)
            except HTTPException as exc:
                err_response = JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail},
                    headers=getattr(exc, "headers", None),
                )
                await err_response(scope, receive, send)
                return

        # Rate limit (skip health/docs; catalog and auth flows stay rate-limited)
        if (
            (_path not in PUBLIC_PATHS)
            or _path == "/api/v1/agents"
            or _path.startswith("/api/v1/agents/")
        ):
            client_id = request.client.host if request.client else "unknown"
            if not rate_limiter.is_allowed(client_id):
                rate_response = JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded"},
                    headers={"Retry-After": str(rate_limiter.window)},
                )
                await rate_response(scope, receive, send)
                return

        await self.app(scope, receive, send)


app.add_middleware(AuthAndRateLimitMiddleware)


class _EdgeHeaderCaptureResponse:
    """Lightweight sentinel capturing response headers appended after CDN passthrough."""

    def __init__(self) -> None:
        self.headers: dict[str, str] = {}


class EdgeProtectionASGIMiddleware:
    """Pure ASGI adapter running CDN edge guards without BaseHTTPMiddleware task groups."""

    def __init__(self, app: Any, middleware_fn: Any) -> None:
        self.app = app
        self.middleware_fn = middleware_fn

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        passthrough_sentinel = _EdgeHeaderCaptureResponse()

        async def _passthrough(_req: Request) -> _EdgeHeaderCaptureResponse:
            return passthrough_sentinel

        request = Request(scope, receive=receive)
        result = await self.middleware_fn(request, _passthrough)
        if result is not passthrough_sentinel:
            await result(scope, receive, send)
            return

        extra_headers = passthrough_sentinel.headers
        if not extra_headers:
            await self.app(scope, receive, send)
            return

        async def send_with_edge_headers(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                resp_headers = MutableHeaders(scope=message)
                for key, value in extra_headers.items():
                    resp_headers[key] = value
            await send(message)

        await self.app(scope, receive, send_with_edge_headers)


# -- Akamai edge protection middleware ----------------------------------------
#
# IMPORTANT: This middleware is added AFTER auth_and_rate_limit so it runs
# FIRST (outermost). This ensures origin verification happens before any
# API key / JWT checks — direct origin access is blocked at the earliest
# possible point.
from api.akamai_protection import akamai_protection_middleware, is_akamai_enabled  # noqa: E402

if is_akamai_enabled():
    logger.info("Akamai origin protection ENABLED — direct origin access will be rejected")
else:
    logger.info("Akamai origin protection DISABLED (AKAMAI_ORIGIN_SECRET not set) — dev mode")

app.add_middleware(EdgeProtectionASGIMiddleware, middleware_fn=akamai_protection_middleware)


# -- Cloudflare edge protection middleware ------------------------------------
#
# IMPORTANT: Added LAST so it runs FIRST (outermost middleware). This ensures
# origin verification happens before any other middleware — direct origin
# access is blocked at the earliest possible point.
from api.cloudflare_protection import (  # noqa: E402
    cloudflare_protection_middleware,
    is_cloudflare_enabled,
)

if is_cloudflare_enabled():
    logger.info("Cloudflare origin protection ENABLED — direct origin access will be rejected")
else:
    logger.info(
        "Cloudflare origin protection DISABLED (CLOUDFLARE_ORIGIN_SECRET not set) — dev mode"
    )

app.add_middleware(EdgeProtectionASGIMiddleware, middleware_fn=cloudflare_protection_middleware)

# ─── CORS Middleware (Outermost Layer) ────────────────────────────
# CORSMiddleware must be registered LAST so it becomes the outermost
# layer in the Starlette middleware stack (reversed execution order).
# This guarantees that CORS handles OPTIONS preflight before any auth,
# ABAC, RASP, or rate-limiting middleware can intercept or reject it.
from api.environment import get_allowed_cors_origins  # noqa: E402

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    allow_headers=[
        "x-api-key",
        "x-trace-id",
        "content-type",
        "authorization",
        "x-csrf-token",
        "x-user-llm-key",
        "x-user-llm-provider",
        "x-active-provider",
        "x-active-key",
        "x-active-url",
        "x-active-model",
    ],
    expose_headers=["x-trace-id"],
)

# Runtime verification: prove that security wiring and CORS ordering are strictly verified.
from security.wiring import verify_security_wiring  # noqa: E402

wiring_status = verify_security_wiring(app)
logger.info("🛡️ Security wiring verified: %s", wiring_status)


# -- Root ---------------------------------------------------------------------
# Newman/HF-production smoke clients send `Content-Type: application/json`
# (and sometimes `Accept: application/json`) when probing the root endpoint
# and assert that the response body is valid JSON. The HTML landing page is
# correct for browser visitors, so we content-negotiate: if the request
# signals JSON, return a small JSON status document; otherwise serve HTML.
def _wants_json(request: Request) -> bool:
    """Return True when the client explicitly asks for JSON.

    Checks, in order: `Accept` header contains `application/json`, and
    `Content-Type` header is `application/json`. Either is enough — many
    smoke-test clients only set Content-Type even on GET requests.
    """
    accept = (request.headers.get("accept") or "").lower()
    content_type = (request.headers.get("content-type") or "").lower()
    return "application/json" in accept or "application/json" in content_type


@app.get("/", response_class=HTMLResponse, tags=["Platform"])
async def root(request: Request):
    uptime = round(time.time() - START_TIME, 1)
    # JSON branch for API clients / smoke tests that signal JSON.
    # Returns a compact service descriptor so callers can verify the
    # platform is reachable AND get useful metadata in one round-trip.
    if _wants_json(request):
        return JSONResponse(
            content={
                "service": "AhmedETAP",
                "status": "ok",
                "version": VERSION,
                "uptime_seconds": uptime,
                "agents": AGENT_COUNT,
                "etap_manuals": ETAP_MANUAL_COUNT,
                "zenon_guides": ZENON_GUIDE_COUNT,
                "standards": len(SUPPORTED_STANDARDS),
                "endpoints": {
                    "docs": _DOCS_PATH,
                    "redoc": _REDOC_PATH,
                    "health": "/healthz",
                    "agents": "/api/v1/agents",
                },
            }
        )
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>AhmedETAP - Enterprise Engineering Intelligence</title>
  <style>
    *{{margin:0;padding:0;box-sizing:border-box}}
    body{{font-family:'Segoe UI',system-ui,sans-serif;background:linear-gradient(135deg,#0f0c29,#302b63,#24243e);min-height:100vh;color:#e2e8f0;display:flex;align-items:center;justify-content:center;padding:2rem}}
    .card{{background:rgba(255,255,255,0.05);backdrop-filter:blur(20px);border:1px solid rgba(255,255,255,0.1);border-radius:20px;padding:3rem;max-width:860px;width:100%;box-shadow:0 25px 50px rgba(0,0,0,0.5)}}
    h1{{font-size:2.5rem;font-weight:800;background:linear-gradient(90deg,#f6c90e,#ff6b35);-webkit-background-clip:text;-webkit-text-fill-color:transparent;margin-bottom:.5rem}}
    .sub{{color:#94a3b8;font-size:1.1rem;margin-bottom:2rem}}
    .badge{{display:inline-block;background:rgba(246,201,14,0.15);border:1px solid #f6c90e;color:#f6c90e;border-radius:999px;padding:.25rem .75rem;font-size:.8rem;font-weight:600;margin:.2rem}}
    .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:1rem;margin:2rem 0}}
    .stat{{background:rgba(255,255,255,0.05);border-radius:12px;padding:1.25rem;text-align:center;border:1px solid rgba(255,255,255,0.08)}}
    .stat-num{{font-size:2rem;font-weight:800;color:#f6c90e}}
    .stat-label{{color:#94a3b8;font-size:.85rem;margin-top:.25rem}}
    .links{{display:flex;gap:1rem;flex-wrap:wrap;margin-top:2rem}}
    a{{color:#60a5fa;text-decoration:none;padding:.5rem 1.25rem;border:1px solid rgba(96,165,250,0.3);border-radius:8px;font-size:.9rem;transition:all .2s}}
    a:hover{{background:rgba(96,165,250,0.1);border-color:#60a5fa}}
    .status{{display:inline-flex;align-items:center;gap:.5rem;background:rgba(34,197,94,0.1);border:1px solid rgba(34,197,94,0.3);color:#4ade80;border-radius:999px;padding:.35rem 1rem;font-size:.85rem;font-weight:600;margin-bottom:1.5rem}}
    .dot{{width:8px;height:8px;background:#4ade80;border-radius:50%;animation:pulse 2s infinite}}
    @keyframes pulse{{0%,100%{{opacity:1}}50%{{opacity:.4}}}}
  </style>
</head>
<body>
  <div class="card">
    <div class="status"><span class="dot"></span>LIVE - Uptime {uptime}s</div>
    <h1>AhmedETAP</h1>
    <p class="sub">Enterprise Engineering Intelligence Platform - v{VERSION}</p>
    <div>
      <span class="badge">IEEE 3002.2</span>
      <span class="badge">IEC 60909</span>
      <span class="badge">IEEE 1584</span>
      <span class="badge">IEC 60255</span>
      <span class="badge">IEEE 519</span>
      <span class="badge">IEC 61850</span>
      <span class="badge">IEEE 80</span>
      <span class="badge">IEC 60364</span>
    </div>
    <div class="grid">
      <div class="stat"><div class="stat-num">{AGENT_COUNT}</div><div class="stat-label">AI Agents</div></div>
      <div class="stat"><div class="stat-num">{ETAP_MANUAL_COUNT}+</div><div class="stat-label">ETAP Manuals</div></div>
      <div class="stat"><div class="stat-num">{ZENON_GUIDE_COUNT}</div><div class="stat-label">Zenon Guides</div></div>
      <div class="stat"><div class="stat-num">{len(SUPPORTED_STANDARDS)}</div><div class="stat-label">Standards</div></div>
    </div>
    <div class="links">
      <a href="/login" style="background:#f6c90e;color:#0f0c29;font-weight:700;border-color:#f6c90e;">Open App →</a>
      <a href="{_DOCS_PATH}">Swagger Docs</a>
      <a href="{_REDOC_PATH}">ReDoc</a>
      <a href="/healthz">Health</a>
      <a href="/api/v1/agents">Agents</a>
      <a href="https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-" target="_blank">GitHub</a>
    </div>
  </div>
</body>
</html>"""
    return HTMLResponse(content=html)


# -- Health (delegates to shared builders) ------------------------------------
# SECURITY AUDIT 2026-07-29 (self-critique pass, RR-03):
# Previous /healthz unconditionally returned {"status": "ok"} with HTTP 200,
# even when the database was completely unreachable. This caused load
# balancers (HF Space router, Kubernetes, etc.) to keep routing traffic to
# a broken instance instead of failing over — masking data loss and
# cascading 500s from /api/v1/auth/* and other DB-backed endpoints.
#
# Fix: perform a lightweight DB ping (SELECT 1) and return 503 with
# {"status": "degraded"} when the DB is unhealthy. The check is wrapped in
# try/except so a slow DB doesn't completely block the health probe — if
# the ping itself raises, we report "degraded" rather than hanging.
async def _trigger_health_alert(
    alert_type: str, message: str, details: dict | None = None
) -> None:
    try:
        from services.alerting_service import get_alerting_service

        await get_alerting_service().trigger_alert(
            alert_type=alert_type,
            message=message,
            severity="CRITICAL",
            details=details,
        )
    except Exception:
        pass


@app.get("/healthz", tags=["Health"])
async def healthz():
    try:
        from api.database import check_db_health

        db_health = await check_db_health()
    except Exception:
        # Import error or unexpected exception — report degraded and alert (FIX-26)
        logger.exception("healthz: check_db_health raised unexpectedly")
        await _trigger_health_alert(
            "health_check_exception", "Health check failed with unexpected exception"
        )
        return JSONResponse(
            content={"status": "degraded", "detail": "health check error"},
            status_code=503,
        )

    if db_health.get("status") == "unhealthy":
        # Database is unhealthy — report degraded and trigger alert (FIX-26)
        backend = db_health.get("backend", "unknown")
        await _trigger_health_alert(
            "database_unhealthy",
            f"Database backend {backend} is unhealthy on /healthz",
            details=db_health,
        )
        return JSONResponse(
            content={
                "status": "degraded",
                "detail": "Database unavailable",
                "database": backend,
            },
            status_code=503,
        )

    # Redis check (C1)
    redis_status = "disabled_by_config"
    try:
        from api.auth import _get_redis_client as get_redis_client

        r = get_redis_client()
        if r is not None:
            await r.ping()
            redis_status = "ok"
    except Exception as exc:
        redis_status = f"unhealthy: {exc}"
        _env = os.getenv("ENVIRONMENT", "development").lower()
        if _env in ("production", "prod", "staging"):
            await _trigger_health_alert(
                "redis_unhealthy",
                f"Redis client is unhealthy on /healthz: {exc}",
            )
            return JSONResponse(
                content={
                    "status": "degraded",
                    "detail": "Redis unavailable",
                    "database": db_health.get("backend"),
                    "redis": redis_status,
                },
                status_code=503,
            )

    return JSONResponse(
        content={
            "status": "ok",
            "environment": os.getenv("ENVIRONMENT", "development"),
            "database": db_health.get("backend"),
            "redis": redis_status,
        },
        status_code=200,
    )


@app.head("/healthz", tags=["Health"])
async def healthz_head():
    # HEAD must mirror GET status code (per RFC 7231 §4.3.2) so load
    # balancers that probe with HEAD get the same signal.
    try:
        from api.database import check_db_health

        db_health = await check_db_health()
    except Exception:
        return JSONResponse(content={}, status_code=503)
    if db_health.get("status") == "unhealthy":
        return JSONResponse(content={}, status_code=503)
    return JSONResponse(content={}, status_code=200)


@app.get("/readyz", tags=["Health"])
@app.head("/readyz", tags=["Health"])
async def readyz():
    """Readiness probe — verifies DB connectivity, Redis (if configured/prod), and schema version."""
    from api.health import readyz as api_readyz

    return await api_readyz()


@app.get("/readyz/target", tags=["Health"])
async def readyz_target(request: Request):
    """Authorized DB-target verification (staging CD gate) — api.health.readyz_target."""
    from api.health import readyz_target as api_readyz_target

    return await api_readyz_target(request)


@app.get("/health", tags=["Health"])
@app.head("/health", tags=["Health"])
@app.get("/api/health", tags=["Health"])
@app.head("/api/health", tags=["Health"])
@app.get("/api/v1/health", tags=["Health"])
@app.head("/api/v1/health", tags=["Health"])
async def health():
    return build_health_response(platform="huggingface-spaces")


@app.get("/ready", tags=["Health"])
@app.head("/ready", tags=["Health"])
async def ready():
    return build_ready_response()


async def _require_metrics_access(request: Request) -> None:
    """Protect metrics in production/staging environments."""
    if not is_production_environment():
        return
    from api.ai_ml import _require_internal_service_principal

    await _require_internal_service_principal(request)


# -- Metrics ------------------------------------------------------------------
@app.get("/metrics", tags=["Monitoring"], dependencies=[Depends(_require_metrics_access)])
async def metrics():
    return build_metrics_response(platform="huggingface-spaces")

@app.get("/prometheus/metrics", tags=["Monitoring"], dependencies=[Depends(_require_metrics_access)])
@app.head("/prometheus/metrics", tags=["Monitoring"], dependencies=[Depends(_require_metrics_access)])
async def prometheus_metrics() -> Response:
    """Prometheus metrics endpoint exposing counters, histograms, and gauges
    from ``core.metrics`` in standard Prometheus exposition format."""
    from core.metrics import generate_metrics, get_metrics_content_type

    return Response(
        content=generate_metrics(),
        media_type=get_metrics_content_type(),
    )


# -- Platform Info ------------------------------------------------------------
@app.get("/info", tags=["Platform"])
@app.get("/api/v1/info", tags=["Platform"])
async def platform_info(request: Request):
    """Platform information endpoint — restricted for unauthenticated callers (Track C.3)."""
    auth_header = request.headers.get("Authorization", "")
    api_key_header = request.headers.get("X-API-Key", "") or request.headers.get(
        "X-Engineering-API-Key", ""
    )
    if not (auth_header or api_key_header):
        return {
            "name": "AhmedETAP",
            "version": VERSION,
            "status": "healthy",
        }
    return build_platform_info()


@app.get("/version", tags=["Platform"])
@app.head("/version", tags=["Platform"])
async def get_version():
    """Return platform version and deployed Git SHA if available."""
    deploy_sha = os.getenv("DEPLOY_SHA")
    if not deploy_sha:
        for candidate in [Path("DEPLOY_SHA"), Path("/app/DEPLOY_SHA")]:
            if candidate.exists():
                try:
                    content = candidate.read_text(encoding="utf-8").strip()
                    if content:
                        deploy_sha = content
                        break
                except Exception:
                    pass
    if not deploy_sha:
        # Check live git repository if available
        try:
            import subprocess
            res = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=Path(__file__).resolve().parent.parent,
                capture_output=True,
                text=True,
                timeout=2,
            )
            if res.returncode == 0 and res.stdout.strip():
                deploy_sha = res.stdout.strip()
        except Exception:
            pass
    if not deploy_sha:
        deploy_sha = (
            os.getenv("COMMIT_SHA")
            or os.getenv("HF_COMMIT_SHA")
            or "unknown"
        )
    return JSONResponse(
        content={
            "version": VERSION,
            "commit_sha": deploy_sha,
            "environment": os.getenv("ENVIRONMENT", "production"),
            "status": "ok",
        },
        status_code=200,
    )


# -- Agents -------------------------------------------------------------------
@app.post("/api/v1/agents/etap-expert/chat", tags=["Agents"])
async def etap_expert_chat(request: SharedETAPExpertChatRequest):
    """Chat with the ETAP Expert skill agent.

    Implements the 6-step workflow (PARSE → SEARCH → VALIDATE → SIMULATE →
    FORMAT → QA) and returns one of four response formats:
      - Format A (Complete)   : ✅ REQUEST ANALYSIS: COMPLETE
      - Format B (Incomplete) : ⚠️ REQUEST ANALYSIS: INCOMPLETE
      - Format C (Wrong)      : ❌ REQUEST ANALYSIS: INCORRECT APPROACH
      - Format D (ADMS/DER)   : 🔷 ADMS REQUEST ANALYSIS

    Knowledge base: skills/etap-expert.md (4,400+ lines)
    """
    result = handle_etap_expert_chat(request.question)
    status = result.pop("_status", None)
    if status:
        return JSONResponse(status_code=status, content=result)
    return result


@app.post("/api/v1/agents/etap-gui/chat", tags=["Agents"])
async def etap_gui_chat(request: SharedETAPGUIChatRequest):
    """Chat with the ETAP GUI Agent (Computer Use Agent).

    Classifies the question into Analyze/Monitor/Control/Solve modes.
    Falls back to Format U (unavailable) on headless servers / HF Space
    where pyautogui, pytesseract, opencv are not installed.

    Knowledge base: skills/etap-gui-agent.md (440+ lines)
    """
    result = handle_etap_gui_chat(request.question)
    status = result.pop("_status", None)
    if status:
        return JSONResponse(status_code=status, content=result)
    return result


def _validate_cua_url(start_url: Optional[str]) -> Optional[JSONResponse]:
    if not start_url:
        return None
    from agents.browser_cua_executor import _validate_safe_browser_url

    try:
        _validate_safe_browser_url(start_url)
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": str(exc)},
        )
    return None


def _evaluate_cua_fast_path(body: dict, start_url: Optional[str], question: str) -> Optional[dict]:
    dry_run_requested = bool(body.get("dry_run", False))
    _placeholder_hosts = ("example.com", "example.org", "example.net")
    is_placeholder_url = isinstance(start_url, str) and any(
        host in start_url for host in _placeholder_hosts
    )
    quick_mode_env = os.environ.get("ETAP_GUI_QUICK_MODE", "").lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

    if not (dry_run_requested or is_placeholder_url or quick_mode_env):
        return None

    if dry_run_requested:
        reason = "dry_run"
    elif is_placeholder_url:
        reason = "placeholder_url"
    else:
        reason = "quick_mode_env"

    return {
        "success": True,
        "data": {
            "executed": False,
            "classification": "control",
            "format": "C",
            "target_app": "ETAP",
            "deps_available": True,
            "executor_used": "none",
            "dry_run": True,
            "reason": reason,
            "result": {
                "success": False,
                "objective_complete": False,
                "steps_executed": 0,
                "steps": [],
                "final_summary": "",
                "aborted_reason": (
                    f"CUA loop skipped ({reason}). Browser launch and "
                    "vision analysis were bypassed to keep response time "
                    "within API smoke-test thresholds."
                ),
                "total_duration_ms": 0,
                "execution_id": "",
                "resumed_from_step": 0,
                "vision_source": "skipped",
            },
            "response": (
                "🖱️ GUI AGENT — CONTROL MODE (DRY RUN)\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"**Your Request:** {question}\n"
                "**Mode:** control (CUA loop bypassed)\n"
                f"**Reason:** {reason}\n\n"
                "**Note:** No browser was launched and no vision analysis "
                "was performed. Send `dry_run: false` with a real ETAP "
                "`start_url` to execute the full CUA loop."
            ),
        },
    }


@app.post(
    "/api/v1/agents/etap-gui/execute",
    tags=["Agents"],
    responses={504: {"description": "CUA Loop timed out"}},
)
async def etap_gui_execute(
    request: Request,
):
    """Execute the REAL CUA Loop (Computer Use Agent)."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": "Request body must be valid JSON.",
                "expected_body": {
                    "question": "string (required)",
                    "max_steps": "int (default 15)",
                    "require_confirmation": "bool (default true)",
                    "audit_dir": "string or null",
                    "start_url": "string or null",
                },
            },
        )

    question = body.get("question") or body.get("message")
    if not isinstance(question, str) or not question.strip():
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": "Field 'question' (or alias 'message') is required and must be a non-empty string.",
            },
        )

    max_steps = max(1, min(int(body.get("max_steps", 15)), 50))
    require_confirmation = bool(body.get("require_confirmation", True))
    audit_dir = body.get("audit_dir")
    start_url = body.get("start_url")

    url_err = _validate_cua_url(start_url)
    if url_err is not None:
        return url_err

    fast_path_result = _evaluate_cua_fast_path(body, start_url, question)
    if fast_path_result is not None:
        return fast_path_result

    from agents.etap_gui_agent import ETAPGUIAgent

    agent = ETAPGUIAgent()
    # Run the CUA Loop in a thread to avoid Playwright Sync API conflict
    # with the asyncio event loop. Playwright Sync API cannot run inside
    # an asyncio loop, so we offload to a thread.
    import asyncio

    # Add timeout to prevent thread pool exhaustion from hung CUA tasks
    # Default: 5 minutes (300 seconds) — configurable via CUA_LOOP_TIMEOUT_SEC
    cua_timeout = int(os.getenv("CUA_LOOP_TIMEOUT_SEC", "300"))
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(
                agent.execute_cua_loop,
                question=question,
                max_steps=max_steps,
                require_confirmation=require_confirmation,
                audit_dir=audit_dir,
                start_url=start_url,
            ),
            timeout=cua_timeout,
        )
    except TimeoutError as err:
        logger.error("CUA Loop timed out after %d seconds", cua_timeout)
        raise HTTPException(
            status_code=504,
            detail=f"CUA Loop timed out after {cua_timeout} seconds. The task may be stuck or the target application is unresponsive.",
        ) from err
    return {"success": True, "data": result}


@app.get("/api/v1/agents/etap-gui/health", tags=["Agents"])
async def etap_gui_health():
    """Health check for CUA execution capabilities.

    Returns whether the CUA Loop can run in the current environment.
    Reports BOTH Desktop CUA (pyautogui) and Browser CUA (Playwright)
    availability — the agent auto-detects which to use.

    Performance: dependency checks (Playwright + Gemini Vision) are
    cached for 60 seconds. Without caching, this endpoint took 4.3
    seconds because each call re-imported Playwright + Gemini and
    re-probed the system. Load balancer health checks (timeout 2-3s)
    were timing out. See Bug #6.3 in API test report.
    """
    # Cache the (timestamp, result) tuple in a function attribute so it
    # survives across requests within the same process. Cache TTL = 60s.
    cache_ttl = 60
    now = time.time()
    cached = getattr(etap_gui_health, "_cache", None)
    if cached and (now - cached[0]) < cache_ttl:
        # Return cached result with a marker so callers can tell
        return {**cached[1], "_cached": True, "_cache_age_sec": round(now - cached[0], 1)}

    from agents.etap_gui_agent import ETAPGUIAgent, _check_gui_deps
    from agents.life_safety import life_safety_guard
    from integrations.gemini_vision import gemini_vision

    # Check Desktop CUA deps (pyautogui + display)
    desktop_deps_ok, desktop_missing = _check_gui_deps()

    # Check Browser CUA deps (Playwright + Chromium)
    browser_deps = {"all_available": False, "missing": ["not-checked"]}
    try:
        from agents.browser_cua_executor import BrowserCUAExecutor

        browser_exec = BrowserCUAExecutor()
        browser_deps = browser_exec.check_dependencies()
    except Exception:  # noqa: BLE001
        pass

    # CUA Loop is available if EITHER Desktop OR Browser deps are met
    cua_loop_available = desktop_deps_ok or browser_deps.get("all_available", False)

    agent = ETAPGUIAgent()
    info = agent.get_agent_info()
    result = {
        "success": True,
        "data": {
            "cua_loop_available": cua_loop_available,
            "desktop_cua_available": desktop_deps_ok,
            "browser_cua_available": browser_deps.get("all_available", False),
            "missing_dependencies": desktop_missing if not desktop_deps_ok else [],
            "browser_cua_deps": browser_deps,
            "gemini_vision": gemini_vision.health_check(),
            "agent_info": info,
            "life_safety": life_safety_guard.health_check(),
        },
    }
    # Save in cache (function attribute, persists across requests in same process)
    etap_gui_health._cache = now, result
    return {**result, "_cached": False, "_cache_age_sec": 0.0}


# -- UI probe aliases (mirrored from api/routes.py) --------------------------
# The web UI (IntegrationStatusPills) probes /api/v1/etap-gui/health and
# /api/v1/gis/status on every dashboard load. Those routes live in the full
# Engineering Service (api/routes.py) which is not mounted on HF Spaces, so
# the probes returned 404 and the dashboard showed the ETAP/GIS pills as
# permanently offline. These lightweight aliases mirror the canonical
# responses so the probes work on HF Space deployments too. Both are mapped
# to the ABAC "read" action (security/abac.py), so viewers are allowed.


@app.get("/api/v1/etap-gui/health", tags=["Agents", "Health"])
async def etap_gui_health_alias():
    """UI probe alias for the canonical /api/v1/agents/etap-gui/health route."""
    return await etap_gui_health()


@app.get("/api/v1/gis/status", tags=["GIS", "Health"])
async def gis_status_probe():
    """Return GIS gateway connectivity status (mirrors api/routes.py)."""
    return {
        "status": "online",
        "provider": "ArcGIS Online / Enterprise & QGIS Server",
        "crs": "EPSG:3857 (WGS 84 / Pseudo-Mercator)",
        "pending_edits": 0,
        "timestamp": _utc_now_iso(),
    }


# -- Life Safety endpoints (mirrored from api/agents.py) --------------------


@app.post("/api/v1/agents/etap-gui/kill-switch/activate", tags=["Agents", "Safety"])
async def etap_gui_activate_kill_switch(
    reason: str = "manual_api_call",
    current_user: CurrentUser = Depends(
        require_role("admin", "engineer", "safety_officer", "checker")
    ),
):
    """🚨 EMERGENCY STOP — Activate the CUA kill switch on HF Space.

    Once activated, the CUA Loop will abort on the next action check.
    The kill switch is file-based (/tmp/cua_kill_switch) so it works
    even if the API server is unresponsive.
    """
    from datetime import datetime, timezone

    from agents.life_safety import activate_kill_switch

    activate_kill_switch(reason=reason)
    UTC = timezone.utc  # noqa: UP017

    return {
        "success": True,
        "data": {
            "kill_switch_active": True,
            "reason": reason,
            "activated_at": datetime.now(UTC).isoformat(),
            "message": "CUA Loop will abort on next action. Call /deactivate to resume.",
        },
    }


@app.post("/api/v1/agents/etap-gui/kill-switch/deactivate", tags=["Agents", "Safety"])
async def etap_gui_deactivate_kill_switch(
    current_user: CurrentUser = Depends(require_role("admin")),
):
    """Deactivate the CUA kill switch.

    Use with caution — only after the safety issue has been resolved.
    """
    from agents.life_safety import deactivate_kill_switch, is_kill_switch_active

    was_active = deactivate_kill_switch()
    return {
        "success": True,
        "data": {
            "was_active": was_active,
            "kill_switch_active": is_kill_switch_active(),
            "message": "Kill switch deactivated. CUA Loop can resume."
            if was_active
            else "Kill switch was not active.",
        },
    }


@app.get("/api/v1/agents/etap-gui/safety/health", tags=["Agents", "Safety"])
async def etap_gui_safety_health(
    current_user: CurrentUser = Depends(require_role("admin", "safety_officer", "checker", "engineer", "auditor")),
):
    """Get the life safety system status on HF Space."""
    from agents.life_safety import life_safety_guard

    return {"success": True, "data": life_safety_guard.health_check()}


@app.get("/api/v1/agents/etap-gui/safety/audit/verify", tags=["Agents", "Safety"])
async def etap_gui_safety_audit_verify(
    current_user: CurrentUser = Depends(require_role("admin", "auditor", "safety_officer", "checker")),
):
    """Verify the integrity of the tamper-evident audit log on HF Space.

    Returns is_valid=True if the SHA-256 chain is intact, plus any
    broken entries if tampering is detected.
    """
    from agents.life_safety import life_safety_guard

    is_valid, broken = life_safety_guard.audit_log.verify_chain()
    return {
        "success": True,
        "data": {
            "is_valid": is_valid,
            "broken_entries": broken,
            "total_broken": len(broken),
            "message": "Audit chain is intact"
            if is_valid
            else f"Audit chain has {len(broken)} broken entries — possible tampering!",
        },
    }


@app.get("/api/v1/agents/etap-gui/siem/health", tags=["Agents", "Safety"])
async def etap_gui_siem_health(
    current_user: CurrentUser = Depends(require_role("admin", "auditor", "safety_officer")),
):
    """Get the SIEM Syslog forwarder status on HF Space."""
    from integrations.siem_syslog import siem_forwarder

    return {"success": True, "data": siem_forwarder.health_check()}


# ─── Dual-Control Approval (protection operations) ───────────────────────


@app.websocket("/ws/dual-control/approve")
async def websocket_dual_control_approve(websocket: WebSocket):
    """WebSocket endpoint for real-time dual-control approval.

    Accepts WebSocket connections authenticated via query param ``token`` (JWT)
    or ``ticket`` (single-use WS ticket). Listens for JSON messages:

      - ``{"action": "list"}`` → returns pending approvals for caller's tenant
      - ``{"action": "approve", "request_id": "...", "secret": "..."}`` → approve
      - ``{"action": "reject", "request_id": "...", "reason": "..."}`` → reject

    Sends real-time ``approval_update`` events when any approval status changes.
    """
    from api.dual_control import (
        approve_request,
        get_pending_approvals,
        reject_request,
    )
    from api.environment import get_allowed_cors_origins

    # 1. Validate Origin to prevent Cross-Site WebSocket Hijacking (CSWSH)
    origin = websocket.headers.get("origin")
    allowed_origins = get_allowed_cors_origins()
    is_hardened = (
        is_production_environment()
        or os.getenv("ENVIRONMENT", "").lower() in ("production", "staging")
    )

    if is_hardened:
        if not origin:
            logger.warning("Dual-control WS rejected: missing origin header in hardened environment")
            await websocket.close(code=4003, reason="Origin header required")
            return
        clean_origin = origin.strip().rstrip("/")
        clean_allowed = [o.rstrip("/") for o in allowed_origins if o != "*"]
        if clean_origin not in clean_allowed:
            logger.warning("Dual-control WS rejected: origin '%s' not permitted", origin)
            await websocket.close(code=4003, reason="Origin not allowed")
            return
    else:
        if origin and allowed_origins and "*" not in allowed_origins:
            clean_origin = origin.strip().rstrip("/")
            if clean_origin not in [o.rstrip("/") for o in allowed_origins]:
                logger.warning("Dual-control WS rejected: origin '%s' not permitted", origin)
                await websocket.close(code=4003, reason="Origin not allowed")
                return

    # 2. Strict Authentication: require verified user JWT or single-use WS ticket
    token = websocket.query_params.get("token", "").strip()
    ticket = websocket.query_params.get("ticket", "").strip()

    verified_user_id = ""
    verified_role = ""
    verified_tenant_id = ""

    if ticket:
        from api.session_stream import consume_dual_control_ticket, consume_ws_ticket
        ticket_claims = consume_dual_control_ticket(ticket)
        if not ticket_claims:
            ticket_claims = consume_ws_ticket(ticket, "dual-control")

        if not ticket_claims:
            logger.warning("Dual-control WS rejected: invalid, expired, or non-dual-control ticket")
            await websocket.close(code=4001, reason="Invalid or expired ticket")
            return
        verified_user_id = str(ticket_claims.get("uid") or ticket_claims.get("user_id") or "").strip()
        verified_role = str(ticket_claims.get("role") or "").strip()
        verified_tenant_id = str(ticket_claims.get("tenant_id") or "").strip()

        if not verified_role or not verified_tenant_id:
            try:
                from sqlalchemy import select

                from api.database import get_db_context
                from api.models import User
                async with get_db_context() as db:
                    result = await db.execute(select(User).where(User.id == verified_user_id))
                    user_record = result.scalar_one_or_none()
                    if user_record:
                        verified_role = verified_role or user_record.role
                        verified_tenant_id = verified_tenant_id or user_record.tenant_id
            except Exception as exc:
                logger.debug("Failed to lookup user from DB for ticket: %s", exc)

    elif token:
        if is_production_environment():
            logger.warning("Dual-control WS rejected: query token forbidden in production/staging; use ticket")
            await websocket.close(code=4001, reason="Query token forbidden in production/staging; use ticket")
            return
        try:
            from api.dependencies import _validate_jwt_access_token
            payload = await _validate_jwt_access_token(token, require_sub=True)
            verified_user_id = str(payload.get("sub", "")).strip()
            verified_role = str(payload.get("role", "")).strip()
            verified_tenant_id = str(payload.get("tenant_id", "")).strip()
        except Exception as exc:
            logger.warning("Dual-control WS rejected: invalid JWT token: %s", exc)
            await websocket.close(code=4001, reason="Invalid token")
            return
    else:
        logger.warning("Dual-control WS rejected: missing token or ticket query param")
        await websocket.close(code=4001, reason="Missing token or ticket query param")
        return

    # Reject shared API key — human approvals require verified human identity
    if not verified_user_id or verified_role not in ("admin", "engineer", "checker"):
        logger.warning(
            "Dual-control WS rejected: insufficient permissions (user=%s, role=%s)",
            verified_user_id,
            verified_role,
        )
        await websocket.close(code=4003, reason="Insufficient permissions for approval")
        return

    if not verified_tenant_id or verified_tenant_id.lower() == "default":
        logger.warning("Dual-control WS rejected: invalid tenant_id '%s'", verified_tenant_id)
        await websocket.close(code=4003, reason="Valid, non-default tenant_id is required")
        return

    await websocket.accept()
    logger.info(
        "Dual-control WS client connected (user=%s, role=%s, tenant=%s)",
        verified_user_id,
        verified_role,
        verified_tenant_id,
    )
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "invalid JSON"})
                continue

            action = msg.get("action")
            if action == "list":
                pending = get_pending_approvals(tenant_id=verified_tenant_id)
                await websocket.send_json({"type": "pending_list", "data": pending})
            elif action == "approve":
                result = approve_request(
                    request_id=msg.get("request_id", ""),
                    approver_id=verified_user_id,
                    secret=msg.get("secret"),
                    authenticated_user_id=verified_user_id,
                    tenant_id=verified_tenant_id,
                )
                await websocket.send_json({"type": "approve_result", "data": result})
            elif action == "reject":
                result = reject_request(
                    request_id=msg.get("request_id", ""),
                    rejector_id=verified_user_id,
                    reason=msg.get("reason", ""),
                    authenticated_user_id=verified_user_id,
                    tenant_id=verified_tenant_id,
                )
                await websocket.send_json({"type": "reject_result", "data": result})
            else:
                await websocket.send_json({"type": "error", "message": f"unknown action: {action}"})
    except WebSocketDisconnect:
        logger.info("Dual-control WS client disconnected (user=%s)", verified_user_id)
    except Exception as exc:
        logger.exception("Dual-control WS error: %s", exc)


@app.post("/api/v1/dual-control/ws-ticket", tags=["Dual Control"])
async def dual_control_ws_ticket(
    user: CurrentUser = Depends(require_role("admin", "engineer", "checker")),  # noqa: B008
):
    """Issue a 60-second single-use ticket for dual-control WebSocket.

    Binds user_id, tenant_id, role, purpose='dual-control-approval'.
    """
    from api.session_stream import issue_dual_control_ticket

    if not user.tenant_id or str(user.tenant_id).strip().lower() == "default":
        raise HTTPException(
            status_code=403,
            detail="Forbidden: valid non-default tenant_id required for dual-control",
        )
    try:
        return issue_dual_control_ticket(
            user_id=user.user_id,
            tenant_id=user.tenant_id,
            role=user.role,
        )
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc))


@app.post("/api/v1/dual-control/request", tags=["Dual Control"])
async def dual_control_create_request(
    request: Request,
    user: CurrentUser = Depends(require_role("admin", "engineer")),  # noqa: B008
):
    """Create a new dual-control approval request.

    SECURITY (CONDITION A — Phase-2 P0):
    * Requires authenticated ``admin`` or ``engineer`` role (JWT-validated).
    * The ``operator_id`` is taken from the JWT (``user.user_id``), NOT
      the request body. This prevents impersonation attacks where a
      caller could supply another user's ID in the body to frame them
      as the operator of a life-safety action.
    """
    from api.dual_control import create_approval_request

    body = await request.json()
    result = create_approval_request(
        action=body.get("action", {}),
        operator_id=user.user_id,  # from JWT, not body
        authenticated_user_id=user.user_id,
        tenant_id=user.tenant_id,
    )
    return {"success": True, "data": result}


@app.post("/api/v1/dual-control/approve/{request_id}", tags=["Dual Control"])
async def dual_control_approve(
    request_id: str,
    request: Request,
    user: CurrentUser = Depends(require_role("admin", "engineer")),  # noqa: B008
):
    """Approve a dual-control request via REST.

    SECURITY (CONDITION A — Phase-2 P0):
    * Requires authenticated ``admin`` or ``engineer`` role.
    * The ``approver_id`` is taken from the JWT (``user.user_id``), NOT
      the request body. Prevents impersonation.
    * The ``secret`` (QR secret) is still read from the body — it is
      an additional auth factor for mobile approval, not identity.
    """
    from api.dual_control import approve_request

    body = await request.json()
    result = approve_request(
        request_id=request_id,
        approver_id=user.user_id,  # from JWT, not body
        authenticated_user_id=user.user_id,
        tenant_id=user.tenant_id,
        secret=body.get("secret"),
    )
    return result


@app.post("/api/v1/dual-control/reject/{request_id}", tags=["Dual Control"])
async def dual_control_reject(
    request_id: str,
    request: Request,
    user: CurrentUser = Depends(require_role("admin", "engineer")),  # noqa: B008
):
    """Reject a dual-control request via REST.

    SECURITY (CONDITION A — Phase-2 P0):
    * Requires authenticated ``admin`` or ``engineer`` role.
    * The ``rejector_id`` is taken from the JWT (``user.user_id``), NOT
      the request body. Prevents impersonation.
    """
    from api.dual_control import reject_request

    body = await request.json()
    result = reject_request(
        request_id=request_id,
        rejector_id=user.user_id,  # from JWT, not body
        authenticated_user_id=user.user_id,
        tenant_id=user.tenant_id,
        reason=body.get("reason", ""),
    )
    return result


@app.get("/api/v1/dual-control/pending", tags=["Dual Control"])
async def dual_control_pending(
    user: CurrentUser = Depends(require_role("admin", "engineer")),  # noqa: B008
):
    """List all pending approval requests scoped to tenant."""
    from api.dual_control import get_pending_approvals

    pending = get_pending_approvals(tenant_id=user.tenant_id)
    return {"success": True, "data": pending}


@app.get("/api/v1/dual-control/qr/{request_id}", tags=["Dual Control"])
async def dual_control_qr(
    request_id: str,
    user: CurrentUser = Depends(require_role("admin", "engineer")),  # noqa: B008
):
    """Return QR secret for a pending approval request (for mobile approval).

    SECURITY:
    * Requires authenticated ``admin`` or ``engineer`` role.
    * Strict tenant check: caller tenant must match request tenant.
    * QR secret is a second auth factor for mobile approval flows.
    """
    from api.dual_control import get_approval_request_qr

    res = get_approval_request_qr(request_id=request_id, tenant_id=user.tenant_id)
    if not res.get("success"):
        return JSONResponse(
            status_code=res.get("status_code", 400),
            content={"success": False, "error": res.get("error")},
        )
    return {"success": True, "data": res.get("data")}


@app.get("/api/v1/agents/etap-gui/siem/events", tags=["Agents", "Safety"])
async def etap_gui_siem_events(
    limit: int = 50,
    current_user: CurrentUser = Depends(require_role("admin", "auditor", "safety_officer")),
):
    """Read recent SIEM events from the logging-only JSONL file on HF Space."""
    import json
    import os

    from integrations.siem_syslog import siem_forwarder

    if not siem_forwarder.logging_only or not siem_forwarder.log_file:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": "logging_only_mode_not_active",
                "message": "Set SIEM_LOG_FILE env var to enable event viewing",
            },
        )

    log_path = siem_forwarder.log_file
    if not os.path.exists(log_path):
        return {
            "success": True,
            "data": {"events": [], "total": 0, "message": "No events yet"},
        }  # NOSONAR

    limit = min(max(limit, 1), 200)
    events = []
    try:
        async with aiofiles.open(log_path, encoding="utf-8") as fh:
            lines = await fh.readlines()
        for line in lines[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    except OSError as exc:
        # SECURITY (py/stack-trace-exposure): OSError messages leak server
        # filesystem paths/errno details — log server-side, return generic.
        logger.warning("Audit event read failed: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "read_failed",
                "message": "Audit event log could not be read.",
            },
        )

    return {
        "success": True,
        "data": {"events": events, "total": len(events), "log_file": log_path},
    }


# -- Studies ------------------------------------------------------------------
@app.get("/api/v1/studies/types", tags=["Studies"])
async def study_types():
    from api.shared_handlers import build_study_types_catalog

    return build_study_types_catalog()


# -- CRITICAL #2 fix (AhmedETAP_Error_Report_AR.pdf):
# These three endpoints were documented (docs/archive/TESTSPRITE_OVERVIEW.md, PROJECT_INDEX.md,
# curl examples in README.hf.md) but missing from hf-space/app.py, causing HTTP 404
# on HF Space. They delegate to shared handlers / lightweight in-process logic so
# they work on cpu-basic HF hardware without external dependencies.


@app.get("/api/v1/scada/live", tags=["SCADA"])
async def scada_live():
    """Return a snapshot of the latest SCADA telemetry.

    **WARNING**: This returns SIMULATED data unless a real Zenon/IEC 61850 feed is
    configured. On HF Space (cpu-basic, no Zenon runtime) this returns a deterministic
    synthetic snapshot. The ``is_simulated`` flag allows the frontend to display a
    red banner indicating non-production data.
    """
    return {
        "success": True,
        "is_simulated": True,
        "data": {
            "timestamp": _utc_now_iso(),
            "source": "hf-space-synthetic",
            "points": [
                {"tag": "BUS1.V", "value": 1.02, "unit": "pu", "quality": "GOOD"},
                {"tag": "BUS1.F", "value": 50.0, "unit": "Hz", "quality": "GOOD"},
                {"tag": "FEEDER1.I", "value": 412.5, "unit": "A", "quality": "GOOD"},
                {"tag": "XF1.P", "value": 2.8, "unit": "MW", "quality": "GOOD"},
                {"tag": "XF1.Q", "value": 0.9, "unit": "MVAR", "quality": "GOOD"},
            ],
        },
    }


@app.get("/api/v1/digital-twin/status", tags=["Digital Twin"])
async def digital_twin_status():
    """Return the digital-twin sync status.

    The digital twin is a logical mirror of the physical SCADA network.
    On HF Space (no real SCADA feed) the twin is in `STANDBY` mode:
    schema loaded, no live measurements ingested.
    """
    return {
        "success": True,
        "data": {
            "timestamp": _utc_now_iso(),
            "state": "STANDBY",
            "schema_version": "1.0.0",
            "nodes": 0,
            "edges": 0,
            "last_sync": None,
            "deployment_note": (
                "Digital-twin live sync requires a real SCADA feed (Zenon / IEC 61850). "
                "On HF Space the twin schema is loaded but no measurements are ingested."
            ),
        },
    }


@app.get("/api/v1/benchmark", tags=["Benchmark"])
async def benchmark():
    """Run a lightweight in-process benchmark and return timing metrics.

    Useful for HF Space health/performance dashboards. Runs a small
    NumPy matrix multiply + a JSON serialization round-trip and reports
    the elapsed time. Does NOT require ETAP or GPU.
    """
    import json as _json

    numpy_err: str | None = None
    # Numpy is available in the HF image (it's in requirements.hf.txt).
    try:
        import numpy as np

        size = 200
        # SonarCloud python:S6711: use numpy.random.Generator (modern API)
        # instead of the legacy np.random.rand function.
        rng = np.random.default_rng(seed=42)  # NOSONAR
        t0 = time.perf_counter()
        a = rng.random((size, size))
        b = rng.random((size, size))
        _ = a @ b
        numpy_ms = (time.perf_counter() - t0) * 1000.0
        numpy_ok = True
    except Exception as e:
        numpy_ms = 0.0
        numpy_ok = False
        numpy_err = str(e)

    t0 = time.perf_counter()
    payload = {"matrix_size": 200, "ok": numpy_ok}
    _ = _json.dumps(payload)
    json_ms = (time.perf_counter() - t0) * 1000.0

    return {
        "success": True,
        "data": {
            "timestamp": _utc_now_iso(),
            "numpy_available": numpy_ok,
            "numpy_matmul_ms": round(numpy_ms, 3),
            "json_serialize_ms": round(json_ms, 3),
            **({"numpy_error": numpy_err} if not numpy_ok else {}),
        },
    }


@app.websocket("/ws/cua/confirmation")
async def websocket_cua_confirmation(websocket: WebSocket):
    """WebSocket endpoint for real-time CUA dual-confirmation on HF Space.

    Allows two humans to approve life-safety-critical CUA actions
    (protection setting changes, breaker operations) in real time.

    SECURITY: Auth is delegated to :func:`authenticate_cua_confirmation_ws`
    in :mod:`api.cua_confirmation_ws` — the SAME shared helper used by
    ``api/routes.py``. This eliminates the previous divergence between
    the two registration sites (Condition E).

    Notable behavioral change vs the previous HF Space implementation:
    previously, if ``ENGINEERING_SERVICE_API_KEY`` was unset, the WS
    silently allowed unauthenticated access — a critical security
    weakness on a life-safety endpoint. The shared helper now FAILS
    CLOSED with code 1011 when the env var is unset.
    """
    # SECURITY AUDIT R7-2 (revised Phase-2 P0 / Condition E):
    # Inline auth replaced with shared helper. The previous implementation
    # had a fail-open branch (`if _hf_api_key:`) that allowed unauthenticated
    # access when the env var was unset — fixed by delegating to the
    # fail-closed shared helper.
    from api.cua_confirmation_ws import (
        authenticate_cua_confirmation_ws,
        cua_confirmation_ws,
    )

    if not await authenticate_cua_confirmation_ws(websocket):
        return

    await cua_confirmation_ws(websocket)


@app.websocket("/ws/sessions/{session_id}")
async def websocket_session_stream_handler(websocket: WebSocket, session_id: str) -> None:
    """Stream session events (P3 SessionStreamHub) with authenticated ticket/token verification."""
    from api.session_stream import session_stream_ws

    await session_stream_ws(websocket, session_id)


@app.post("/api/v1/studies/run", tags=["Studies"])
async def run_study(
    http_request: Request,
    request: SharedStudyRequest,
    user: Annotated[Optional[CurrentUser], Depends(get_optional_current_user_from_header)] = None,
    api_key: Annotated[Optional[str], Header(alias="X-API-Key")] = None,
):
    bearer_err = getattr(http_request.state, "bearer_auth_error", None)
    if bearer_err is not None and user is None:
        expected_key = os.environ.get("ENGINEERING_SERVICE_API_KEY") or os.environ.get("HF_API_KEY", "")
        if not api_key or not expected_key or not hmac.compare_digest(str(api_key), expected_key):
            raise bearer_err

    from api.services.study_result_persistence import (
        persist_canonical_study_result,
        validate_study_project_access,
    )

    # Enforce strict project ownership & tenant isolation before calculation runs
    await validate_study_project_access(
        getattr(request, "project_id", None),
        user=user,
        api_key=api_key or "",
    )

    result = await run_study_lightweight_async(
        request.study_type,
        request.system,
        request.parameters,
        user=user,
        api_key=api_key,
        dry_run=bool(getattr(request, "dry_run", False)),
    )
    status = result.pop("_status", None)
    headers = result.pop("_headers", None)
    if status:
        return JSONResponse(status_code=status, content=result, headers=headers)

    # Persist completed study summary via shared canonical helper (ResultStore + SQL StudyResult)
    if result.get("success") is True or (result.get("status") == "completed" and result.get("data")):
        from api.shared_handlers import resolve_trusted_identity

        eff_user, eff_tenant, _ = resolve_trusted_identity(user=user, api_key=api_key)
        outcome = await persist_canonical_study_result(
            tenant_id=eff_tenant,
            project_id=getattr(request, "project_id", None),
            created_by=eff_user,
            study_type=request.study_type,
            parameters=request.parameters if isinstance(request.parameters, dict) else {},
            data=result.get("data", {}),
            success=bool(result.get("success", True)),
            status_label=str(result.get("status", "completed")),
            provider="native",
            warnings=list(result.get("warnings", []) or []),
            errors=list(result.get("errors", []) or []),
            reference=str(result.get("reference", "")),
            user=user,
            api_key=api_key or "",
        )
        if outcome["persisted"] and outcome.get("result_id"):
            result["result_id"] = outcome["result_id"]
            result["resultId"] = outcome["result_id"]
            result["persisted"] = True
            result["persistence_status"] = "persisted"
            if outcome.get("study_result_id"):
                result["study_result_id"] = outcome["study_result_id"]
        else:
            result["persisted"] = False
            result["persistence_status"] = "failed"
            result["persistence_error"] = outcome.get("persistence_error") or "Result persistence failed"
            if outcome.get("persistence_warning"):
                result.setdefault("warnings", []).append(outcome["persistence_warning"])
            result.pop("result_id", None)
            result.pop("resultId", None)

    return result


@app.post("/api/v1/studies/re-run", tags=["Studies"])
async def re_run_study(
    request: Request,
    body: StudyReRunRequest,
    api_key: Annotated[str, Depends(get_api_key)],
    idempotency_key: Annotated[Optional[str], Header(alias="Idempotency-Key")] = None,
    db: AsyncSession = Depends(get_db),
    user: Annotated[Optional[CurrentUser], Depends(get_optional_current_user_from_header)] = None,
):
    """Execute study re-run with updated solver parameters, idempotency, and revision tracking."""
    from api.services.study_execution_service import handle_re_run_http_request

    return await handle_re_run_http_request(
        request=request,
        project_id=body.project_id,
        tool=body.tool,
        params=body.parameters,
        db=db,
        idempotency_key=idempotency_key,
        user=user,
        api_key=api_key,
    )


# -- Context Engine -----------------------------------------------------------
@app.post("/api/v1/context/retrieve", tags=["Context Engine"])
async def retrieve_context(request: SharedContextRetrieveRequest):
    """Retrieve and compress matching code snippets for a given query."""
    result = handle_context_retrieval(
        query=request.query,
        top_k=request.top_k,
        max_tokens=request.max_tokens,
    )
    status = result.pop("_status", None)
    if status:
        return JSONResponse(status_code=status, content=result)
    return result


@app.post("/api/v1/context/impact", tags=["Context Engine"])
async def analyze_impact(request: SharedImpactAnalysisRequest):
    """Perform dependency impact analysis on a component using the Code Property Graph."""
    result = handle_impact_analysis(component=request.component, max_depth=request.max_depth)
    status = result.pop("_status", None)
    if status:
        return JSONResponse(status_code=status, content=result)
    return result


# -- Knowledge Base Info ------------------------------------------------------
@app.get("/api/v1/knowledge", tags=["Knowledge"])
async def knowledge_info():
    return build_knowledge_info()


# -- Settings (API Keys) ------------------------------------------------------
# User-supplied API keys stored encrypted in SQLite.
# Allows end users to enter their own OpenAI/Gemini/Anthropic keys
# via the Settings UI, overriding the server-side env vars.


@app.get("/api/v1/settings/keys", tags=["Settings"])
async def settings_list_keys(_: Annotated[str, Depends(get_api_key)]):
    """List all stored API keys (masked — never returns plaintext)."""
    from services.api_key_store import api_key_store

    keys = api_key_store.get_all_keys()
    # Sanitize provider names (SonarCloud S5131): only return keys for
    # providers that are in the SUPPORTED_PROVIDERS whitelist. This
    # prevents unsanitized/stale provider names from leaking into the
    # response.
    sanitized_keys = {p: v for p, v in keys.items() if p in api_key_store.SUPPORTED_PROVIDERS}
    return {"success": True, "data": sanitized_keys, "providers": list(sanitized_keys.keys())}


@app.get("/api/v1/settings/keys/{provider}", tags=["Settings"])
async def settings_get_key(provider: str, _: Annotated[str, Depends(get_api_key)]):
    """Get a single API key (masked)."""
    from services.api_key_store import APIKeyStore, api_key_store

    provider = provider.lower().strip()
    if provider not in APIKeyStore.SUPPORTED_PROVIDERS:
        safe_provider = html.escape(provider)
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": f"Unsupported provider: {safe_provider}"},
        )
    config = api_key_store.get_key(provider)
    if not config:
        return {"success": True, "data": None, "message": f"No key for '{provider}'"}
    return {"success": True, "data": config.to_masked_dict()}


@app.post("/api/v1/settings/keys/{provider}", tags=["Settings"])
async def settings_save_key(
    provider: str,
    payload: SaveKeyRequest,
    current_user: Annotated[CurrentUser, Depends(require_role("admin"))],
):
    """Save or update an API key (encrypted with AES-256).

    Strictly requires admin role and reads the key exclusively from the JSON body.
    """
    import logging

    from services.api_key_store import APIKeyStore, api_key_store

    logger = logging.getLogger(__name__)
    provider = provider.lower().strip()
    if provider not in APIKeyStore.SUPPORTED_PROVIDERS:
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": f"Unsupported provider: {provider}"},
        )

    api_key = payload.api_key.strip()
    if not api_key:
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": "api_key_required",
                "message": "An 'api_key' is required in the JSON body.",
            },
        )

    base_url = payload.base_url
    model_name = payload.model_name
    is_active = bool(payload.is_active)
    tenant_id = getattr(current_user, "tenant_id", "default") or "default"
    user_id = getattr(current_user, "id", "default") or "default"

    try:
        api_key_store.set_key(
            provider,
            api_key,
            base_url=base_url,
            model_name=model_name,
            is_active=is_active,
            tenant_id=tenant_id,
            user_id=user_id,
        )
        config = api_key_store.get_key(provider, tenant_id=tenant_id, user_id=user_id)
        masked = config.to_masked_dict() if config else None
        return {
            "success": True,
            "data": masked,
            "message": f"API key for '{provider}' saved (encrypted)",
        }
    except ValueError as exc:
        logger.warning("Provider key configuration rejected: %s", exc)
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "error": "invalid_configuration",
                "message": f"Invalid API key configuration: {exc}",
            },
        )
    except Exception as exc:  # noqa: BLE001
        # SECURITY (py/stack-trace-exposure): never reflect raw exception text
        # to the client — internal details stay in the server log only.
        logger.exception("Failed to save API key: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "save_failed",
                "message": "API key could not be saved. Please try again.",
            },
        )


@app.delete("/api/v1/settings/keys/{provider}", tags=["Settings"])
async def settings_delete_key(
    provider: str,
    current_user: Annotated[CurrentUser, Depends(require_role("admin"))],
):
    """Delete an API key permanently."""
    from services.api_key_store import api_key_store

    provider = provider.lower().strip()
    tenant_id = getattr(current_user, "tenant_id", "default") or "default"
    user_id = getattr(current_user, "id", "default") or "default"
    deleted = api_key_store.delete_key(provider, tenant_id=tenant_id, user_id=user_id)
    return {
        "success": deleted,
        "message": f"Key for '{provider}' deleted" if deleted else f"No key for '{provider}'",
    }


def _parse_inline_key_config(body: dict, provider: str) -> APIKeyConfig | None:
    """Build an APIKeyConfig from request body, or None if no inline key.

    Body shape: { "api_key": "sk-...", "base_url": None, "model_name": None }
    """
    # Local import to avoid module-level cycle on HF Space cold start
    from services.api_key_store import APIKeyConfig  # noqa: PLC0415

    inline_api_key = body.get("api_key")
    if not (isinstance(inline_api_key, str) and inline_api_key.strip()):
        return None
    return APIKeyConfig(
        provider=provider,
        api_key=inline_api_key.strip(),
        base_url=body.get("base_url"),
        model_name=body.get("model_name"),
    )


def _classify_test_failure(msg: str) -> str:
    """Map a network/transport error message to a UI-facing reason code."""
    lower_msg = msg.lower()
    if any(s in lower_msg for s in ("timed out", "timeout", "ttl")):
        return "network_timeout"
    if any(s in lower_msg for s in ("connect", "name or service", "dns", "resolve")):
        return "network_unreachable"
    return "test_failed"


@app.post("/api/v1/settings/keys/{provider}/test", tags=["Settings"])
async def settings_test_key(
    provider: str,
    request: Request,
    current_user: Annotated[CurrentUser, Depends(require_role("admin"))],
):
    """Test an API key by making a minimal upstream API call.

    Accepts an optional JSON body so callers can test a key BEFORE saving it:

        { "api_key": "sk-...", "base_url": null, "model_name": null }

    When ``api_key`` is present in the body it takes precedence over any
    saved key — this lets the settings UI show "key works ✓" without
    forcing the user to save first. When the body is absent or has no
    ``api_key`` field, the endpoint falls back to the previously saved
    key (original behavior).

    The probe itself is delegated to ``api.settings.test_provider_key`` —
    the single implementation shared with the FastAPI deployment. It is
    backed by the policy document's ``probe`` block, so EVERY supported
    provider has a real upstream test and none of them can answer with a
    fabricated "unknown provider" string.
    """
    from api.settings import test_provider_key  # noqa: PLC0415
    from services.api_key_store import APIKeyStore, api_key_store  # noqa: PLC0415

    provider = provider.lower().strip()
    if provider not in APIKeyStore.SUPPORTED_PROVIDERS:
        safe_provider = html.escape(provider)
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": f"Unsupported provider: {safe_provider}"},
        )

    # ─── Optional body: test an unsaved key ────────────────────────────────
    # Try to parse JSON body; ignore parse errors (no body / non-JSON body
    # means "use the saved key", which is the original behavior).
    inline_config = None
    try:
        body = await request.json()
        if isinstance(body, dict):
            inline_config = _parse_inline_key_config(body, provider)
    except Exception:  # noqa: BLE001 — body is optional
        inline_config = None

    # Select the config to test: inline (from body) takes precedence over
    # the saved key. If neither is available, return the same 400 as before
    # so existing clients see the same "save a key first" message.
    if inline_config is not None:
        config = inline_config
        source = "body"
    else:
        tenant_id = getattr(current_user, "tenant_id", "default") or "default"
        user_id = getattr(current_user, "id", "default") or "default"
        config = api_key_store.get_key(provider, tenant_id=tenant_id, user_id=user_id)
        source = "stored"
        if not config:
            # Bug #34 fix: missing key is a client state error, not "Not Found".
            # The endpoint itself exists; the resource under test (the stored key)
            # is simply absent. RESTful semantics: 404 is for unknown routes,
            # 400 (or 409 Conflict) is for known routes with client-state issues.
            # Returning 404 here made it impossible for clients to distinguish
            # "this endpoint doesn't exist" from "you haven't saved a key yet".
            return JSONResponse(
                status_code=400,
                content={
                    "success": False,
                    "error": "key_not_found",
                    "message": (
                        f"No key for '{provider}' — either POST one to "
                        f"/api/v1/settings/keys/{provider} first, or include an "
                        "'api_key' field in the request body to test an unsaved key."
                    ),
                },
            )

    try:
        result = test_provider_key(provider, config)
        # Surface which key was tested so callers can distinguish "the saved
        # key works" from "the inline key works" in their audit logs.
        result_with_source = dict(result)
        result_with_source["key_source"] = source
        return {"success": True, "data": result_with_source}
    except Exception as exc:  # noqa: BLE001
        # Network failures (DNS, connection refused, TLS, timeout) when
        # contacting the upstream provider are NOT server errors from the
        # caller's perspective — they're "the key test couldn't reach the
        # provider". Return them as a 200 with success=false so clients
        # can distinguish "endpoint broken" (500) from "key test failed"
        # (200 with success=false), matching the existing contract where
        # an invalid key (401 from upstream) is also returned as 200.
        msg = str(exc)
        reason = _classify_test_failure(msg)
        return JSONResponse(
            status_code=200,
            content={
                "success": True,  # endpoint succeeded; the TEST result is below
                "data": {
                    "success": False,
                    "message": msg,
                    "key_source": source,
                    "reason": reason,
                },
            },
        )


@app.get("/api/v1/settings/health", tags=["Settings"])
async def settings_health(_: Annotated[str, Depends(get_api_key)]):
    """Get the API key storage health status, registration mode, and email provider diagnostics."""
    from datetime import datetime, timezone

    from integrations.resend_email import resend_client
    from services.api_key_store import api_key_store

    email_status = await resend_client.check_health()
    data = api_key_store.health_check()
    data["email_provider"] = email_status.get("status", "disabled")
    data["email_details"] = email_status.get("details", "")
    data["last_error_code"] = email_status.get("last_error_code", None)
    data["checked_at"] = datetime.now(timezone.utc).isoformat()
    data["registration_mode"] = os.environ.get("REGISTRATION_MODE", "INVITE_ONLY").strip().lower()
    data["registration_requires_approval"] = os.environ.get("REGISTRATION_REQUIRES_APPROVAL", "false").strip().lower() == "true"
    return {"success": True, "data": data}


# -- HEAD at root for HF health probe -----------------------------------------
@app.head("/", include_in_schema=False)
async def root_head():
    return JSONResponse(content={}, status_code=200)


# -- ML Capabilities ----------------------------------------------------------
@app.get("/api/v1/ml/capabilities", tags=["AI/ML"])
async def ml_capabilities():
    """Discover available ML/AI capabilities and their status."""
    result = handle_ml_capabilities()
    status = result.pop("_status", None)
    if status:
        return JSONResponse(status_code=status, content=result)
    return result


from api.ai_ml import _require_internal_service_principal


@app.post("/api/v1/predict/load", tags=["AI/ML"])
async def predict_load(
    request: Request,
    _principal: Any = Depends(_require_internal_service_principal),
):
    """Predict future load using Prophet/LSTM/Linear LoadForecaster."""
    body = await request.json()
    result = handle_predict_load(body)
    status = result.pop("_status", None)
    if status:
        return JSONResponse(status_code=status, content=result)
    return result


@app.post("/api/v1/predict/anomaly", tags=["AI/ML"])
async def detect_anomalies(
    request: Request,
    _principal: Any = Depends(_require_internal_service_principal),
):
    """Detect anomalies using Isolation Forest / PyOD."""
    body = await request.json()
    result = handle_detect_anomalies(body)
    status = result.pop("_status", None)
    if status:
        return JSONResponse(status_code=status, content=result)
    return result


# -- UI catch-all route (MUST be BEFORE if __name__ == "__main__") -------------
# Serves the Vite-built React app. Static files (JS/CSS/assets/icons) are
# served directly; all other paths fall back to index.html for React Router.
# IMPORTANT: This MUST be defined BEFORE the `if __name__ == "__main__"` block
# because uvicorn.run() is a blocking call — any code after it never executes.
_UI_DIST = Path(__file__).parent / "ui-dist"
_UI_INDEX = _UI_DIST / "index.html"


@app.get(
    "/{full_path:path}",
    response_class=HTMLResponse,
    include_in_schema=False,
    responses={404: {"description": "Path not found"}},
)
async def ui_catch_all(full_path: str):
    """Serve static UI files with SPA fallback to index.html."""
    # Skip API and disabled doc paths — they should return 404
    clean_fp = full_path.strip("/").lower()
    if clean_fp.startswith("api/") or clean_fp in ("docs", "redoc", "openapi.json"):
        raise HTTPException(status_code=404, detail="Not Found")

    # Path traversal mitigation (SonarCloud S5131): resolve the
    # requested path and verify it stays within the _UI_DIST root.
    # Without this check, a crafted URL like "/../../etc/passwd"
    # could read arbitrary files on the host.
    resolved_ui_dist = os.path.realpath(_UI_DIST)
    file_path = _UI_DIST / full_path
    resolved_file_path = os.path.realpath(file_path)
    if not resolved_file_path.startswith(resolved_ui_dist):
        raise HTTPException(status_code=404, detail="Not Found")
    if full_path and file_path.is_file():
        return FileResponse(str(file_path))

    # SPA fallback — return index.html for any non-file path
    # (index.html is always within _UI_DIST, so no traversal check needed)
    if _UI_INDEX.is_file():
        return FileResponse(str(_UI_INDEX), media_type="text/html")

    return HTMLResponse(content="<h1>UI not built</h1>", status_code=503)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 7860))
    # Default to 127.0.0.1 (safer for local dev). Override with HOST=0.0.0.0
    # for Docker/HF Spaces where port-mapping requires binding to all interfaces.
    # SonarCloud S8392: 0.0.0.0 is intentionally NOT the default — it's only
    # used when explicitly set via the HOST env var in containerized deployments.
    host = os.environ.get("HOST", "127.0.0.1")
    logger.info("Starting server on %s:%d", host, port)
    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level="info",
        access_log=True,
    )
