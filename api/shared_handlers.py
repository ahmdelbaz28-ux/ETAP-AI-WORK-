"""
Shared Handlers & Utilities for AhmedETAP
==========================================

Lightweight, dependency-free implementations of common logic used by both
``api/routes.py`` (via its sub-routers) and ``hf-space/app.py``.

Design principles
-----------------
* **No Redis, Celery, or PostgreSQL** — everything works with in-memory
  alternatives or falls back gracefully.
* **Lazy heavy imports** — numpy, engine, and agent modules are imported
  inside functions so that importing this module never pulls in unavailable
  packages on HF Space.
* **Single source of truth** — VERSION, STUDY_TYPES, AGENTS, and other
  constants live here once.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

UTC = timezone.utc  # noqa: UP017
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from api.dependencies import CurrentUser

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from api._messages import MSG_INTERNAL_ERROR, MSG_INVALID_INPUT

logger = logging.getLogger("etap-ai")

# ---------------------------------------------------------------------------
# Constants — single source of truth
# ---------------------------------------------------------------------------


def _load_version() -> str:
    v_file = Path(__file__).resolve().parent.parent / "VERSION"
    if v_file.exists():
        v = v_file.read_text(encoding="utf-8").strip()
        if v:
            return v
    raise RuntimeError("VERSION file is missing or empty; single source of truth required")


VERSION = _load_version()

# NOTE: AGENT_COUNT is computed from len(AGENTS) at the bottom of the AGENTS list
# (see "AGENT_COUNT = len(AGENTS)" below). Do NOT hardcode it here — the previous
# hardcoded value of 23 drifted out of sync with the actual list length.

def _compute_etap_guide_counts(guide_dir: Path | None = None) -> tuple[int, int]:
    """(manuals_loaded, guide_chunks_loaded) computed from ACTUAL files (2.2).

    Launch remediation 2.2: ETAP_MANUAL_COUNT was hardcoded =35 while /health
    never verified files. Ground truth: etap_user_guide/extraction_summary.json
    records 37 PDFs discovered / 35 successfully extracted / 2,515 pages.
    The guide corpus itself (index/) is deploy-dependent: format v2
    (etap_user_guide/build_guide_corpus.py) keeps the text in per-chapter shards
    referenced by index/master_index.json, so chunks are counted from the shard
    files that actually exist on disk — a missing or partially fetched corpus
    reports honestly (0 or fewer), never a number copied from the manifest."""
    import json as _json

    if guide_dir is None:
        guide_dir = Path(__file__).resolve().parent.parent / "etap_user_guide"
    manuals = 0
    chunks = 0
    try:
        summary = _json.loads((guide_dir / "extraction_summary.json").read_text(encoding="utf-8"))
        manuals = int(summary.get("successful", 0) or 0)
    except Exception:
        manuals = 0
    try:
        master_index = _json.loads((guide_dir / "index" / "master_index.json").read_text(encoding="utf-8"))
        for doc in master_index.get("documents") or []:
            if not isinstance(doc, dict):
                continue
            if doc.get("shard"):
                shard = guide_dir / "index" / str(doc["shard"])
                if shard.is_file():
                    chunks += len(_json.loads(shard.read_text(encoding="utf-8")).get("chunks") or [])
            else:  # legacy inline manifest
                chunks += len(doc.get("chunks") or [])
    except Exception:
        chunks = 0
    return manuals, chunks


_ETAP_MANUALS, _ETAP_GUIDE_CHUNKS = _compute_etap_guide_counts()
ETAP_MANUAL_COUNT: int = _ETAP_MANUALS
ETAP_GUIDE_CHUNKS_LOADED: int = _ETAP_GUIDE_CHUNKS
ZENON_GUIDE_COUNT: int = 4

# Engineering standards supported by the platform — single source of truth.
# Used by build_platform_info() and by the homepage stat card. Adding a new
# standard here automatically updates both places.
#
# Each standard is defined as a module-level constant (SonarCloud S1192:
# string literals should not be duplicated) and aggregated into
# SUPPORTED_STANDARDS below. Importing code should reference these
# constants rather than re-typing the string.
STD_IEEE_3002_2 = "IEEE 3002.2"
STD_IEC_60909 = "IEC 60909"
STD_IEEE_1584 = "IEEE 1584"
STD_IEC_60255 = "IEC 60255"
STD_IEEE_519 = "IEEE 519"
STD_IEC_61850 = "IEC 61850"
STD_IEEE_80 = "IEEE 80"
STD_IEC_60364 = "IEC 60364"
STD_IEEE_399 = "IEEE 399"
STD_IEC_62933 = "IEC 62933"

SUPPORTED_STANDARDS: list[str] = [
    STD_IEEE_3002_2,
    STD_IEC_60909,
    STD_IEEE_1584,
    STD_IEC_60255,
    STD_IEEE_519,
    STD_IEC_61850,
    STD_IEEE_80,
    STD_IEC_60364,
    STD_IEEE_399,
    STD_IEC_62933,
]

START_TIME: float = time.time()
BUILD_TIME: str = datetime.now(UTC).isoformat()

# ---------------------------------------------------------------------------
# Study types — derived canonically from agents.models.StudyType (ADR-0001)
# ---------------------------------------------------------------------------

from agents.models import StudyType

STUDY_TYPES: list[str] = [st.value for st in StudyType] + [
    "ahmed_etap_orchestration",
    "ahmed_etap",
    "optimization",
    "breaker_duty",
]

# ---------------------------------------------------------------------------
# Agents list
# ---------------------------------------------------------------------------

_BASE_AGENTS: list[dict[str, str]] = [
    {
        "id": "load-flow-agent",
        "name": "Load Flow Agent",
        "standard": STD_IEEE_3002_2,
        "status": "active",
    },
    {
        "id": "short-circuit-agent",
        "name": "Short Circuit Agent",
        "standard": STD_IEC_60909,
        "status": "active",
    },
    {
        "id": "arcflash-agent",
        "name": "Arc Flash Agent",
        "standard": STD_IEEE_1584,
        "status": "beta",
    },
    {
        "id": "protection-agent",
        "name": "Protection Agent",
        "standard": STD_IEC_60255,
        "status": "active",
    },
    {
        "id": "motorstarting-agent",
        "name": "Motor Starting Agent",
        "standard": STD_IEEE_399,
        "status": "beta",
    },
    {
        "id": "stability-agent",
        "name": "Stability Agent",
        "standard": STD_IEEE_399,
        "status": "beta",
    },
    {
        "id": "harmonic-agent",
        "name": "Harmonic Analysis Agent",
        "standard": STD_IEEE_519,
        "status": "active",
    },
    {
        "id": "cable-sizing-agent",
        "name": "Cable Sizing Agent",
        "standard": STD_IEC_60364,
        "status": "beta",
    },
    {
        "id": "earth-grid-agent",
        "name": "Earth Grid Agent",
        "standard": STD_IEEE_80,
        "status": "beta",
    },
    {
        "id": "opf-agent",
        "name": "Optimal Power Flow Agent",
        "standard": STD_IEEE_3002_2,
        "status": "active",
    },
    {
        "id": "renewable-agent",
        "name": "Renewable Energy Agent",
        "standard": "IEEE 1547",
        "status": "beta",
    },
    {
        "id": "battery-storage-agent",
        "name": "Battery Storage Agent",
        "standard": STD_IEC_62933,
        "status": "beta",
    },
    {"id": "scada-agent", "name": "SCADA Agent", "standard": STD_IEC_61850, "status": "beta"},
    {
        "id": "digital-twin-agent",
        "name": "Digital Twin Agent",
        "standard": "IEC 61970",
        "status": "beta",
    },
    {
        "id": "predictive-agent",
        "name": "Predictive Maintenance",
        "standard": "ISO 13381",
        "status": "beta",
    },
    {
        "id": "anomaly-agent",
        "name": "Anomaly Detection Agent",
        "standard": "IEEE 1159",
        "status": "beta",
    },
    {
        "id": "coordination-agent",
        "name": "Coordination Agent",
        "standard": STD_IEC_60255,
        "status": "beta",
    },
    {
        "id": "report-agent",
        "name": "Report Generation Agent",
        "standard": STD_IEEE_3002_2,
        "status": "active",
    },
    {
        "id": "validation-agent",
        "name": "Validation Agent",
        "standard": "IEC 60038",
        "status": "active",
    },
    {
        "id": "etap-engineer-agent",
        "name": "ETAP Engineer Agent",
        "standard": "ETAP Manual",
        "status": "active",
    },
    {
        "id": "goal-planner-agent",
        "name": "Goal Planner Agent",
        "standard": "Internal",
        "status": "beta",
    },
    {"id": "weather-agent", "name": "Weather Agent", "standard": "IEC 60721", "status": "beta"},
    {
        "id": "power-system-coordinator",
        "name": "Power System Coordinator",
        "standard": "All",
        "status": "active",
    },
    {
        "id": "etap-expert-agent",
        "name": "ETAP Expert Skill Agent",
        "standard": "IEEE/IEC/NEC/NFPA (all)",
        "status": "active",
        "description": "6-step workflow with Format A/B/C/D responses. Knowledge base: skills/etap-expert.md (4,400+ lines).",
    },
    {
        "id": "etap-gui-agent",
        "name": "ETAP GUI Agent (Computer Use Agent)",
        "standard": "Safety + Audit",
        "status": "pilot-gated",
        "description": "Computer Use Agent for desktop apps (ETAP, Revit, AutoCAD, SCADA, QGIS, ArcGIS). 4 modes: Analyze/Monitor/Control/Solve. Falls back gracefully on headless servers.",
    },
]

_AGENT_TO_CAPABILITY_KEY: dict[str, str] = {
    "load-flow-agent": "load_flow",
    "short-circuit-agent": "short_circuit",
    "arcflash-agent": "arc_flash",
    "protection-agent": "protection_coordination",
    "motorstarting-agent": "motor_starting",
    "stability-agent": "transient_stability",
    "harmonic-agent": "harmonic_analysis",
    "cable-sizing-agent": "cable_sizing",
    "earth-grid-agent": "earth_grid",
    "opf-agent": "optimal_power_flow",
    "renewable-agent": "renewable_integration",
    "battery-storage-agent": "battery_storage",
    "scada-agent": "scada",
    "digital-twin-agent": "digital_twin",
    "predictive-agent": "predictive",
    "anomaly-agent": "anomaly",
    "coordination-agent": "protection_coordination",
    "report-agent": "report",
    "validation-agent": "validation",
    "etap-engineer-agent": "etap_engineer",
    "goal-planner-agent": "goal_planner",
    "weather-agent": "weather",
    "power-system-coordinator": "power_system_coordinator",
    "etap-expert-agent": "etap_expert",
    "etap-gui-agent": "etap_gui",
}


def _resolve_agent_catalog_status(base_status: str, cap_key: Optional[str]) -> str:
    """Resolve truthful agent catalog status from runtime feature flags and gated capability policy.

    The enabled dimension uses the SAME source of truth as execution gating
    (``is_strict_feature_enabled`` — PostgreSQL row + env override, fail-closed),
    so the catalog can never advertise a capability that ``study_executor``
    would refuse to run, nor hide one that it would accept.
    """
    if not cap_key:
        return base_status
    try:
        from api.feature_flags import (
            _FLAGS_INITIALIZED_FROM_DB,
            _RUNTIME_FLAGS_SNAPSHOT,
            DEFAULT_FEATURE_FLAGS,
            GATED_CAPABILITY_KEYS,
            is_strict_feature_enabled,
        )
    except Exception:
        return base_status

    if cap_key in GATED_CAPABILITY_KEYS:
        return "pilot-gated"

    flag_cfg: Optional[dict[str, Any]] = None
    if _FLAGS_INITIALIZED_FROM_DB and cap_key in _RUNTIME_FLAGS_SNAPSHOT:
        flag_cfg = _RUNTIME_FLAGS_SNAPSHOT[cap_key]
    elif cap_key in DEFAULT_FEATURE_FLAGS:
        flag_cfg = DEFAULT_FEATURE_FLAGS[cap_key]

    if flag_cfg is None:
        return base_status

    stage = str(flag_cfg.get("status") or "").strip().lower()
    if stage in ("pilot", "pilot-gated"):
        return "pilot-gated"
    if is_strict_feature_enabled(cap_key, default=False) and stage == "ga":
        return "active"
    return "beta"


def get_agents_catalog() -> list[dict[str, str]]:
    """Return the 25-agent public catalog with live feature-flag & pilot-gate statuses."""
    resolved: list[dict[str, str]] = []
    for entry in _BASE_AGENTS:
        cap_key = _AGENT_TO_CAPABILITY_KEY.get(entry["id"])
        item = dict(entry)
        item["status"] = _resolve_agent_catalog_status(entry.get("status", "active"), cap_key)
        resolved.append(item)
    return resolved


AGENTS: list[dict[str, str]] = get_agents_catalog()

# Single source of truth for the agent count — derived from the list above so
# adding/removing an agent entry automatically updates /health, /api/v1/info,
# and the homepage stat card. Never hardcode this value.
AGENT_COUNT: int = len(AGENTS)

# ---------------------------------------------------------------------------
# Pydantic request models (lightweight — no heavy deps)
# ---------------------------------------------------------------------------


class SharedStudyRequest(BaseModel):
    """Lightweight study request used by both HF Space and main API."""

    model_config = ConfigDict(extra="ignore")

    study_type: str
    system: dict[str, Any] = {}
    options: dict[str, Any] = {}
    parameters: dict[str, Any] = {}
    project_id: Optional[str] = None
    use_etap: bool = False
    # 2026-12-24 (benchmark remediation P4): first-class dry-run flag — validates
    # preconditions WITHOUT invoking any engineering solver.
    dry_run: bool = False


class SharedETAPExpertChatRequest(BaseModel):
    """Request body for ETAP Expert chat."""

    model_config = ConfigDict(populate_by_name=True)

    question: str = Field(alias="message", min_length=1, description="The question to ask")
    context: dict[str, Any] = {}


class SharedETAPGUIChatRequest(BaseModel):
    """Request body for ETAP GUI Agent chat."""

    model_config = ConfigDict(populate_by_name=True)

    question: str = Field(alias="message", min_length=1, description="The question to ask")
    context: dict[str, Any] = {}


class SharedContextRetrieveRequest(BaseModel):
    """Request body for AI Context Engine retrieve endpoint."""

    query: str
    # F-183f969ba2: explicit bounds mirroring FabricQueryRequest.limit —
    # unbounded top_k/max_tokens let one request exhaust retrieval + compression.
    top_k: int = Field(5, ge=1, le=50, description="Maximum number of chunks to retrieve")
    max_tokens: int = Field(2000, ge=1, le=20000, description="Token budget for compression")


class SharedImpactAnalysisRequest(BaseModel):
    """Request body for AI Context Engine impact endpoint."""

    model_config = ConfigDict(populate_by_name=True)

    component: str = Field(alias="component_id", description="Component name or ID to analyze")
    max_depth: int = 2


# ---------------------------------------------------------------------------
# Paths that should skip authentication
# ---------------------------------------------------------------------------

_DOCS_AND_METRICS_PATHS: frozenset[str] = frozenset(
    {
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/v1/docs",
        "/api/v1/redoc",
        "/api/v1/openapi.json",
        "/metrics",
        "/prometheus",
        "/prometheus/metrics",
    }
)

_CORE_PUBLIC_PATHS: frozenset[str] = frozenset(
    {
        "/",
        "/version",
        "/healthz",
        "/readyz",
        "/health",
        "/ready",
        "/api/health",
        "/api/v1/csrf/token",
        # Auth endpoints must be public — they ARE the authentication.
        # If these required an API key, no user could ever register or log in.
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/token",
        "/api/v1/auth/refresh",
        "/api/v1/auth/me",  # JWT-protected (not API-key-protected)
        # Public catalog endpoints — read-only static agent metadata
        "/api/v1/agents",
    }
)

_AUTH_FLOW_PUBLIC_PATHS: frozenset[str] = frozenset(
    {
        "/api/v1/auth/forgot-password",
        "/api/v1/auth/reset-password",
        "/api/v1/auth/email-otp/send",
        "/api/v1/auth/email-otp/verify",
        "/api/v1/auth/email-otp/invalidate",
        "/api/v1/auth/magic-link/request",
        "/api/v1/auth/magic-link/verify",
        "/api/v1/auth/magic-link/invalidate",
        "/api/v1/auth/logout",
        "/api/v1/email/webhooks/resend",
        "/api/v1/webhooks/resend",
    }
)


def get_public_paths() -> frozenset[str]:
    from api.environment import is_strict_production_environment

    if is_strict_production_environment():
        return _CORE_PUBLIC_PATHS
    return _CORE_PUBLIC_PATHS | _DOCS_AND_METRICS_PATHS


PUBLIC_PATHS: frozenset[str] = get_public_paths()


def get_auth_public_paths() -> frozenset[str]:
    """Return all public paths including password recovery and OTP flows.

    These paths bypass API-key verification in middleware and dependencies
    so that anonymous users can perform self-service recovery, while still
    remaining subject to rate limiting.
    """
    return get_public_paths() | _AUTH_FLOW_PUBLIC_PATHS


AUTH_PUBLIC_PATHS: frozenset[str] = get_auth_public_paths()

# ---------------------------------------------------------------------------
# API Key validation
# ---------------------------------------------------------------------------


# ── P1-I (launch remediation): shared service key tenant binding ────────────
# The single shared ENGINEERING_SERVICE_API_KEY previously granted FULL API
# access with NO tenant identity (verified defect). Binding model:
# * STRICT (default): the deployment MUST set SERVICE_KEY_TENANT_ID alongside
#   the shared key — every service-key call resolves to that tenant.
#   A shared key without its binding is a misconfiguration → fail-closed 503.
# * LEGACY_SHARED_KEY_MODE=true: pre-remediation behavior (hash-derived
#   service tenant), kept for backward compatibility with a loud startup log.
_SERVICE_KEY_TENANT_BINDING: dict[str, str] = {}


def register_service_key_tenant(api_key: str, tenant_id: str) -> None:
    """Bind the shared service key (by hash) to its configured tenant (P1-I)."""
    import hashlib as _hashlib

    if api_key and tenant_id:
        key_hash = _hashlib.sha256(str(api_key).encode("utf-8")).hexdigest()[:12]
        _SERVICE_KEY_TENANT_BINDING[key_hash] = tenant_id.strip()


def _enforce_service_key_tenant_binding() -> None:
    """Enforce the P1-I binding policy after a successful shared-key match.

    Raises HTTPException(503) in STRICT mode (default) when the deployment
    has not bound the shared key to a tenant. LEGACY mode logs loudly and
    returns (hash-derived tenant continues to apply downstream).
    """
    _legacy = os.environ.get("LEGACY_SHARED_KEY_MODE", "false").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if _legacy:
        logger.warning(
            "LEGACY_SHARED_KEY_MODE is ON: the shared API key runs WITHOUT tenant "
            "binding (pre-remediation behavior). Set SERVICE_KEY_TENANT_ID and "
            "disable this mode before production launch (P1-I)."
        )
        return
    bound_tenant = os.environ.get("SERVICE_KEY_TENANT_ID", "").strip()
    if not bound_tenant:
        raise HTTPException(
            status_code=503,
            detail=(
                "Shared service key is not tenant-bound: set SERVICE_KEY_TENANT_ID "
                "alongside the API key (launch remediation P1-I), or explicitly opt "
                "into LEGACY_SHARED_KEY_MODE=true after reviewing the audit."
            ),
        )
    expected_key = os.environ.get("ENGINEERING_SERVICE_API_KEY", "") or os.environ.get("HF_API_KEY", "")
    register_service_key_tenant(expected_key, bound_tenant)


def verify_api_key(
    request: Request,
    *,
    env_var: str = "HF_API_KEY",
    skip_paths: frozenset[str] | None = None,
) -> None:
    """Validate API key when configured.

    Parameters
    ----------
    request : Request
        The incoming FastAPI request.
    env_var : str
        Environment variable name that holds the expected API key.
        Defaults to ``"HF_API_KEY"`` for HF Space compatibility.
    skip_paths : frozenset[str] | None
        Paths that should bypass auth. Defaults to :data:`AUTH_PUBLIC_PATHS`.

    Raises
    ------
    HTTPException
        401 if the key is configured but missing / incorrect.
        503 if the shared key passes but its tenant binding is unconfigured
        (STRICT mode, launch remediation P1-I).
    """
    expected_key = os.environ.get(env_var, "")
    _skip = skip_paths if skip_paths is not None else get_auth_public_paths()
    req_path = request.url.path.rstrip("/") or "/"
    is_catalog_read = request.method == "GET" and (
        req_path == "/api/v1/agents"
        or (req_path.startswith("/api/v1/agents/") and req_path.count("/") == 4)
    )
    if not expected_key:
        # Fail CLOSED by default: an unconfigured key must NOT grant open access to
        # engineering endpoints outside local development. Public/health paths stay exempt.
        _env = os.environ.get("ENVIRONMENT", os.environ.get("ENV", "production")).lower()
        if (
            _env not in ("development", "dev", "local")
            and request.url.path not in _skip
            and req_path not in _skip
            and not is_catalog_read
        ):
            raise HTTPException(status_code=401, detail="API key not configured")
        return  # No key configured → open access ONLY in explicit dev/local
    if request.url.path in _skip or req_path in _skip or is_catalog_read:
        return

    # ─── JWT bypass ───────────────────────────────────────────────────────
    # If the request carries a VALID JWT Bearer token, skip the API key
    # check. The frontend (React UI) authenticates users via JWT issued
    # by /api/v1/auth/login — those users should NOT also be required to
    # send an X-API-Key header. Without this bypass, every authenticated
    # UI request to /agents, /reports, /projects, /assets returns 401
    # because the middleware demands X-API-Key even though a valid JWT
    # is present.
    #
    # AUTH CONSOLIDATION 2026-07-26: Added type check (reject refresh tokens)
    # and noted that blacklist check is done by downstream Depends() in route
    # handlers. This middleware is a first-pass gate; the authoritative check
    # happens in ``api.dependencies.get_current_user`` / ``get_api_key``.
    # Note: blacklist check cannot be done here because ``verify_api_key`` is
    # sync and ``_is_token_blacklisted`` is async. The downstream dependency
    # handles the blacklist check for JWT-authenticated requests.
    auth_header = request.headers.get("authorization") or ""
    bearer_exc: Optional[HTTPException] = None
    if auth_header.lower().startswith("bearer "):
        # Validate the JWT here to prevent bypass with any "bearer " string.
        try:
            from api.dependencies import _validate_jwt_access_token_sync

            token = auth_header[7:].strip()  # Remove "Bearer " prefix
            _validate_jwt_access_token_sync(token, require_sub=False)
            return
        except HTTPException as exc:
            bearer_exc = exc
        except Exception:
            pass  # SECURITY: Intentional — JWT optional, API key is the fallback

    provided = request.headers.get("x-api-key") or ""
    if not hmac.compare_digest(provided, expected_key):
        # If the caller presented a Bearer token that was specifically rejected (e.g. revoked),
        # surface the Bearer token failure rather than masking it behind a missing API key error.
        if bearer_exc is not None:
            raise bearer_exc
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    # P1-I: the shared key matched — enforce its tenant binding policy.
    _enforce_service_key_tenant_binding()


async def verify_api_key_async(
    request: Request,
    *,
    env_var: str = "HF_API_KEY",
    skip_paths: frozenset[str] | None = None,
) -> None:
    """Async variant of verify_api_key for ASGI middleware that checks async revocation."""
    expected_key = os.environ.get(env_var, "")
    _skip = skip_paths if skip_paths is not None else get_auth_public_paths()
    if not expected_key:
        _env = os.environ.get("ENVIRONMENT", os.environ.get("ENV", "production")).lower()
        if _env not in ("development", "dev", "local") and request.url.path not in _skip:
            raise HTTPException(status_code=401, detail="API key not configured")
        return
    if request.url.path in _skip:
        return

    auth_header = request.headers.get("authorization") or ""
    bearer_exc: Optional[HTTPException] = None
    if auth_header.lower().startswith("bearer "):
        try:
            from api.dependencies import _validate_jwt_access_token

            token = auth_header[7:].strip()
            await _validate_jwt_access_token(token, require_sub=False)
            return
        except HTTPException as exc:
            bearer_exc = exc
        except Exception:
            pass

    provided = request.headers.get("x-api-key") or ""
    if not hmac.compare_digest(provided, expected_key):
        if bearer_exc is not None:
            raise bearer_exc
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    # P1-I: the shared key matched — enforce its tenant binding policy.
    _enforce_service_key_tenant_binding()


# ---------------------------------------------------------------------------
# In-memory rate limiter (canonical api._rate_limit.RateLimiter)
# ---------------------------------------------------------------------------

from api._rate_limit import RateLimiter

_RATE_LIMIT_WINDOW = int(os.environ.get("RATE_LIMIT_WINDOW", "60"))
_RATE_LIMIT_MAX = int(os.environ.get("RATE_LIMIT_MAX", "120"))

# Module-level canonical instance
rate_limiter = RateLimiter(max_requests=_RATE_LIMIT_MAX, window_seconds=_RATE_LIMIT_WINDOW)

# ---------------------------------------------------------------------------
# Health / readiness / metrics response builders
# ---------------------------------------------------------------------------


def build_health_response(platform: str = "huggingface-spaces") -> dict[str, Any]:
    """Return a health-status dictionary."""
    uptime = round(time.time() - START_TIME, 2)
    return {
        "success": True,
        "status": "healthy",
        "uptime_seconds": uptime,
        "build_time": BUILD_TIME,
        "version": VERSION,
        "platform": platform,
        "agents": AGENT_COUNT,
        "etap_manuals": ETAP_MANUAL_COUNT,
        "etap_guide_chunks_loaded": ETAP_GUIDE_CHUNKS_LOADED,
        "zenon_guides": ZENON_GUIDE_COUNT,
    }


def build_ready_response() -> dict[str, Any]:
    """Return a readiness-status dictionary."""
    return {"status": "ready", "uptime": round(time.time() - START_TIME, 2)}


def build_metrics_response(platform: str = "huggingface-spaces") -> dict[str, Any]:
    """Return a metrics dictionary."""
    return {
        "uptime_seconds": round(time.time() - START_TIME, 2),
        "platform": platform,
        "version": VERSION,
    }


# ---------------------------------------------------------------------------
# Platform info & knowledge-base info builders
# ---------------------------------------------------------------------------


def build_platform_info() -> dict[str, Any]:
    """Return platform metadata."""
    from api.environment import is_strict_production_environment

    endpoints: dict[str, str] = {
        "health": "/healthz",
        "studies": "/api/v1/studies/run",
        "agents": "/api/v1/agents",
    }
    if not is_strict_production_environment():
        endpoints["docs"] = "/docs"

    return {
        "name": "AhmedETAP",
        "version": VERSION,
        "description": "Enterprise Engineering Intelligence Platform",
        "author": "Eng. Ahmed Elbaz",
        "standards": SUPPORTED_STANDARDS,
        "agents": AGENT_COUNT,
        "knowledge_base": {
            "etap_manuals": ETAP_MANUAL_COUNT,
            "zenon_guides": ZENON_GUIDE_COUNT,
            "total_chunks": "5000+",
        },
        "endpoints": endpoints,
        "concurrency_limits": {
            "max_concurrent_studies": int(os.environ.get("MAX_CONCURRENT_STUDIES", "8")),
            "topology": "single_replica_bounded",
            "capacity_description": "Single-replica container bounded to configured concurrent engineering worker slots (default 8); no unverified distributed capacity claims.",
        },
    }


def build_study_types_catalog() -> dict[str, Any]:
    """Construct authoritative study-types catalog reflecting effective feature flags and policy gates.

    Invariants (P0-B):
    - A disabled study must never be represented as currently available in study_types.
    - Each disabled study includes explicit availability/blocked status and description.
    - Permanent policy-gated capabilities are strictly classified as blocked/policy_denied.
    - Matches effective state evaluated by ExecutionOrchestrator and AgentEngineeringExecutor.
    """
    from api.feature_flags import (
        GATED_CAPABILITY_KEYS,
        get_flag_metadata,
        is_strict_feature_enabled,
    )
    from engine.capability_registry import get_capability_registry

    cap_reg = get_capability_registry()
    available_studies: list[str] = []
    disabled_studies: list[dict[str, Any]] = []

    for study in STUDY_TYPES:
        study_lower = study.lower()
        cap = cap_reg.get(study) or cap_reg.get(study_lower)

        # 1. Policy Gate (Permanent Deny)
        if study_lower in GATED_CAPABILITY_KEYS or (
            cap and (cap.agent_key or "").lower() in GATED_CAPABILITY_KEYS
        ):
            disabled_studies.append(
                {
                    "study_type": study,
                    "status": "policy_gated",
                    "reason": "POLICY_DENIED",
                    "description": f"Capability '{study}' is permanently restricted by policy and cannot be executed.",
                }
            )
            continue

        # 2. Capability registered in canonical registry
        if cap is None:
            disabled_studies.append(
                {
                    "study_type": study,
                    "status": "unavailable",
                    "reason": "CAPABILITY_NOT_FOUND",
                    "description": f"Capability '{study}' is not registered in canonical capability registry.",
                }
            )
            continue

        cap_status = (
            cap.lifecycle_status.value
            if hasattr(cap.lifecycle_status, "value")
            else str(cap.lifecycle_status).lower()
        )
        from engine.arc_flash_policy import arc_flash_lifecycle_status

        cap_status = arc_flash_lifecycle_status(cap.capability_id, cap_status)
        if cap_status in ("disabled", "unavailable"):
            blocked_reason = str(getattr(cap, "blocked_reason", "") or "").strip()
            disabled_studies.append(
                {
                    "study_type": study,
                    "status": "disabled",
                    "reason": "CAPABILITY_DISABLED",
                    "description": f"Capability '{study}' is marked as {cap_status.upper()}."
                    + (f" {blocked_reason}" if blocked_reason else ""),
                }
            )
            continue

        # 3. Feature Flag Gate: check if flag exists and is enabled
        flag_key = cap.feature_flag or study_lower
        if cap.feature_flag or flag_key in GATED_CAPABILITY_KEYS:
            effective_enabled = is_strict_feature_enabled(flag_key)
            if not effective_enabled:
                flag_meta = get_flag_metadata(flag_key) or {}
                desc = flag_meta.get("description") or f"Feature flag '{flag_key}' is disabled."
                reason = (
                    "PILOT_FEATURE_FLAG_DISABLED"
                    if cap_status == "pilot"
                    else "FEATURE_FLAG_DISABLED"
                )
                disabled_studies.append(
                    {
                        "study_type": study,
                        "status": cap_status if cap_status != "production" else "disabled",
                        "reason": reason,
                        "description": desc,
                    }
                )
                continue

        # Passes all gates -> Available
        available_studies.append(study)

    return {
        "success": True,
        "study_types": available_studies,
        "disabled_studies": disabled_studies,
        "total_available": len(available_studies),
        "total_disabled": len(disabled_studies),
    }


def build_knowledge_info() -> dict[str, Any]:
    """Return knowledge-base metadata."""
    return {
        "etap": {
            "manuals": ETAP_MANUAL_COUNT,
            "topics": [
                "AC Networks",
                "Load Flow & Panel",
                "Transformer Sizing",
                "Unbalanced Load Flow",
                "Short Circuit ANSI",
                "Short Circuit IEC",
                "Arc Flash",
                "Motor Acceleration",
                "Parameter Estimation",
                "Transient Stability",
                "Parameter Tuning",
                "UDM",
                "Harmonics",
                "UGS",
                "Cable Pulling",
                "Optimal Power Flow",
                "OCP",
                "Ground Grid",
                "PDE/GIS",
                "DC Load Flow & Short Circuit",
                "BSD",
                "CSD",
                "Reliability Assessment",
                "WTG",
                "Arc Flash Advanced Topics",
                "ETAP ARTTS",
                "Controls",
                "Short Circuit Study",
                "Training (1164 slides)",
                "Renewable Energy",
                "ETAP Solutions Overview",
                "eTrax Rail",
            ],
            "standards": [
                STD_IEEE_3002_2,
                STD_IEC_60909,
                STD_IEEE_1584,
                STD_IEC_60255,
                STD_IEEE_519,
            ],
        },
        "zenon": {
            "guides": ZENON_GUIDE_COUNT,
            "topics": [
                "Zenon SCADA Fundamentals",
                "Zenon Energy Management",
                "Zenon IEC 61850 Module 1",
                "Zenon IEC 61850 Module 2",
            ],
            "standards": [STD_IEC_61850, "IEC 61968", "IEC 61970"],
        },
    }


# ---------------------------------------------------------------------------
# Numpy / engine-result sanitisation
# ---------------------------------------------------------------------------


def sanitize_result(obj: Any) -> Any:
    """Recursively convert numpy types to native Python for JSON serialisation.

    Falls back gracefully if numpy is not installed.
    """
    try:
        import numpy as np  # type: ignore

        if isinstance(obj, dict):
            return {str(k): sanitize_result(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [sanitize_result(x) for x in obj]
        if isinstance(obj, np.ndarray):
            # CRITICAL: .tolist() converts numpy scalars to Python scalars
            # (e.g. numpy.complex128 → complex), but does NOT recurse into
            # dicts-of-complex. We must call sanitize_result on each element
            # to convert complex → {real, imag} for JSON serialisation.
            # Bug #21 root cause: previously returned obj.tolist() directly,
            # leaving complex numbers un-serialised → HTTP 500 from FastAPI
            # jsonable_encoder when returning load_flow results.
            return [sanitize_result(x) for x in obj.tolist()]
        if isinstance(obj, (np.integer,)):
            return int(obj)
        if isinstance(obj, (np.floating,)):
            return float(obj)
        if isinstance(obj, (np.bool_,)):
            return bool(obj)
        if isinstance(obj, np.complexfloating):
            return {"real": float(obj.real), "imag": float(obj.imag)}
        if isinstance(obj, complex):
            return {"real": obj.real, "imag": obj.imag}
    except ImportError:
        pass  # NOSONAR cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)

    if isinstance(obj, dict):
        return {str(k): sanitize_result(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_result(x) for x in obj]
    if isinstance(obj, complex):
        return {"real": obj.real, "imag": obj.imag}
    return obj


# ---------------------------------------------------------------------------
# Study execution (lightweight — no Redis / Celery / cache)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Study execution (lightweight — bounded concurrency & safe timeout lifecycle)
# ---------------------------------------------------------------------------

MAX_CONCURRENT_STUDIES = int(os.environ.get("MAX_CONCURRENT_STUDIES", "8"))
STUDY_QUEUE_TIMEOUT = float(os.environ.get("STUDY_QUEUE_TIMEOUT", "10.0"))
DEFAULT_STUDY_TIMEOUT = float(os.environ.get("STUDY_EXECUTION_TIMEOUT", "60.0"))

CAPABILITY_TIMEOUTS: dict[str, float] = {
    "load_flow": 45.0,
    "short_circuit": 45.0,
    "arc_flash": 30.0,
    "protection_coordination": 60.0,
    "motor_starting": 60.0,
    "cable_sizing": 30.0,
    "earth_grid": 45.0,
    "renewable_integration": 60.0,
    "battery_storage": 60.0,
    "transient_stability": 120.0,
    "optimal_power_flow": 120.0,
    "harmonic_analysis": 90.0,
    "etap_expert": 30.0,
}

_STUDY_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_STUDIES)
MAX_CONCURRENT_PER_TENANT = int(os.environ.get("MAX_CONCURRENT_PER_TENANT", "4"))
_TENANT_STUDY_LOCK = asyncio.Lock()
_TENANT_ACTIVE_STUDIES: dict[str, int] = defaultdict(int)

_SENSITIVE_PATTERNS = re.compile(
    r"(/[^ \n\r\t\"':]+\.py(?![A-Za-z0-9_])|/[^ \n\r\t\"':]+\.txt(?![A-Za-z0-9_])|[A-Za-z]:\\[^ \n\r\t\"':]+|"
    r"SELECT\s+.*?\s+FROM|INSERT\s+INTO|UPDATE\s+.*?SET|"
    r"password|secret|token|credential|socket|connection lost|psycopg|asyncpg|sqlalchemy|traceback|postgresql://[^\s]+)",
    re.IGNORECASE,
)


def _sanitize_error_message(msg: str) -> str:
    """Sanitize raw error message by masking internal filesystem paths, SQL statements, database URLs, and secrets."""
    if not msg:
        return ""
    # Redact DB URLs
    msg = re.sub(
        r"(?:postgresql|postgres|mysql|sqlite)://[^\s\"']+",
        "[REDACTED_DATABASE_URL]",
        msg,
        flags=re.IGNORECASE,
    )
    # Redact Bearer tokens & JWTs
    msg = re.sub(r"Bearer\s+[A-Za-z0-9_\-\.]+", "Bearer [REDACTED_TOKEN]", msg, flags=re.IGNORECASE)
    msg = re.sub(
        r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}", "[REDACTED_JWT]", msg
    )
    # Redact Windows file paths
    msg = re.sub(r"[A-Za-z]:\\[^ \n\r\t\"']+", "[REDACTED_FILEPATH]", msg)
    # Redact Unix file paths
    msg = re.sub(
        r"/(?:var|tmp|app|etc|home|root|secrets|usr|opt|proc|sys)/[^ \n\r\t\"']+",
        "[REDACTED_FILEPATH]",
        msg,
    )
    msg = re.sub(r"[^\s\"']+\.py(?::\d+)?", "[REDACTED_FILEPATH]", msg)
    # Redact SQL
    msg = re.sub(
        r"(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|DROP\s+TABLE|ALTER\s+TABLE|CREATE\s+TABLE)\s+.*",
        "[REDACTED_QUERY]",
        msg,
        flags=re.IGNORECASE,
    )
    # Redact passwords/tokens/keys
    msg = re.sub(
        r"(password|secret|token|api_key|credential|private_key)\s*[:=]\s*[^\s,;]+",
        r"\1=[REDACTED]",
        msg,
        flags=re.IGNORECASE,
    )
    # Redact internal Python traceback indicators
    msg = re.sub(
        r"Traceback\s+\(most\s+recent\s+call\s+last\):.*",
        "[REDACTED_TRACEBACK]",
        msg,
        flags=re.DOTALL,
    )
    return msg


def _format_canonical_study_response(study_type: str, canonical_res: Any) -> dict[str, Any]:
    """Format canonical ExecutionResult into the standardized public API response dictionary with strict error sanitization."""
    ref_prefix = (
        "ETAP-EXPERT"
        if study_type == "etap_expert"
        else ("ETAP-GUI" if study_type == "etap_gui" else "STUDY")
    )
    response: dict[str, Any] = {
        "study_type": study_type,
        "reference": f"{ref_prefix}-{int(time.time())}",
    }

    warnings_list = [_sanitize_error_message(str(w)) for w in (canonical_res.warnings or [])]
    response["warnings"] = warnings_list

    if canonical_res.success:
        response["status"] = "completed"
        response["success"] = True
        response["data"] = sanitize_result(canonical_res.data)
        response["result"] = response["data"]
        if isinstance(response["data"], dict):
            response["data"]["warnings"] = warnings_list
        if isinstance(response["result"], dict):
            response["result"]["warnings"] = warnings_list
        return response

    # Handle simulation completed with non-convergence (data produced, not a crash)
    if (
        canonical_res.data
        and isinstance(canonical_res.data, dict)
        and canonical_res.data.get("converged") is False
        and canonical_res.status not in ("rejected", "unauthorized", "unsupported")
    ):
        response["status"] = "completed"
        response["success"] = False
        response["converged"] = False
        response["data"] = sanitize_result(canonical_res.data)
        response["result"] = response["data"]
        if isinstance(response["data"], dict):
            response["data"]["warnings"] = warnings_list
        if isinstance(response["result"], dict):
            response["result"]["warnings"] = warnings_list
        response["errors"] = [
            f"Calculation completed: solver did not converge within configured tolerance/iterations for study '{study_type}'."
        ]
        return response

    err_msg = canonical_res.errors[0] if canonical_res.errors else "Study execution failed"
    err_lower = err_msg.lower()
    rejection_reason = (
        getattr(canonical_res, "provenance", {}).get("rejection_reason", "")
        if isinstance(getattr(canonical_res, "provenance", None), dict)
        else ""
    )
    rej_lower = rejection_reason.lower()

    # Classification at API boundary with strict error sanitization:
    is_client_validation_error = (
        rejection_reason
        in (
            "MISSING_REQUIRED_SYSTEM_DATA",
            "SYSTEM_MODEL_REQUIRED",
            "VALIDATION_FAILED",
            # 2026-12-24 (benchmark remediation P1/P3): topology/schema
            # rejections are client-caused request problems — honest 422,
            # never a 500 that reads like a platform defect.
            "TOPOLOGY_VALIDATION_FAILED",
            "SCHEMA_VALIDATION_FAILED",
        )
        or "validation error" in err_lower
        or "value error" in err_lower
        or "duplicate load" in err_lower
        or "missing_required_system_data" in err_lower
        or "system_model_required" in err_lower
        or "not found in system buses" in err_lower
        or ("bus_id" in err_lower and "not found" in err_lower)
        or "requires system components" in err_lower
        or "unit normalization failed" in err_lower
        or "invalid study request" in err_lower
        # 2026-12-27 (launch audit R15): agent/native INSUFFICIENT_ENGINEERING_INPUT
        # and "Missing required ..." input errors are client-caused request
        # problems (missing mandatory engineering parameters). They must be an
        # honest 422 with the actionable message — never a 500 that reads like
        # a platform defect. Fail-closed life-safety guards raise these by design.
        or "insufficient_engineering_input" in err_lower
        or "missing required" in err_lower
        or "missing mandatory" in err_lower
        or "must be provided" in err_lower
        or "requires explicit engineering parameters" in err_lower
        # Cable sizing: the catalog scan completed but no candidate satisfies
        # the requested fault duty / ampacity — an actionable client-side
        # engineering constraint (adjust cross-section, clearing time, or
        # load), never a platform defect.
        or "short-circuit rating inadequate" in err_lower
        or "no suitable cable found" in err_lower
    ) and not _SENSITIVE_PATTERNS.search(err_msg)

    if is_client_validation_error:
        response["status"] = "failed"
        response["success"] = False
        response["error"] = _sanitize_error_message(err_msg)
        response["_status"] = 422
        return response

    if "authentication" in rej_lower or "authentication_required" in err_lower:
        response["status"] = "failed"
        response["success"] = False
        response["error"] = (
            "Authentication required: valid JWT user session or trusted API-key service identity mandatory"
        )
        response["_status"] = 401
    elif any(
        k in rej_lower
        for k in (
            "authorization",
            "approval",
            "maker_checker",
            "pilot",
            "disabled",
            "feature_flag",
            "policy",
        )
    ) or any(
        k in err_lower
        for k in (
            "authorization_denied",
            "approval_required",
            "maker_checker_violation",
            "pilot_feature_flag_disabled",
            "capability_disabled",
            "feature_flag_disabled",
            "policy_denied",
        )
    ):
        response["status"] = "failed"
        response["success"] = False
        if "maker_checker" in rej_lower or "maker_checker" in err_lower:
            response["error"] = (
                "MAKER_CHECKER_VIOLATION: Dual-control server-side approval mandatory."
            )
        elif "pilot" in rej_lower or "pilot" in err_lower:
            response["error"] = (
                f"PILOT_FEATURE_FLAG_DISABLED: Capability '{study_type}' is in pilot status and currently disabled."
            )
        else:
            response["error"] = (
                f"POLICY_DENIED: Execution of capability '{study_type}' is prohibited by security policy."
            )
        response["_status"] = 403
    elif canonical_res.status == "unavailable" or "specialized_execution_unavailable" in rej_lower:
        response["status"] = "unavailable"
        response["error"] = (
            f"Capability '{study_type}' is temporarily unavailable. Please retry shortly."
        )
        response["_status"] = 503
    elif canonical_res.status == "rejected":
        # 2026-12-24 (benchmark remediation): a REJECTED execution is caused by
        # the request (schema, topology, parameters) — it is a client error, not
        # an internal platform failure. Honest 422 with the sanitized reason.
        response["status"] = "failed"
        response["success"] = False
        response["error"] = _sanitize_error_message(err_msg)
        response["_status"] = 422
    else:
        error_id = f"err_{uuid.uuid4().hex[:12]}"
        logger.error(
            "Canonical study execution internal failure for %s [error_id=%s]: %s",
            study_type,
            error_id,
            err_msg,
        )
        response["status"] = "failed"
        response["success"] = False
        response["error"] = (
            f"Calculation failed during '{study_type}' execution. Reference error ID: {error_id}"
        )
        response["error_id"] = error_id
        response["_status"] = 500

    return response


def resolve_trusted_identity(
    user: Optional[CurrentUser] = None,
    api_key: Optional[str] = None,
) -> tuple[str, str, str]:
    """Derive effective user, tenant, and role identity from verified server-side authentication context.

    Never trusts client-supplied tenant headers or payloads.
    Never assigns API-key callers to a shared default tenant.
    Returns: (eff_user, eff_tenant, eff_role)
    """
    if user and getattr(user, "user_id", None):
        eff_user = str(user.user_id).strip()
        eff_tenant = str(getattr(user, "tenant_id", "") or "").strip()
        if not eff_tenant:
            # Deterministic per-user fallback — STABLE across calls (a fresh
            # uuid here would orphan the user's data between requests) — in
            # the compact format that fits tenant_id varchar(36) (CI-verified
            # overflow with the previous tenant_<user_id> form).
            import uuid as _uuid

            eff_tenant = f"t_{_uuid.uuid5(_uuid.NAMESPACE_URL, eff_user).hex}"
        eff_role = str(getattr(user, "role", "engineer"))
        return eff_user, eff_tenant, eff_role

    if api_key:
        import hashlib

        key_hash = hashlib.sha256(str(api_key).encode("utf-8")).hexdigest()[:12]
        eff_user = f"service_principal:{key_hash}"
        # P1-I: a tenant-bound shared key resolves to its CONFIGURED tenant
        # (binding registered at verify time); legacy/unbound keys keep the
        # hash-derived service tenant (LEGACY_SHARED_KEY_MODE behavior).
        bound_tenant = _SERVICE_KEY_TENANT_BINDING.get(key_hash)
        eff_tenant = (
            bound_tenant if bound_tenant else f"service_tenant_{key_hash[:8]}"
        )
        eff_role = "service_principal"
        return eff_user, eff_tenant, eff_role

    from api.environment import auth_disabled_allowed

    if auth_disabled_allowed():
        return "service_principal:dev_test", "service_tenant_dev", "engineer"

    return "", "", ""


async def run_study_lightweight_async(
    study_type: str,
    system: dict[str, Any],
    parameters: dict[str, Any],
    user: Optional[CurrentUser] = None,
    api_key: Optional[str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute an engineering study asynchronously with non-blocking event-loop dispatch and bounded worker slots."""
    if study_type == "ahmed_etap":
        study_type = "ahmed_etap_orchestration"

    # -- Validate study type ------------------------------------------------
    if study_type not in STUDY_TYPES:
        return {
            "error": f"Unknown study_type '{study_type}'",
            "valid_types": STUDY_TYPES,
            "_status": 400,
        }

    # -- Validate mandatory question for interactive agents -----------------
    if study_type in ("etap_expert", "etap_gui"):
        question = str(parameters.get("question", "")).strip()
        if not question:
            return {
                "error": f"'question' field is required for study_type='{study_type}'",
                "_status": 400,
            }

    from api.environment import auth_disabled_allowed

    # Derive effective user and tenant identity from verified server-side authentication context
    eff_user, eff_tenant, eff_role = resolve_trusted_identity(user=user, api_key=api_key)
    if not eff_user or not eff_tenant:
        return {
            "error": "Authentication required: valid JWT user session or trusted API-key service identity mandatory",
            "status": "failed",
            "_status": 401,
        }

    if api_key and not (user and getattr(user, "user_id", None)):
        expected_key = os.environ.get("ENGINEERING_SERVICE_API_KEY") or os.environ.get(
            "HF_API_KEY", ""
        )
        if not expected_key or not hmac.compare_digest(str(api_key), expected_key):
            if not auth_disabled_allowed():
                return {
                    "error": "Invalid API key provided for study execution",
                    "status": "failed",
                    "_status": 401,
                }

    from services.execution_orchestrator import get_execution_orchestrator
    from services.execution_request import ExecutionRequest

    req = ExecutionRequest(
        capability_id=study_type,
        tenant_id=eff_tenant,
        user_id=eff_user,
        user_role=eff_role,
        input={
            "system": system,
            "parameters": parameters,
            # 2026-12-24 (benchmark remediation P4): plumb the request-level
            # dry-run flag into the execution input so the orchestrator's
            # guaranteed zero-solver dry-run gate actually engages.
            "dry_run": bool(dry_run),
        },
        metadata={
            "deployment": "hf_space",
            "caller": "run_study_lightweight_async",
            "dry_run": bool(dry_run),
        },
    )
    orchestrator = get_execution_orchestrator()

    # 0. Per-tenant execution admission limit
    async with _TENANT_STUDY_LOCK:
        if _TENANT_ACTIVE_STUDIES[eff_tenant] >= MAX_CONCURRENT_PER_TENANT:
            logger.warning(
                "Tenant concurrency limit (%s) exceeded for tenant '%s' running '%s'",
                MAX_CONCURRENT_PER_TENANT,
                eff_tenant,
                study_type,
            )
            return {
                "error": f"Tenant concurrency limit exceeded (max {MAX_CONCURRENT_PER_TENANT} active calculations). Please retry shortly.",
                "status": "failed",
                "_status": 429,
                "_headers": {"Retry-After": "5"},
            }
        _TENANT_ACTIVE_STUDIES[eff_tenant] += 1

    # 1. Bounded queue wait: Acquire worker slot within queue timeout
    try:
        async with asyncio.timeout(STUDY_QUEUE_TIMEOUT):
            await _STUDY_SEMAPHORE.acquire()
    except TimeoutError:
        async with _TENANT_STUDY_LOCK:
            if eff_tenant in _TENANT_ACTIVE_STUDIES:
                _TENANT_ACTIVE_STUDIES[eff_tenant] = max(0, _TENANT_ACTIVE_STUDIES[eff_tenant] - 1)
                if _TENANT_ACTIVE_STUDIES[eff_tenant] == 0:
                    del _TENANT_ACTIVE_STUDIES[eff_tenant]
        logger.warning(
            "Capacity limit: study queue wait timed out (%ss) for '%s'",
            STUDY_QUEUE_TIMEOUT,
            study_type,
        )
        return {
            "error": "Server is under high calculation load; queue wait timed out. Please retry shortly",
            "status": "failed",
            "_status": 503,
            "_headers": {"Retry-After": "10"},
        }
    except asyncio.CancelledError:
        async with _TENANT_STUDY_LOCK:
            if eff_tenant in _TENANT_ACTIVE_STUDIES:
                _TENANT_ACTIVE_STUDIES[eff_tenant] = max(0, _TENANT_ACTIVE_STUDIES[eff_tenant] - 1)
                if _TENANT_ACTIVE_STUDIES[eff_tenant] == 0:
                    del _TENANT_ACTIVE_STUDIES[eff_tenant]
        logger.info(
            "Study request cancelled by client during queue acquisition for '%s'", study_type
        )
        raise

    # 2. Worker slot acquired: ensure slot is held until computation actually finishes
    exec_timeout = CAPABILITY_TIMEOUTS.get(study_type, DEFAULT_STUDY_TIMEOUT)
    exec_task = asyncio.create_task(orchestrator.execute(req))

    def _release_slot(_):
        try:
            _STUDY_SEMAPHORE.release()
        except Exception:
            pass
        try:
            if eff_tenant in _TENANT_ACTIVE_STUDIES:
                _TENANT_ACTIVE_STUDIES[eff_tenant] = max(0, _TENANT_ACTIVE_STUDIES[eff_tenant] - 1)
                if _TENANT_ACTIVE_STUDIES[eff_tenant] == 0:
                    del _TENANT_ACTIVE_STUDIES[eff_tenant]
        except Exception:
            pass

    exec_task.add_done_callback(_release_slot)

    # 3. Dedicated per-capability execution timeout
    try:
        async with asyncio.timeout(exec_timeout):
            canonical_res = await asyncio.shield(exec_task)
    except TimeoutError:
        # SECURITY (audit 2026-12 HIGH): asyncio.shield kept the timed-out
        # task running unbounded, pinning the tenant slot and global
        # semaphore. Cancel explicitly on 504 — the done callback releases.
        exec_task.cancel()
        logger.warning("Study execution timed out for '%s' after %ss", study_type, exec_timeout)
        return {
            "error": f"Calculation timed out during '{study_type}' execution (limit: {exec_timeout}s). Please retry shortly.",
            "status": "failed",
            "study_type": study_type,
            "_status": 504,
        }
    except Exception as exc:
        error_id = f"err_{uuid.uuid4().hex[:12]}"
        logger.exception(
            "HF Space canonical execution failed for %s [error_id=%s]: %s",
            study_type,
            error_id,
            exc,
        )
        return {
            "error": f"Internal execution failure during '{study_type}' calculation. Reference error ID: {error_id}",
            "error_id": error_id,
            "status": "failed",
            "study_type": study_type,
            "_status": 500,
        }

    return _format_canonical_study_response(study_type, canonical_res)


def run_study_lightweight(  # NOSONAR cognitive complexity; refactoring sprint
    study_type: str,
    system: dict[str, Any],
    parameters: dict[str, Any],
    user: Optional[CurrentUser] = None,
    api_key: Optional[str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute an engineering study with **no** external service dependencies (synchronous interface)."""
    coro = run_study_lightweight_async(
        study_type, system, parameters, user=user, api_key=api_key, dry_run=dry_run
    )
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(asyncio.run, coro)
            return future.result()
    else:
        return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Agent chat handlers
# ---------------------------------------------------------------------------


def handle_etap_expert_chat(question: str) -> dict[str, Any]:
    """Run the ETAP Expert agent and return a response dict.

    Returns a dict with ``success`` / ``data`` or ``error`` / ``_status``.
    """
    question = question.strip()
    if not question:
        return {"error": "'question' field is required and must be non-empty", "_status": 400}
    try:
        from agents.etap_expert_agent import ETAPExpertAgent  # type: ignore

        agent = ETAPExpertAgent()
        result = agent.answer(question)
        return {"success": True, "data": result}
    except Exception:
        logger.exception("etap_expert chat failed")
        return {"error": "ETAP Expert agent error", "_status": 500}


def handle_etap_gui_chat(question: str) -> dict[str, Any]:
    """Run the ETAP GUI agent and return a response dict.

    Returns a dict with ``success`` / ``data`` or ``error`` / ``_status``.
    """
    question = question.strip()
    if not question:
        return {"error": "'question' field is required and must be non-empty", "_status": 400}
    try:
        from agents.etap_gui_agent import ETAPGUIAgent  # type: ignore

        agent = ETAPGUIAgent()
        result = agent.answer(question)
        return {"success": True, "data": result}
    except Exception:
        logger.exception("etap_gui chat failed")
        return {"error": "ETAP GUI agent error", "_status": 500}


# ---------------------------------------------------------------------------
# ML / Predictive handlers (lazy-import numpy + ml.predictive)
# ---------------------------------------------------------------------------


def handle_ml_capabilities() -> dict[str, Any]:
    """Discover available ML/AI capabilities and their status."""
    try:
        from ml.predictive import get_ml_capabilities  # type: ignore

        caps = get_ml_capabilities()
        return {"success": True, "data": caps}
    except ImportError as e:
        # Distinguish "ml/ directory missing" from "numpy not installed"
        msg = str(e)
        if "No module named 'ml'" in msg:
            hint = (
                "The ml/ package is not present in this deployment. "
                "If you are on Hugging Face Spaces, this is a known issue — "
                "the Dockerfile must COPY ml/ into the container. "
                "On self-hosted deployments, ensure the ml/ directory is on PYTHONPATH."
            )
        else:
            hint = (
                "ml.predictive failed to import. Install ML dependencies: "
                "pip install numpy scipy pandas scikit-learn."
            )
        return {
            "success": False,
            "errors": [hint],
            "deployment_note": (
                "ML endpoints (load forecasting, anomaly detection) require "
                "numpy + scikit-learn. On HF Space cpu-basic hardware these are "
                "intentionally omitted to keep the image small. Run the "
                "self-hosted Docker Compose deployment for full ML support."
            ),
            "_status": 503,
        }
    except Exception:
        return {"success": False, "errors": [MSG_INTERNAL_ERROR], "_status": 500}


def handle_predict_load(body: dict[str, Any]) -> dict[str, Any]:
    """Predict future load using Prophet/LSTM/Linear LoadForecaster."""
    # CRITICAL #5 fix (AhmedETAP_Error_Report_AR.pdf):
    # ValueError / TypeError / KeyError are CLIENT errors (bad input) and MUST
    # return HTTP 400, not 500. Only genuine server-side surprises (ImportError,
    # AttributeError, RuntimeError from the ML backend) should be 500.
    try:
        import numpy as np  # type: ignore

        from ml.predictive import LoadForecaster  # type: ignore

        historical = body.get("historical_data") or body.get("data", [])
        # Accept both `horizon_hours` (canonical) and `horizon` (alias used
        # by the Newman/Postman smoke-test collection and several SDK clients).
        # If both are present, `horizon_hours` wins.
        horizon = body.get("horizon_hours")
        if horizon is None:
            horizon = body.get("horizon", 24)
        method = body.get("method", "auto")

        if not historical:
            return {"error": "historical_data (or data) is required", "_status": 400}

        # Validate types before passing to ML backend so we control the
        # status code (the ML backend raises ValueError on bad input, but
        # we want a clearer message + 400 here, not a 500).
        if not isinstance(historical, list) or not all(
            isinstance(x, (int, float)) for x in historical
        ):
            return {
                "error": "historical_data must be a list of numbers",
                "_status": 400,
            }
        if not isinstance(horizon, int) or horizon <= 0:
            return {
                "error": "horizon_hours must be a positive integer",
                "_status": 400,
            }
        if not isinstance(method, str) or method not in ("auto", "prophet", "lstm", "linear"):
            return {
                "error": "method must be one of: auto, prophet, lstm, linear",
                "_status": 400,
            }

        lf = LoadForecaster(method=method)
        data = np.array(historical, dtype=float)
        train_result = lf.train(data)
        predictions = lf.predict(horizon_hours=horizon)

        return {
            "success": True,
            "data": {
                "predictions": predictions.tolist()
                if hasattr(predictions, "tolist")
                else list(predictions),
                "horizon_hours": horizon,
                "method": train_result.get("method", method),
            },
        }
    except (ValueError, TypeError, KeyError):
        # Client-side input problem — return 400 Bad Request.
        return {"success": False, "errors": [MSG_INVALID_INPUT], "_status": 400}
    except Exception:
        # Genuine server-side failure (ImportError, ML backend crash, etc.).
        return {"success": False, "errors": [MSG_INTERNAL_ERROR], "_status": 500}


def handle_detect_anomalies(body: dict[str, Any]) -> dict[str, Any]:
    """Detect anomalies using Isolation Forest / PyOD."""
    try:
        import numpy as np  # type: ignore

        from ml.predictive import AnomalyDetector  # type: ignore

        data = body.get("data") or body.get("values") or body.get("historical_data", [])
        method = body.get("method", "iforest")
        contamination = body.get("contamination", 0.05)

        if not data:
            return {"error": "data (or values) is required", "_status": 400}

        ad = AnomalyDetector(contamination=contamination, method=method)
        X = np.array(data, dtype=float)
        if X.ndim == 1:
            X = X.reshape(-1, 1)
        ad.train(X)
        result = ad.detect(X)

        return {"success": True, "data": result}
    except Exception:
        return {"success": False, "errors": [MSG_INTERNAL_ERROR], "_status": 500}


def handle_context_retrieval(
    query: str,
    top_k: int = 5,
    max_tokens: int = 2000,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Retrieve and compress relevant code chunks based on semantic search.

    F-7ba87c329c (fail-closed tenant isolation): when no tenant scope is
    resolved, this handler MUST NOT proceed unfiltered. It returns an empty,
    explicitly-flagged result (deny-by-default) instead of querying the index
    without a tenant ``where`` filter; the HTTP layer additionally rejects
    unscoped requests in strict production (see api/context_engine.py).
    """
    try:
        from ai_context_engine.retriever import CHROMA_AVAILABLE, CodeRetriever

        # F-7ba87c329c: never issue an unfiltered (cross-tenant) query.
        effective_tenant = str(tenant_id or "").strip()
        if not effective_tenant:
            logger.warning(
                "Context retrieval denied: missing tenant scope (fail-closed, query not executed)"
            )
            return {
                "success": True,
                "query": query,
                "count": 0,
                "chunks": [],
                "note": (
                    "Tenant scope is required for context retrieval — the query was "
                    "not executed because unscoped (cross-tenant) retrieval is denied "
                    "fail-closed."
                ),
            }

        # Determine path to Chroma DB (default to ./index/)
        index_dir = os.environ.get("CODE_CONTEXT_INDEX_DIR", "./index")

        retriever = CodeRetriever(index_dir=index_dir)
        compressed = retriever.retrieve_and_compress(
            query, top_k=top_k, max_tokens=max_tokens, tenant_id=effective_tenant
        )

        response: dict[str, Any] = {
            "success": True,
            "query": query,
            "count": len(compressed),
            "chunks": compressed,
        }
        # When 0 chunks are returned, explain WHY so the caller can distinguish
        # "no results matched" from "RAG backend not configured".
        if len(compressed) == 0:
            if not CHROMA_AVAILABLE:
                response["note"] = (
                    "ChromaDB is not installed in this deployment — semantic "
                    "retrieval is disabled. Run the self-hosted Docker Compose "
                    "deployment or pip install chromadb to enable RAG."
                )
            elif not retriever.collection:
                response["note"] = (
                    f"No ChromaDB collection found at '{index_dir}'. The code "
                    "index has not been built yet — run "
                    "`python -m ai_context_engine.indexer <repo_path>` to build it."
                )
            else:
                response["note"] = (
                    "No code chunks matched the query. Try different keywords or "
                    "rebuild the index with `python -m ai_context_engine.indexer .`"
                )
        return response
    except Exception:
        return {"success": False, "errors": [MSG_INTERNAL_ERROR], "_status": 500}


def handle_impact_analysis(component: str, max_depth: int = 2) -> dict[str, Any]:
    """Perform impact analysis on a component using the Code Property Graph."""
    try:
        from ai_context_engine.knowledge_graph import KnowledgeGraph

        # Build graph on the fly (very fast for local files)
        kg = KnowledgeGraph()
        # Scan current workspace directory
        kg.scan_repo(".")

        subgraph = kg.generate_impact_subgraph(component, max_depth=max_depth)

        return {
            "success": True,
            "component": component,
            "max_depth": max_depth,
            "nodes_count": len(subgraph["nodes"]),
            "edges_count": len(subgraph["edges"]),
            "impact": subgraph,
        }
    except Exception:
        logger.exception("Failed to run impact analysis")
        return {"success": False, "errors": [MSG_INTERNAL_ERROR], "_status": 500}
