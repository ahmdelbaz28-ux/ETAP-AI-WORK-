"""
Bootstrap module for the Engineering Service.
Handles initialization of logging, metrics, and core services with privacy controls.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import threading

# Prometheus metrics are optional for dev tooling / local environments.
# If prometheus_client isn't installed (or the interpreter isn't wired),
# fall back to no-op metric objects to prevent import-time failures.
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import import_module
from typing import Any

import structlog

try:
    _pc = import_module("prometheus_client")
    Counter = _pc.Counter
    Gauge = _pc.Gauge
    Histogram = _pc.Histogram
    Info = _pc.Info
except Exception:  # pragma: no cover

    class _PromStub:
        def __init__(self, *args, **kwargs):
            pass  # NOSONAR intentional no-op (protocol stub / test fixture)

        def labels(self, *args, **kwargs):
            return self

        def inc(self, *args, **kwargs):
            return None

        def dec(self, *args, **kwargs):
            return None

        def observe(self, *args, **kwargs):
            return None

        def set(self, *args, **kwargs):
            return None

        def info(self, *args, **kwargs):
            return None

    Counter = Gauge = Histogram = Info = _PromStub  # type: ignore

# ---------------------------------------------------------------------------
# Environment Variables and Configuration
# ---------------------------------------------------------------------------

# Privacy mode - when enabled, disables all external telemetry
PRIVACY_MODE = os.environ.get("PRIVACY_MODE", "false").lower() == "true"


# ---------------------------------------------------------------------------
# numpy-aware JSON sanitizer
# ---------------------------------------------------------------------------
# The native PowerSystemEngine returns dicts containing numpy scalars / arrays.
# Pydantic v2's default encoder cannot serialize them, so we recursively
# convert any numpy types to native Python equivalents before returning.
from typing import Any as _Any

try:
    import numpy as np  # type: ignore
except Exception:  # numpy is normally present, but be defensive
    np: _Any = None  # type: ignore


def _to_jsonable(  # NOSONAR
    obj: Any,
) -> Any:  # NOSONAR cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
    """Recursively convert numpy types (and other engine outputs) to native
    Python primitives that FastAPI / Pydantic can serialize as JSON."""
    if obj is None or isinstance(obj, (str, bool)):
        return obj
    if isinstance(obj, (int, float)):
        # Reject NaN/inf which are not valid JSON. math.isnan/isinf is
        # clearer than the `obj != obj` trick (SonarCloud S1764).
        if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
            return None
        return obj
    if isinstance(obj, complex):
        re, im = obj.real, obj.imag
        if np is None:
            import math as _math

            if not _math.isfinite(re):
                re = 0.0
            if not _math.isfinite(im):
                im = 0.0
        return {"re": _to_jsonable(re), "im": _to_jsonable(im)}
    if np is not None:
        if isinstance(obj, np.ndarray):
            return [_to_jsonable(x) for x in obj.tolist()]
        if isinstance(obj, (np.integer,)):
            return int(obj.item())
        if isinstance(obj, (np.floating,)):
            v = float(obj.item())
            if math.isnan(v) or math.isinf(v):
                return None
            return v
        if isinstance(obj, (np.bool_,)):
            return bool(obj.item())
        if isinstance(obj, np.complexfloating):
            return {"real": _to_jsonable(obj.real), "imag": _to_jsonable(obj.imag)}
    if isinstance(obj, dict):
        return {str(k): _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_to_jsonable(x) for x in obj]
    # Fallback: best-effort string coercion
    try:
        return json.loads(json.dumps(obj, default=str))
    except Exception:
        return str(obj)


# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------


class _TraceFilter:
    """Filter to add trace_id to log records when available in thread-local storage."""

    def __init__(self):
        self.local = threading.local()

    def filter(self, record: logging.LogRecord) -> bool:
        trace_id = getattr(self.local, "current_trace_id", "unknown")
        record.trace_id = trace_id
        return True


_trace_filter = _TraceFilter()


def _structlog_processor_wrapper(
    logger: Any, method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Wrapper to add trace_id from thread-local storage to structlog events."""
    trace_id = getattr(_trace_filter.local, "current_trace_id", "unknown")
    event_dict["trace_id"] = trace_id
    return event_dict


timestamper = structlog.processors.TimeStamper(fmt="iso")
pre_chain = [
    # Add the log level and a timestamp to the event_dict
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    _structlog_processor_wrapper,  # Add our trace_id wrapper
    timestamper,
    structlog.processors.StackInfoRenderer(),
]


# Configure structlog
structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.filter_by_level,
        structlog.processors.add_log_level,
        structlog.processors.StackInfoRenderer(),
        _structlog_processor_wrapper,  # Add trace_id
        structlog.stdlib.PositionalArgumentsFormatter(),
        timestamper,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.ExceptionRenderer(),
        structlog.processors.JSONRenderer(sort_keys=True),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)


# Create logger
logger = structlog.get_logger("engineering_service")

# Also configure the root logger to ensure consistency
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler()],
)
_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)
_root_logger.addFilter(_trace_filter)


# ---------------------------------------------------------------------------
# Lazy imports (heavy numerical libs only loaded on first request)
# ---------------------------------------------------------------------------

_POWER_SYSTEM_ENGINE: Any = None
_ETAP_PROVIDER: Any = None


def _get_power_system_engine():
    global _POWER_SYSTEM_ENGINE
    if _POWER_SYSTEM_ENGINE is None:
        from engine.engine import PowerSystemEngine

        _POWER_SYSTEM_ENGINE = PowerSystemEngine
    return _POWER_SYSTEM_ENGINE


def _get_etap_provider():
    """Factory function to get ETAP provider with privacy controls."""

    def factory():
        # Respect privacy mode setting
        if PRIVACY_MODE:
            # When privacy mode is enabled, ensure ETAP is disabled
            os.environ["USE_ETAP"] = "false"

        # Import and CALL the ETAP provider — return instance, not function
        from etap_integration.etap_provider import get_etap_provider

        return get_etap_provider()  # FIX: call the function, return an IEtapProvider instance

    return factory


# ---------------------------------------------------------------------------
# In-memory metrics (production: push to Prometheus / StatsD)
# ---------------------------------------------------------------------------


class _NoopMetric:  # pragma: no cover
    def labels(self, *args, **kwargs):
        return self

    def inc(self, *args, **kwargs):
        return None

    def dec(self, *args, **kwargs):
        return None

    def observe(self, *args, **kwargs):
        return None

    def set(self, *args, **kwargs):
        return None

    def info(self, *args, **kwargs):
        return None


# Prometheus metrics (runtime no-op fallback if prometheus_client isn't available)
try:  # pragma: no cover
    _requests_total = Counter(
        "requests_total",
        "Total number of requests processed",
        labelnames=["endpoint", "method", "status"],
    )
    _request_duration_seconds = Histogram(
        "request_duration_seconds",
        "Request duration in seconds",
        labelnames=["endpoint", "method"],
        buckets=(
            0.005,
            0.01,
            0.025,
            0.05,
            0.075,
            0.1,
            0.25,
            0.5,
            0.75,
            1.0,
            2.5,
            5.0,
            7.5,
            10.0,
            float("inf"),
        ),
    )
    _active_requests = Gauge(
        "active_requests",
        "Number of active requests",
        labelnames=["endpoint", "method"],
    )
    _service_info = Info("service", "Service information")
except Exception:  # pragma: no cover
    _requests_total = _NoopMetric()
    _request_duration_seconds = _NoopMetric()
    _active_requests = _NoopMetric()
    _service_info = _NoopMetric()

# Internal in-memory counters (thread-safe)
_metrics_lock = threading.Lock()
_request_count = 0
_success_count = 0
_failed_count = 0
_total_execution_time_sec = 0.0


def _increment_counter(counter_type: str) -> None:
    """Thread-safe increment of internal counters."""
    global _request_count, _success_count, _failed_count
    with _metrics_lock:
        if counter_type == "request":
            _request_count += 1
        elif counter_type == "success":
            _success_count += 1
        elif counter_type == "failed":
            _failed_count += 1


def _add_execution_time(delta: float) -> None:
    """Thread-safe execution time accumulator."""
    global _total_execution_time_sec
    with _metrics_lock:
        _total_execution_time_sec += delta


# ---------------------------------------------------------------------------
# Bootstrap lifespan manager
# ---------------------------------------------------------------------------


def _validate_environment() -> None:
    """Validate critical environment variables at startup."""
    from api.environment import precheck_deployment_environment

    env = precheck_deployment_environment()
    is_production = env in ("production", "prod", "staging")

    # Warn about missing optional-but-recommended vars
    warnings: list[str] = []
    if is_production:
        if not os.environ.get("JWT_SECRET_KEY"):
            warnings.append("JWT_SECRET_KEY not set - JWT tokens will not survive restarts")
        if not os.environ.get("AUDIT_HMAC_SECRET"):
            warnings.append(
                "AUDIT_HMAC_SECRET not set - audit log tamper protection uses plain SHA-256"
            )
        if not os.environ.get("ENGINEERING_SERVICE_API_KEY"):
            auth_disabled = os.environ.get("ENGINEERING_SERVICE_AUTH_DISABLED", "").lower() in (
                "1",
                "true",
                "yes",
            )
            if not auth_disabled:
                warnings.append("ENGINEERING_SERVICE_API_KEY not set and auth not disabled")

    # Fix 20: Validate EMAIL_APP_URL against allowlist at startup
    email_app_url = os.environ.get("EMAIL_APP_URL")
    if email_app_url:
        try:
            from api.auth import validate_email_app_url

            validate_email_app_url(email_app_url)
        except Exception as e:
            if is_production:
                raise RuntimeError(f"Startup validation failed: {e}") from e
            warnings.append(f"EMAIL_APP_URL validation warning: {e}")

    for w in warnings:
        logger.warning("env_validation: %s", w)


def _should_seed_rbac_at_startup() -> bool:
    """Return True if startup may run idempotent RBAC seeding cleanly.

    In strict production environments (excluding staging), startup RBAC database
    writes fail closed unless ``AGENT_ALLOW_PROD_SEED=1`` is explicitly set,
    matching the operator guard in ``scripts/rollback_rbac_seed.py`` and
    ``scripts/backfill_user_roles.py``.
    """
    from api.environment import is_strict_production_environment

    if is_strict_production_environment():
        return os.environ.get("AGENT_ALLOW_PROD_SEED", "").strip() == "1"
    return True


@asynccontextmanager
async def lifespan(_app: Any) -> AsyncIterator[None]:
    """
    Lifespan context manager for application startup and shutdown events.
    """
    logger.info("Application starting up")

    # Validate environment
    _validate_environment()

    # Privacy mode notification
    if PRIVACY_MODE:
        logger.info("Privacy mode enabled - external telemetry disabled")

    # Initialize database
    from api.database import init_db

    await init_db()

    # V-04: Rehydrate durable kill-switch state across container restarts (fail-closed)
    from api.kill_switch_store import rehydrate_kill_switches_from_durable_store

    await rehydrate_kill_switches_from_durable_store()

    # M4-B: Seed default RBAC roles and permissions idempotently at startup
    # Fail closed in strict production unless explicitly authorized via AGENT_ALLOW_PROD_SEED=1.
    if _should_seed_rbac_at_startup():
        try:
            from api.database import async_session
            from scripts.seed_rbac import ensure_default_rbac

            async with async_session() as rbac_session:
                async with rbac_session.begin():
                    await ensure_default_rbac(rbac_session)
            logger.info("[RBAC Seed] OK (idempotent)")
        except Exception as rbac_err:
            logger.warning("RBAC idempotent seed skipped during startup: %s", rbac_err)
    else:
        logger.info(
            "[RBAC Seed] Skipped at startup in strict production environment "
            "(requires explicit AGENT_ALLOW_PROD_SEED=1)."
        )

    # Initialize cache
    global _study_cache
    _study_cache = await _initialize_cache_with_retry()

    # M1.6: Fail-fast dynamic agent registry verification at startup
    try:
        from scripts.maintenance.verify_agents import verify_agent_registry

        verify_agent_registry(fail_loudly=True)
        logger.info(
            "M1.6 Agent registry verified successfully at startup"
        )  # nosemgrep: etap.logging.secret-in-log
    except Exception as ag_err:
        logger.critical("M1.6 Fail-Fast: Agent registry verification failed: %s", ag_err)
        raise RuntimeError(f"Startup aborted due to agent registry failure: {ag_err}") from ag_err

    # SCADA protocols wiring (additive, opt-in via env flag; default off).
    # Wrapped so a missing/broken protocol stack can never break app startup
    # (e.g. Linux builds without pymodbus/asyncua/c104 installed).
    if os.environ.get("SCADA_PROTOCOLS_ENABLED", "").lower() == "true":
        try:
            from digital_twin.event_bus import EventBus
            from scada_model.scada_model import SCADADatabase
            from scada_protocols.wiring import wire_into_app

            scada_db = SCADADatabase()
            event_bus = EventBus()
            wire_into_app(
                _app,
                scada_db=scada_db,
                event_bus=event_bus,
            )
            logger.info("scada_protocols wired into app")
        except Exception as e:
            logger.warning("scada_protocols wiring skipped: %s", e)

    try:
        from api.environment import resolve_environment
        from api.shared_handlers import VERSION as _app_version
        from core.metrics import set_app_info

        set_app_info(
            name="ahmedetap-engineering-service",
            version=str(_app_version),
            environment=resolve_environment(default="development"),
        )
    except Exception as metrics_err:
        logger.debug("set_app_info skipped in lifespan: %s", metrics_err)

    try:
        yield
    finally:
        logger.info("Application shutting down")
        # Perform cleanup if needed
        if hasattr(_study_cache, "clear"):
            try:
                await _study_cache.clear()
            except Exception as e:
                logger.warning("Cache cleanup failed: %s", e, exc_info=True)
        try:
            from api.database import close_db

            await close_db()
        except Exception as e:
            logger.warning("Database shutdown failed: %s", e, exc_info=True)
        try:
            from integrations import aclose_all

            await aclose_all()
        except Exception as e:
            logger.warning("Integrations shutdown failed: %s", e, exc_info=True)


async def _initialize_cache_with_retry(max_retries: int = 3) -> Any:
    """Initialize cache with retry mechanism.

    Set ``ENGINEERING_SERVICE_CACHE_DISABLED=true`` to skip Redis entirely
    and use the in-memory fallback immediately — useful for tests and local
    dev where Redis is not running.
    """
    from services.cache_service import StudyCache

    # Short-circuit: if cache is explicitly disabled, go straight to the
    # in-memory fallback. This avoids the 7-second retry delay (1+2+4s)
    # that occurs when Redis is unavailable.
    if os.environ.get("ENGINEERING_SERVICE_CACHE_DISABLED", "").lower() == "true":
        logger.info(
            "Cache disabled via ENGINEERING_SERVICE_CACHE_DISABLED — using in-memory fallback",
        )
        return StudyCache(redis_url="memory://fallback", ttl=3600)

    for attempt in range(max_retries):
        try:
            cache = StudyCache()
            # Test the cache connection
            if hasattr(cache, "ping"):
                ping_result = await cache.ping()
                if ping_result:
                    logger.info("Cache connection established (attempt %s)", attempt + 1)
                    return cache
                else:
                    logger.warning("Cache connection failed (attempt %s)", attempt + 1)
            else:
                logger.info("Cache initialized without ping (attempt %s)", attempt + 1)
                return cache
        except Exception as e:
            logger.warning(
                "Cache initialization failed (attempt %s): %s",
                attempt + 1,
                e,
                exc_info=True,
            )
            if attempt == max_retries - 1:
                logger.error("Failed to initialize cache after all retries, using fallback")
                # Return a basic in-memory cache as fallback
                return StudyCache(redis_url="memory://fallback", ttl=3600)
        await asyncio.sleep(2**attempt)  # Exponential backoff
    return None


# Initialize cache placeholder (actual init happens in lifespan)
_study_cache: Any = None
# NOTE: get_study_cache() accessor removed — had 0 external callers.
# The cache is initialized in lifespan() and used only internally
# for cleanup. External modules should import the canonical factory:
#   from engine.caching import get_study_cache   (engine-layer singleton)
#   from services.cache_service import get_study_cache  (service-layer async factory)


def get_logger() -> Any:
    """Get the configured logger instance."""
    return logger
