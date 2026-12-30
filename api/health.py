"""
Health and Metrics API Router
=============================
Handles all health check endpoints with REAL dependency checks.
Separated from main engineering service for better modularity.
"""

import logging
import os
import time
from typing import Dict, Optional

logger = logging.getLogger("api.health")

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from api._log_sanitize import sanitize_for_log  # noqa: E402
from api._messages import ISO_8601_UTC_FMT
from api.dependencies import CurrentUser, require_role
from api.environment import get_environment, is_production_environment
from api.shared_handlers import VERSION
from core.bootstrap import (
    _failed_count,
    _metrics_lock,
    _request_count,
    _success_count,
    _total_execution_time_sec,
)
from core.metrics import generate_metrics, get_metrics_content_type

router = APIRouter(prefix="", tags=["health"])


# Lazy imports for optional dependencies (DB + Redis). These are imported
# lazily inside the readiness check so that a missing or unreachable DB/Redis
# does not crash the /healthz liveness probe or import-time of this module.
def _check_db_health():
    """Lazy import of the async DB health check helper."""
    from api.database import check_db_health

    return check_db_health


def _get_redis_client_func():
    """Lazy import of the Redis client getter (returns None if not configured)."""
    from api.auth import _get_redis_client

    return _get_redis_client


# Fix for CRITICAL #1 (AhmedETAP_Error_Report_AR.pdf):
# These response models MUST inherit from pydantic.BaseModel so FastAPI can
# generate a valid response_model schema. Plain Python classes cause
# `fastapi.exceptions.FastAPIError: Invalid args for response field!` at
# router decoration time, which crashes the entire app on import.
class HealthResponse(BaseModel):
    status: str
    version: str
    timestamp: str
    trace_id: str


class ReadyResponse(BaseModel):
    ready: bool
    native_engine_available: bool
    etap_available: bool
    etap_availability_status: str = "unavailable"
    timestamp: Optional[str] = None
    trace_id: Optional[str] = None


class MetricsResponse(BaseModel):
    requests_total: int
    requests_success: int
    requests_failed: int
    avg_execution_time_ms: float
    trace_id: Optional[str] = None


@router.head("/")
@router.get("/")
async def root() -> Dict[str, str]:
    """Root endpoint — also handles HEAD / for HF Spaces health checks."""
    return {"message": "Ahmed etap Engineering Platform", "version": VERSION}


@router.head("/healthz")
@router.get("/healthz")
async def healthz() -> Dict[str, str]:
    """Lightweight liveness probe (no heavy initialization)."""
    return {
        "status": "ok",
        "environment": get_environment(strict=True),
    }


def _deployment_topology_is_multi_replica() -> bool:
    """Return True if DEPLOYMENT_TOPOLOGY indicates a multi-replica/cluster deployment.

    Reuses the canonical vocabulary from services.execution_orchestrator:
    ("multi_replica", "cluster", "distributed").
    In single-replica topologies (e.g. "single_replica", "standalone", or default),
    Redis is optional and local in-memory coordination is permitted.
    """
    topo = os.getenv("DEPLOYMENT_TOPOLOGY", "").strip().lower()
    return topo in ("multi_replica", "cluster", "distributed")


def _caller_holds_valid_service_key(request: Request) -> bool:
    """True only when the request presents the shared engineering service key.

    Mirrors security/abac.py's machine-credential comparison (constant-time,
    ENGINEERING_SERVICE_API_KEY with HF_API_KEY fallback) so the authorized
    CD gate — and only it — may read topology fields like ``project_ref``.
    Fail-closed on any mismatch.
    """
    import hmac as _hmac

    incoming = (request.headers.get("x-api-key") or "").strip()
    if not incoming:
        return False
    expected = (os.environ.get("ENGINEERING_SERVICE_API_KEY", "") or os.environ.get("HF_API_KEY", "")).strip()
    return bool(expected) and _hmac.compare_digest(incoming, expected)


def _extract_db_project_ref() -> "str | None":
    """The Supabase project ref of the canonical DATABASE_URL, or None.

    Kept OUT of /readyz (audit 2026-12: the public probe must not leak
    infrastructure topology) — consumed only by the authorized
    ``/readyz/target`` endpoint below.
    """
    try:
        from urllib.parse import urlparse

        from api.database import get_raw_canonical_database_url
        from api.staging_guard import extract_project_ref

        db_url = get_raw_canonical_database_url(validate_staging=False)
        if db_url and not db_url.startswith("sqlite"):
            return extract_project_ref(urlparse(db_url)) or None
    except Exception:
        return None
    return None


@router.get(
    "/readyz/target",
    tags=["Health"],
    responses={401: {"description": "A valid service key is required to read the deployment target."}},
)
async def readyz_target(request: Request) -> Dict[str, object]:
    """Authorized DB-target verification for the staging CD gate (cd-staging.yml).

    The staging deploy gate must INDEPENDENTLY confirm the Space targets the
    staging Supabase project (and never production). /readyz no longer carries
    ``project_ref`` publicly (audit 2026-12), so this dedicated endpoint
    returns it — plus the db backend — ONLY to a caller presenting the valid
    engineering service key. Fail-closed 401 for everyone else.
    """
    if not _caller_holds_valid_service_key(request):
        raise HTTPException(status_code=401, detail="A valid service key is required to read the deployment target.")
    return {"project_ref": _extract_db_project_ref()}


@router.head("/readyz")
@router.get("/readyz")
async def readyz() -> Dict[str, object]:
    """Readiness probe — checks critical dependencies.
    SECURITY/OPS (E-07): Previously this returned a hardcoded {"ready": True}
    regardless of DB/Redis state. K8s/HF would route traffic to a broken
    instance. Now performs real checks on DB + Redis and returns 503 if
    any critical dependency is down.
    """
    checks: Dict[str, object] = {"python": True, "imports": True}
    # DB check
    try:
        check_db_health = _check_db_health()
        db_health = await check_db_health()
        status = str(db_health.get("status", "unhealthy"))
        if status in ("healthy", "degraded"):
            checks["db"] = f"ok ({db_health.get('backend', 'unknown')})"
        else:
            checks["db"] = f"fail: {status}"
    except Exception as exc:
        # SECURITY (F-0be280d3e1): /readyz is public — raw exception strings
        # disclose connection host/port/project-ref internals that aid
        # targeted attacks against the data tier. Log the full detail
        # server-side (sanitized) and expose only the generic type name.
        logger.warning(
            "readyz db check failed: %s",
            sanitize_for_log(f"{type(exc).__name__}: {exc}", max_len=500),
        )
        checks["db"] = f"fail: {type(exc).__name__}"

    # Project ref extraction (sanitized, zero secret leakage)
    # SECURITY (audit 2026-12): the project ref must NOT appear in the public
    # /readyz response — it is infrastructure topology information that helps
    # an attacker target the Supabase project directly. It is kept in a local
    # variable for the internal staging readiness gate below.
    _readyz_proj_ref: str | None = None
    try:
        from urllib.parse import urlparse

        from api.database import get_raw_canonical_database_url
        from api.staging_guard import extract_project_ref

        db_url = get_raw_canonical_database_url(validate_staging=False)
        if db_url and not db_url.startswith("sqlite"):
            parsed_db = urlparse(db_url)
            _readyz_proj_ref = extract_project_ref(parsed_db) or None
    except Exception:
        _readyz_proj_ref = None

    # Redis check
    try:
        get_redis_client = _get_redis_client_func()
        r = get_redis_client()
        if r is None:
            # Redis is optional — mark as not-configured, not failed
            checks["redis"] = "not_configured"
        else:
            await r.ping()
            checks["redis"] = "ok"
    except Exception as exc:
        # SECURITY (F-0be280d3e1): drop raw exception text from the public
        # response; full detail goes to the server-side log only.
        logger.warning(
            "readyz redis check failed: %s",
            sanitize_for_log(f"{type(exc).__name__}: {exc}", max_len=500),
        )
        checks["redis"] = f"fail: {type(exc).__name__}"

    # Async execution availability: Celery/Redis background execution is not deployed
    # in this runtime profile (lightweight HF Space Gunicorn profile); synchronous
    # execution remains fully operational.
    checks["async_execution"] = "unavailable_lightweight_profile"
    checks["state_backend"] = "redis_distributed" if checks.get("redis") == "ok" else "in_memory_single_worker"

    # Schema check: read live alembic_version from database without head fallback
    current_rev = None
    head_rev = None
    try:
        from api.database_migrations import get_current_db_revision_async, get_head_revision

        head_rev = get_head_revision()
        current_rev = await get_current_db_revision_async()
        checks["schema_version"] = current_rev or "missing"
        checks["schema_head"] = head_rev or "unknown"
        if current_rev:
            checks["db_migration_revision"] = current_rev
    except Exception as exc:
        logger.warning(
            "readyz schema check failed: %s",
            sanitize_for_log(f"{type(exc).__name__}: {exc}", max_len=500),
        )
        checks["schema_version"] = f"unknown: {type(exc).__name__}"

    # Feature flags snapshot check: verify authoritative DB load in staging/production
    flags_init = False
    try:
        from api.feature_flags import is_flags_initialized_from_db

        flags_init = is_flags_initialized_from_db()
        checks["feature_flags"] = "initialized" if flags_init else "uninitialized"
    except Exception as exc:
        logger.warning(
            "readyz feature-flags check failed: %s",
            sanitize_for_log(f"{type(exc).__name__}: {exc}", max_len=500),
        )
        checks["feature_flags"] = f"unknown: {type(exc).__name__}"
        flags_init = False

    # Critical dependencies: DB must be ok. Redis is required in multi-replica/cluster
    # production deployments to coordinate rate limits and state across nodes.
    # In single-replica production (e.g. HF Space single-container), Redis is optional
    # and in-memory coordination is used. However, if REDIS_URL is configured but
    # unreachable, the probe fails closed (503) in all topologies.
    _env = get_environment(strict=True)
    is_prod = is_production_environment()
    multi_replica = _deployment_topology_is_multi_replica()
    redis_required = is_prod and multi_replica

    if checks["redis"] == "not_configured" and is_prod and not multi_replica:
        checks["redis"] = "not_configured_single_replica"

    db_ok = str(checks["db"]).startswith("ok")
    redis_failed = str(checks["redis"]).startswith("fail")
    redis_ok = checks["redis"] == "ok"
    all_ready = db_ok and not redis_failed and (redis_ok or not redis_required)

    # In production and staging: database migration revision must match expected head exactly
    if is_prod:
        schema_synced = bool(current_rev and head_rev and current_rev == head_rev)
        if not schema_synced:
            logger.warning(
                "Readiness rejected in %s: schema revision mismatch (db='%s', head='%s')",
                _env,
                current_rev,
                head_rev,
            )
            all_ready = False

        if not flags_init:
            logger.warning("Readiness rejected in %s: feature flags snapshot uninitialized from DB", _env)
            all_ready = False

    # In staging, readiness strictly requires persistent PostgreSQL, approved staging project ref,
    # and exact Alembic head match (head is 021_add_task_ownership; older revisions rejected)
    if _env == "staging":
        from api.staging_guard import DEFAULT_STAGING_PROJECT_REF, PROD_SUPABASE_PROJECT_REF

        db_backend = str(checks.get("db", "")).lower()
        proj_ref = _readyz_proj_ref
        schema_version = str(checks.get("schema_version", ""))
        schema_matches_head = bool(head_rev and (schema_version == head_rev or current_rev == head_rev))
        if (
            "sqlite" in db_backend
            or "postgres" not in db_backend
            or proj_ref == PROD_SUPABASE_PROJECT_REF
            or proj_ref != DEFAULT_STAGING_PROJECT_REF
            or not schema_matches_head
        ):
            all_ready = False

    # SECURITY (LB-2): Return HTTP 503 when not ready — K8s/HF readiness
    # probes check the HTTP status code, not the JSON body.
    status_code = 200 if all_ready else 503
    return JSONResponse(
        status_code=status_code,
        content={"ready": all_ready, "checks": checks},
    )


@router.get("/api/v1/health/schema")
async def schema_health() -> Dict[str, object]:
    """Return current database schema migration status (FIX-27)."""
    from api.database_migrations import check_schema_health

    return await check_schema_health()


@router.head("/health")
@router.get("/health")
@router.head("/api/health")
@router.get("/api/health")
@router.head("/api/v1/health")
@router.get("/api/v1/health")
async def health_check(request: Request) -> HealthResponse:
    return HealthResponse(
        status="healthy",
        version=VERSION,
        timestamp=time.strftime(ISO_8601_UTC_FMT, time.gmtime()),
        trace_id=request.state.trace_id,
    )


@router.get("/info")
@router.get("/api/v1/info")
async def platform_info(request: Request) -> Dict[str, object]:
    """Platform information endpoint — returns version, agent count, and module list.

    C.3 (Track C, Round 13): This endpoint is PUBLIC (no auth required) for
    backward compatibility with monitoring tools. The payload is RESTRICTED for
    unauthenticated callers to prevent agent-count / module enumeration.

    - Unauthenticated: {name, version, status} only
    - Authenticated (Bearer token or API key present): full payload
    """
    from api.shared_handlers import (
        AGENT_COUNT,
        SUPPORTED_STANDARDS,
        get_agents_catalog,
        rate_limiter,
    )

    client_ip = request.client.host if request.client else "unknown"
    if not rate_limiter.is_allowed(f"info:{client_ip}"):
        return JSONResponse(
            status_code=429,
            content={"detail": "Rate limit exceeded for /info"},
            headers={"Retry-After": str(getattr(rate_limiter, "window", 60))},
        )

    # Minimal public payload (always returned)
    public_payload: Dict[str, object] = {
        "name": "AhmedETAP Engineering Platform",
        "version": VERSION,
        "status": "healthy",
    }

    # Determine if request carries a credential
    _auth_header = request.headers.get("Authorization", "")
    _api_key_header = request.headers.get("X-API-Key", "") or request.headers.get(
        "X-Engineering-API-Key", ""
    )
    _is_authenticated = bool(_auth_header or _api_key_header)

    if not _is_authenticated:
        # Unauthenticated: return restricted payload only
        return public_payload

    # Authenticated: return full platform info
    _integrations_status = "unknown"
    try:
        from integrations import health_check_all

        _integrations_status = str(health_check_all().get("overall", "unknown"))
    except Exception:
        pass

    _untraced_llm_calls = 0
    try:
        from integrations.langfuse_llm import get_untraced_llm_call_count

        _untraced_llm_calls = int(get_untraced_llm_call_count())
    except Exception:
        pass

    catalog = get_agents_catalog()
    return {
        **public_payload,
        "agent_count": AGENT_COUNT,
        "active_agents": sum(1 for a in catalog if a.get("status") == "active"),
        "beta_agents": sum(1 for a in catalog if a.get("status") == "beta"),
        "pilot_gated_agents": sum(1 for a in catalog if a.get("status") == "pilot-gated"),
        "integrations_status": _integrations_status,
        "untraced_llm_calls": _untraced_llm_calls,
        "supported_standards": list(SUPPORTED_STANDARDS)
        if hasattr(SUPPORTED_STANDARDS, "__iter__")
        else SUPPORTED_STANDARDS,
        "modules": [
            "arcflash",
            "motorstarting",
            "stability",
            "cable-sizing",
            "earth-grid",
            "renewable",
            "battery-storage",
            "scada",
            "digital-twin",
            "predictive",
            "anomaly",
            "coordination",
            "goal-planner",
            "weather",
        ],
        "trace_id": request.state.trace_id,
    }


@router.get("/api/v1/knowledge")
async def knowledge_info():
    """Get knowledge base info (skills, RAG context metadata)."""
    from api.shared_handlers import build_knowledge_info

    return build_knowledge_info()


@router.head("/ready")
@router.get("/ready")
async def readiness_check(request: Request) -> ReadyResponse:
    native_ok = False
    etap_ok = False
    etap_status = "unavailable"
    try:
        import numpy  # noqa: F401
        import scipy  # noqa: F401

        native_ok = True
    except ImportError:
        pass
    try:
        from etap_integration.etap_provider import get_etap_provider

        provider = get_etap_provider()
        status_enum = provider.availability_status()
        etap_status = status_enum.value
        etap_ok = etap_status == "available"
    except Exception as exc:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.warning("etap_provider_unavailable: %s", str(exc))
    return ReadyResponse(
        ready=native_ok,
        native_engine_available=native_ok,
        etap_available=etap_ok,
        etap_availability_status=etap_status,
        timestamp=time.strftime(ISO_8601_UTC_FMT, time.gmtime()),
        trace_id=request.state.trace_id,
    )


@router.get("/metrics")
async def metrics(request: Request) -> MetricsResponse:
    with _metrics_lock:
        req_count = _request_count
        suc_count = _success_count
        fail_count = _failed_count
        total_time = _total_execution_time_sec
    avg_ms = (total_time / max(req_count, 1)) * 1000.0
    return MetricsResponse(
        requests_total=req_count,
        requests_success=suc_count,
        requests_failed=fail_count,
        avg_execution_time_ms=round(avg_ms, 2),
        trace_id=request.state.trace_id,
    )


@router.get("/prometheus/metrics")
async def prometheus_metrics() -> Response:
    """Prometheus metrics endpoint exposing counters, histograms, and gauges
    from ``core.metrics`` in the standard Prometheus exposition format.

    Returns
    -------
    Response with ``Content-Type: text/plain; version=0.0.4``

    Metrics include:
    - ``skill_operations_total`` — partitioned by operation and status
    - ``skill_operations_in_progress`` — gauge per operation type
    - ``skill_errors_total`` — by error type and skill name
    - ``execution_duration_seconds`` — histogram by skill and phase
    - ``executions_total`` — counter by skill and status
    - ``app_info`` — version metadata
    """
    return Response(
        content=generate_metrics(),
        media_type=get_metrics_content_type(),
    )



class UIBuildDiagnosticsResponse(BaseModel):
    """Build parity diagnostics comparing backend metadata vs compiled ui-dist (U-02)."""

    backend_version: str
    deploy_sha: str
    ui_dist_present: bool
    ui_dist_entry_file: Optional[str] = None
    ui_dist_entry_hash: Optional[str] = None
    ui_dist_fingerprint: Optional[str] = None
    computed_ui_fingerprint: Optional[str] = None
    in_sync: bool = False


def _compute_ui_dist_diagnostics() -> UIBuildDiagnosticsResponse:
    import hashlib
    import re
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent
    ui_dist_dir = repo_root / "ui-dist"
    fp_path = repo_root / "UI_BUILD_FINGERPRINT"
    recorded_fp = fp_path.read_text(encoding="utf-8").strip() if fp_path.exists() else None
    deploy_sha_path = repo_root / "DEPLOY_SHA"
    file_deploy_sha = (
        deploy_sha_path.read_text(encoding="utf-8").strip()
        if deploy_sha_path.exists()
        else ""
    )
    deploy_sha = (
        os.environ.get("DEPLOY_SHA")
        or os.environ.get("GIT_SHA")
        or os.environ.get("RAILWAY_GIT_COMMIT_SHA")
        or file_deploy_sha
        or "local-dev"
    )

    index_path = ui_dist_dir / "index.html"
    assets_dir = ui_dist_dir / "assets"
    if not index_path.exists() or not assets_dir.exists():
        return UIBuildDiagnosticsResponse(
            backend_version=VERSION,
            deploy_sha=deploy_sha,
            ui_dist_present=False,
            ui_dist_fingerprint=recorded_fp,
            in_sync=False,
        )

    index_bytes = index_path.read_bytes()
    index_text = index_bytes.decode("utf-8", errors="ignore")
    m = re.search(r"/assets/(index-[^\"'>\s]+\.js)", index_text)
    entry_file = m.group(1) if m else None
    entry_hash: Optional[str] = None
    if entry_file and (assets_dir / entry_file).exists():
        entry_hash = hashlib.sha256((assets_dir / entry_file).read_bytes()).hexdigest()[:16]

    index_hash = hashlib.sha256(index_bytes).hexdigest()
    sorted_assets = sorted(f.name for f in assets_dir.iterdir() if f.is_file())
    computed_fp = hashlib.sha256((index_hash + "\n" + "\n".join(sorted_assets)).encode("utf-8")).hexdigest()

    return UIBuildDiagnosticsResponse(
        backend_version=VERSION,
        deploy_sha=deploy_sha,
        ui_dist_present=True,
        ui_dist_entry_file=entry_file,
        ui_dist_entry_hash=entry_hash,
        ui_dist_fingerprint=recorded_fp,
        computed_ui_fingerprint=computed_fp,
        in_sync=bool(recorded_fp) and recorded_fp == computed_fp,
    )


_UI_BUILD_VIEWER_ROLES = (
    "viewer",
    "operator",
    "analyst",
    "engineer",
    "lead_engineer",
    "checker",
    "auditor",
    "safety_officer",
    "admin",
)


@router.get("/api/v1/diagnostics/ui-build", response_model=UIBuildDiagnosticsResponse)
async def ui_build_diagnostics(
    current_user: CurrentUser = Depends(require_role(*_UI_BUILD_VIEWER_ROLES)),  # noqa: B008
) -> UIBuildDiagnosticsResponse:
    """Return UI bundle fingerprint & entry bundle hash parity metadata (U-02, viewer+ via RBAC)."""
    _ = current_user
    return _compute_ui_dist_diagnostics()
