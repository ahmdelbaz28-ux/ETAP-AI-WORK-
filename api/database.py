"""
api/database.py — Async SQLAlchemy database configuration.

Supports two backends:
  • PostgreSQL (production)  — asyncpg driver, connection pooling
  • SQLite    (dev / HF)     — aiosqlite driver, single-file

The backend is chosen automatically from DATABASE_URL:
  postgresql://...  → asyncpg  (production)
  sqlite:///...     → aiosqlite (development / HF Space)

Environment variables
---------------------
DATABASE_URL
    Full SQLAlchemy async connection string.
    Default: ``sqlite+aiosqlite:///./data/etap_platform.db``

DB_POOL_SIZE          (PostgreSQL only) — default 10
DB_MAX_OVERFLOW       (PostgreSQL only) — default 20
DB_POOL_TIMEOUT       (PostgreSQL only) — default 30 (seconds)
DB_POOL_RECYCLE       (PostgreSQL only) — default 1800 (seconds)
DB_ECHO               set to "true" to log all SQL statements
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
from collections.abc import AsyncGenerator

from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool, StaticPool

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

from api.environment import resolve_environment


def _tmp_data_dir_is_safe(path: str = "/tmp/data") -> bool:  # NOSONAR S5443: this function IS the safety check; the literal is the path under test, never used for writes
    """S5443 hardening: only use a publicly writable directory if we own it and it is not
    group/world writable (prevents tampering with the SQLite store by other local users)."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    import stat as _stat

    if st.st_uid != os.geteuid():
        return False
    return not (st.st_mode & (_stat.S_IWGRP | _stat.S_IWOTH))


_DEFAULT_DB_URL = (
    "sqlite+aiosqlite:////tmp/data/etap_platform.db"
    if _tmp_data_dir_is_safe()  # S5443: ownership + mode verified before use
    else "sqlite+aiosqlite:///./data/etap_platform.db"
)

_is_hf = bool(os.getenv("SPACE_ID") or os.getenv("HF_SPACE_ID"))
_env_name = resolve_environment(default="development", strict=True, require_explicit=_is_hf)

import re
from urllib.parse import urlparse


# Normalise plain postgres:// / postgresql:// → asyncpg driver, sqlite:// → aiosqlite
def _normalise_url(raw: str) -> str:
    """Convert bare database URLs to the correct async driver string."""
    raw = str(raw).strip().strip("\"'").strip()
    if "://" not in raw and ("supabase.co" in raw or "pooler.supabase.com" in raw):
        raw = "postgresql://" + raw
    if raw.startswith("postgres://"):
        raw = "postgresql+asyncpg://" + raw[len("postgres://") :]
    elif raw.startswith("postgresql://") and "+asyncpg" not in raw:
        raw = "postgresql+asyncpg://" + raw[len("postgresql://") :]
    elif raw.startswith("sqlite://") and "+aiosqlite" not in raw:
        raw = "sqlite+aiosqlite://" + raw[len("sqlite://") :]
    return raw


def get_raw_canonical_database_url(validate_staging: bool = True) -> str:
    """Return the raw canonical database URL based on environment.

    In staging (ENVIRONMENT=staging, stg, stage), STAGING_DATABASE_URL is supported when
    DATABASE_URL is unset or contains SQLite.
    If validate_staging=True and environment is staging, confirms the URL passes
    api.staging_guard.parse_and_validate_staging_db_url.
    Staging strictly requires dedicated Staging PostgreSQL and NEVER falls back to
    SQLite, production DATABASE_URL, or implicit development defaults.
    """
    env = resolve_environment(default="development", strict=True)
    raw = os.getenv("DATABASE_URL", "").strip().strip("\"'").strip()

    if env == "staging":
        from api.staging_guard import (
            DEFAULT_STAGING_PROJECT_REF,
            PROD_SUPABASE_PROJECT_REF,
            StagingGuardError,
            parse_and_validate_staging_db_url,
        )

        staging_url = os.getenv("STAGING_DATABASE_URL", "").strip().strip("\"'").strip()

        # Fail closed if DATABASE_URL points to production Supabase in staging
        if raw and PROD_SUPABASE_PROJECT_REF in raw:
            raise StagingGuardError(
                f"DATABASE_URL targets production Supabase instance ({PROD_SUPABASE_PROJECT_REF}). "
                "Production database reference is strictly forbidden in Staging. Fail closed."
            )

        if staging_url:
            raw = staging_url
        elif not raw or raw.startswith("sqlite"):
            if validate_staging:
                raise StagingGuardError(
                    f"Missing database configuration: Staging environment requires dedicated Staging PostgreSQL "
                    f"database URL (STAGING_DATABASE_URL pointing to '{DEFAULT_STAGING_PROJECT_REF}'). "
                    "SQLite and fallback to implicit development defaults are strictly forbidden in Staging. Fail closed."
                )

        if "://" not in raw and ("supabase.co" in raw or "pooler.supabase.com" in raw):
            raw = "postgresql://" + raw

        if validate_staging:
            parse_and_validate_staging_db_url(raw)

        return raw

    if "://" not in raw and ("supabase.co" in raw or "pooler.supabase.com" in raw):
        raw = "postgresql://" + raw

    return raw or _DEFAULT_DB_URL


def get_canonical_database_url(validate_staging: bool = True) -> str:
    """Resolve the canonical normalized database URL with proper async driver.

    In staging (ENVIRONMENT=staging), STAGING_DATABASE_URL is supported when
    DATABASE_URL is unset.
    If validate_staging=True and environment is staging, confirms the URL passes
    api.staging_guard.parse_and_validate_staging_db_url before returning.
    """
    raw = get_raw_canonical_database_url(validate_staging=validate_staging)
    return _normalise_url(raw)


_raw_db_url: str = get_raw_canonical_database_url(validate_staging=(_env_name == "staging"))


def sanitize_database_url_for_logging(url: str | None) -> str:
    """Return safe diagnostic representation of database URL without credentials or secrets.

    Examples:
        postgresql+asyncpg://user:pass@host:5432/db -> postgresql+asyncpg://[user:***]@host:5432/db
        sqlite+aiosqlite:///./data/app.db -> sqlite+aiosqlite:///./data/app.db
    """
    if not url:
        return "<unset>"
    try:
        clean_str = re.sub(r":([^/@]+)@", ":***@", str(url))
        parsed = urlparse(clean_str)
        scheme = parsed.scheme or "unknown"
        if "sqlite" in scheme:
            return f"{scheme}://{parsed.path}"
        host = parsed.hostname or "unknown"
        port = f":{parsed.port}" if parsed.port else ""
        db_name = (parsed.path or "").lstrip("/")
        user_info = ""
        if parsed.username:
            user_part = parsed.username.split(".")[0]
            user_info = f"[{user_part}:***]@"
        return f"{scheme}://{user_info}{host}{port}/{db_name}"
    except Exception:
        return re.sub(r":([^/@]+)@", ":***@", str(url))


try:
    make_url(_raw_db_url)
    DATABASE_URL: str = _normalise_url(_raw_db_url)
except Exception:
    if _env_name in ("staging", "production"):
        clean_err = sanitize_database_url_for_logging(_raw_db_url)
        raise RuntimeError(
            f"Failed to parse database URL in {_env_name} environment: {clean_err}. Fail closed."
        ) from None
    DATABASE_URL = _DEFAULT_DB_URL

_IS_POSTGRES = DATABASE_URL.startswith("postgresql+asyncpg")
_IS_SQLITE = DATABASE_URL.startswith("sqlite")

if _env_name == "staging" and _IS_SQLITE:
    raise RuntimeError("SQLite is strictly forbidden in Staging. Persistent PostgreSQL is required.")

from api.config_prod import validate_production_config

if _env_name in ("production", "staging") or _IS_SQLITE:
    validate_production_config(require_auth_keys=False, default_environment=_env_name)

if _IS_SQLITE:
    _sqlite_prefix = "sqlite+aiosqlite:///"
    _db_path = DATABASE_URL[len(_sqlite_prefix) :]
    logger.warning(
        "Using SQLite database (%s). "
        "This is suitable for local development but NOT for production. "
        "On HF Space with multiple replicas, each replica has its own "
        "SQLite file — data created on one replica is invisible to others. "
        "Set DATABASE_URL to a shared PostgreSQL instance in production.",
        _db_path,
    )
    _db_dir = os.path.dirname(_db_path)
    if _db_dir:
        os.makedirs(_db_dir, exist_ok=True)

# ---------------------------------------------------------------------------
# Connection pool configuration (PostgreSQL only)
# ---------------------------------------------------------------------------

_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "5"))
_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "10"))
_POOL_TIMEOUT = int(os.getenv("DB_POOL_TIMEOUT", "30"))
_POOL_RECYCLE = int(os.getenv("DB_POOL_RECYCLE", "3600"))
_DB_MAX_CONNECTIONS = int(os.getenv("DB_MAX_CONNECTIONS", "100"))
_WORKERS = int(os.getenv("WEB_CONCURRENCY", os.getenv("WORKERS", "4")))
_ECHO = os.getenv("DB_ECHO", "false").lower() == "true"

# ---------------------------------------------------------------------------
# Async engine
# ---------------------------------------------------------------------------


# In test environments (ENVIRONMENT=testing) we use NullPool to avoid the
# classic asyncpg + pytest TestClient event-loop conflict:
#   - The engine is created at module import time (bound to the import-time
#     event loop, or no loop at all).
#   - TestClient(app) starts a NEW event loop in its lifespan.
#   - init_db() then calls engine.begin() → pool.connect() → pool_pre_ping
#     triggers an asyncpg ping whose Future was bound to the import-time loop.
#   - Result: RuntimeError: Task got Future attached to a different loop.
# NullPool creates a fresh connection per checkout and disposes it on return,
# so there is no Future to share across loops. The production path keeps the
# default AsyncAdaptedQueuePool with pre-ping for stale-connection detection.
def _is_testing_env() -> bool:
    from api.environment import resolve_environment

    env = resolve_environment(default="")
    return env in ("test", "testing", "pytest") or "pytest" in sys.modules


def _build_postgres_engine(url: str):
    """Create an async PostgreSQL engine with sensible pool defaults.

    In test environments (``ENVIRONMENT=testing`` or ``ENVIRONMENT=test``)
    a ``NullPool`` is used to avoid the asyncpg + pytest TestClient event-loop
    conflict documented above. Production keeps the default pooled engine with pre-ping.
    """
    total_potential_connections = _WORKERS * (_POOL_SIZE + _MAX_OVERFLOW)
    if total_potential_connections > _DB_MAX_CONNECTIONS:
        logger.warning(
            "Database connection pool configuration exceeds DB_MAX_CONNECTIONS: "
            "workers (%d) * (pool_size (%d) + max_overflow (%d)) = %d > max_connections (%d). "
            "Risk of connection exhaustion. Adjust DB_POOL_SIZE and DB_MAX_OVERFLOW.",
            _WORKERS,
            _POOL_SIZE,
            _MAX_OVERFLOW,
            total_potential_connections,
            _DB_MAX_CONNECTIONS,
        )

    if _is_testing_env():
        return create_async_engine(
            url,
            echo=_ECHO,
            future=True,
            poolclass=NullPool,
            connect_args={
                "server_settings": {"application_name": "etap-engineering-service"},
                "timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "10")),
                "statement_cache_size": 0,
                "prepared_statement_cache_size": 0,
            },
        )

    return create_async_engine(
        url,
        echo=_ECHO,
        future=True,
        pool_size=_POOL_SIZE,
        max_overflow=_MAX_OVERFLOW,
        pool_timeout=_POOL_TIMEOUT,
        pool_recycle=_POOL_RECYCLE,
        pool_pre_ping=True,  # detect stale connections
        connect_args={
            "server_settings": {"application_name": "etap-engineering-service"},
            # Hard timeout for the initial TCP+TLS+auth handshake.
            # Without this, a dead/paused Supabase project causes the
            # register/login endpoints to hang for the default 60s before
            # returning 500 — far too long for a usable UX.
            "timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "10")),
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
        },
    )


def _build_sqlite_engine(url: str):
    """Create an async SQLite engine (no connection pool).

    SECURITY AUDIT 2026-07-29 (self-critique pass, RR-07):
    Previous version set `check_same_thread=False` to allow the async
    event loop's thread pool to share the SQLite connection, but did NOT
    enable WAL mode. Without WAL, SQLite uses rollback-journal mode which
    serialises ALL writes behind an exclusive lock — concurrent writes
    from async handlers + Celery workers raise `database is locked`
    errors and can corrupt the file under load.

    Fix: emit `PRAGMA journal_mode=WAL` on every new connection so that
    readers don't block writers and writers don't block readers. Also
    set `synchronous=NORMAL` (safe under WAL with single-writer workloads
    and ~10x faster than the default `FULL`), and `busy_timeout=5000` so
    a contended write waits up to 5 seconds before raising SQLITE_BUSY
    instead of failing immediately.

    These pragmas are no-ops on PostgreSQL (the `_IS_POSTGRES` branch
    uses `_build_postgres_engine` instead).
    """
    from sqlalchemy import event

    if ":memory:" in url:
        poolclass = StaticPool
    elif _is_testing_env():
        poolclass = NullPool
    else:
        poolclass = None

    engine = create_async_engine(
        url,
        echo=_ECHO,
        future=True,
        poolclass=poolclass,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragmas(dbapi_conn, _connection_record):  # noqa: ANN001
        # Applied to every new raw DBAPI connection. WAL mode persists
        # across connections (it's a database-level setting, not a
        # connection-level one) but re-issuing is cheap and idempotent.
        try:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()
        except Exception:
            # If the pragmas fail (e.g. read-only filesystem), log and
            # continue — the engine will still work, just with default
            # SQLite behaviour. We deliberately don't raise here because
            # this runs on every connect and a transient failure would
            # make the entire app unavailable.
            logger.warning("Failed to set SQLite WAL pragmas (continuing with defaults)")

    return engine


# Whether we have permanently fallen back to SQLite during this process.
# SECURITY (2026-07-21): The /tmp fallback path is REMOVED. Silently writing
# user data to /tmp/etap_platform_fallback.db caused permanent data loss on
# HF Space (which wipes /tmp on every restart) and silent data divergence
# across replicas. If Postgres is unreachable, init_db() now raises so the
# health check fails loudly and the deployment can be debugged, instead of
# accepting writes that disappear.
_FELL_BACK_TO_SQLITE: bool = False
_ALLOW_SQLITE_FALLBACK = (
    False  # Hard-disabled. Setting ALLOW_SQLITE_FALLBACK=true in env has NO effect.
)

# Kept for backward-compat with code that imports the symbol; init_db() no
# longer uses it. Removing it entirely would break downstream imports.
_FALLBACK_SQLITE_URL = "sqlite+aiosqlite:////tmp/data/etap_platform_fallback.db"  # NOSONAR — S5443: legacy constant, no longer used at runtime


if _IS_POSTGRES:
    engine = _build_postgres_engine(DATABASE_URL)
    logger.info(
        "PostgreSQL engine created (pool_size=%d, max_overflow=%d)",
        _POOL_SIZE,
        _MAX_OVERFLOW,
    )
else:
    engine = _build_sqlite_engine(DATABASE_URL)
    logger.info("SQLite engine created at %s", sanitize_database_url_for_logging(DATABASE_URL))

# ---------------------------------------------------------------------------
# Async session factory
# ---------------------------------------------------------------------------

# NOTE: async_session binds to the *current* engine at call time via the
# global below. When init_db() falls back from Postgres to SQLite, we
# re-bind async_session so subsequent requests use the working engine.
# This indirection is required because async_sessionmaker captures the
# engine reference at construction time.

async_session: async_sessionmaker[AsyncSession] = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)
async_session_factory = async_session


def _rebind_session(new_engine) -> None:
    """Re-create the async_session factory bound to *new_engine*.

    Called when init_db() falls back from Postgres to SQLite so that
    subsequent get_db() calls use the working engine.
    """
    global async_session, engine, _FELL_BACK_TO_SQLITE
    engine = new_engine
    async_session = async_sessionmaker(
        new_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    _FELL_BACK_TO_SQLITE = True


# ---------------------------------------------------------------------------
# Declarative base
# ---------------------------------------------------------------------------


class Base(DeclarativeBase):
    """Base class for all ORM models.

    All mapped classes should inherit from ``Base`` so that
    ``init_db`` can create their tables automatically.
    """


# ---------------------------------------------------------------------------
# Dependency
# ---------------------------------------------------------------------------


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields an async database session.

    The session is automatically closed when the request finishes, even
    if an exception is raised inside the route handler.
    """
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


@contextlib.asynccontextmanager
async def get_db_context() -> AsyncGenerator[AsyncSession, None]:
    """Async context manager that yields an async database session.

    Commits on successful completion, rolls back on exception, and guarantees closure.
    """
    async with async_session() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


# ---------------------------------------------------------------------------
# Health check helper
# ---------------------------------------------------------------------------


async def check_db_health() -> dict:
    """Ping the database and return a health status dict."""
    try:
        from sqlalchemy import text

        async with async_session() as session:
            # "SELECT 1" works on both PostgreSQL and SQLite — no need to
            # branch on _IS_POSTGRES. (SonarCloud S3923 flagged the
            # identical-branches if/else as redundant.)
            await session.execute(text("SELECT 1"))
        if _FELL_BACK_TO_SQLITE:
            _backend = "sqlite-fallback"
        elif _IS_POSTGRES:
            _backend = "postgresql"
        else:
            _backend = "sqlite"
        return {
            "status": "healthy" if not _FELL_BACK_TO_SQLITE else "degraded",
            "backend": _backend,
            "fallback_active": _FELL_BACK_TO_SQLITE,
        }
    except Exception as exc:
        logger.exception("Database health check failed: %s", exc)
        return {"status": "unhealthy", "error": "Database connection failed"}


# ---------------------------------------------------------------------------
# Initialization
# ---------------------------------------------------------------------------


async def init_db() -> None:
    """Create all tables that do not yet exist in the database.

    This should be called once during application startup, e.g. inside a
    FastAPI lifespan handler.

    All ORM models are imported inside this function so that
    ``Base.metadata`` is aware of every mapped table before
    ``create_all`` is called.

    SECURITY (2026-07-21): The silent SQLite fallback to /tmp has been
    REMOVED. If the primary database (PostgreSQL in production, SQLite in
    dev) is unreachable, this function raises so the failure is visible
    in logs and health checks — instead of silently writing to a /tmp
    file that gets wiped on container restart (which previously caused
    permanent data loss on HF Space).

    Example::

        @asynccontextmanager
        async def lifespan(app: FastAPI):
            await init_db()
            yield

        app = FastAPI(lifespan=lifespan)
    """
    # Import all ORM models so Base.metadata knows about their tables.
    import api.approvals  # noqa: F401  - registers PendingAction model
    import api.assets  # noqa: F401  - registers Asset model
    import api.auth  # noqa: F401  - registers User model
    import api.components  # noqa: F401  - registers Component model
    import api.export  # noqa: F401  - registers ExportHistory model
    import api.kill_switch_store  # noqa: F401  - registers KillSwitchState model (V-04)
    import api.models.solver_parameters  # noqa: F401  - registers ProjectSolverParameters model
    import api.notification_config  # noqa: F401  - registers NotificationConfig & WebhookConfig models
    import api.notifications  # noqa: F401  - registers Notification model
    import api.projects  # noqa: F401  - registers Project & StudyResult models
    import api.rbac  # noqa: F401  - registers Role Permission and UserRole models
    import api.study_versions  # noqa: F401  - registers StudyVersion model
    import api.tenants  # noqa: F401  - registers Tenant model (V-07 Phase 2)
    import cad_bim.db_models  # noqa: F401 - registers CadBimArtifact model for durable CAD/BIM storage
    import services.pilot_entitlements  # noqa: F401 - registers PilotEntitlement model
    import services.task_ownership  # noqa: F401 - registers EngineeringTaskOwnership model

    # StudyJob table for persistent task queue — optional import (core.models
    # may not be available in stripped-down deployments).
    with contextlib.suppress(ImportError):
        from core import models as _models  # noqa: F401

    try:
        if _IS_POSTGRES:
            from sqlalchemy import inspect

            from api.database_migrations import run_upgrade_head_sync

            def _inspect_tables(sync_conn):
                inspector = inspect(sync_conn)
                tables = set(inspector.get_table_names())
                return "alembic_version" in tables, len(tables) == 0, tables

            async with engine.connect() as conn:
                has_alembic, is_empty, existing_tables = await conn.run_sync(_inspect_tables)

            if not has_alembic and is_empty:
                logger.info(
                    "Empty PostgreSQL database detected — running alembic upgrade head to establish schema provenance..."
                )
                await asyncio.to_thread(run_upgrade_head_sync)
            elif not has_alembic and not is_empty:
                logger.warning(
                    "PostgreSQL database has tables %s but no alembic_version table. "
                    "Stamp on create_all without verification is strictly forbidden.",
                    existing_tables,
                )
            else:
                logger.info(
                    "PostgreSQL database with alembic_version detected — ensuring head migration is up-to-date..."
                )
                await asyncio.to_thread(run_upgrade_head_sync)
        else:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            logger.info("Database tables created/verified successfully (SQLite/dev mode)")

        # Ensure default platform tenant is seeded idempotently
        try:
            from api.tenants import ensure_default_tenant

            async with async_session() as session:
                await ensure_default_tenant(session)
            logger.info("Default platform organization/tenant verified successfully")
        except Exception as tenant_err:
            logger.warning("Failed to verify default tenant during init_db: %s", tenant_err)

        # Restore durable token blacklist into in-memory store for restart safety
        try:
            from api.auth import _load_revoked_tokens

            async with async_session() as session:
                await _load_revoked_tokens(session)
        except Exception as blacklist_err:
            logger.warning("Failed to restore token blacklist during init_db: %s", blacklist_err)

        # Seed component library definitions on startup if not present
        try:
            from api.components import ensure_seed_data

            async with async_session() as session:
                await ensure_seed_data(session)
        except Exception as seed_err:
            logger.warning("Failed to auto-seed components during init_db: %s", seed_err)

        # Seed & synchronize authoritative feature flags from PostgreSQL on startup
        try:
            from api.feature_flags import seed_feature_flags_if_needed

            async with async_session() as session:
                await seed_feature_flags_if_needed(session)
            logger.info("Authoritative PostgreSQL feature flags initialized successfully")
        except Exception as ff_err:
            logger.warning("Failed to initialize feature flags during init_db: %s", ff_err)
            env = os.environ.get("ENVIRONMENT", os.environ.get("ENV", "production")).lower()
            if env in ("staging", "production", "prod"):
                raise RuntimeError(
                    f"Authoritative feature flag initialization failed (Fail-Closed): {ff_err}"
                ) from ff_err

        return
    except Exception as exc:
        # No silent fallback. Re-raise so the failure is visible in the
        # startup log and the /healthz endpoint reports unhealthy.
        safe_url = sanitize_database_url_for_logging(DATABASE_URL)
        exc_category = type(exc).__name__
        safe_exc_msg = re.sub(r"://[^@]+@", r"://[REDACTED]@", str(exc))
        safe_exc_msg = re.sub(
            r"(password=)[^&;\s]+", r"\1[REDACTED]", safe_exc_msg,  # NOSONAR S2068: credential-redaction pattern, not a credential
        )
        safe_exc_msg = re.sub(
            r"(pwd=)[^&;\s]+", r"\1[REDACTED]", safe_exc_msg,  # NOSONAR S2068: credential-redaction pattern, not a credential
        )
        logger.error(
            "Database init FAILED for %s: %s: %s. "
            "No silent fallback is available — fix DATABASE_URL and restart. "
            "Previous versions silently fell back to /tmp SQLite, which caused "
            "permanent data loss on container restarts.",
            safe_url,
            exc_category,
            safe_exc_msg,
        )
        raise


async def close_db() -> None:
    """Gracefully dispose of database engine connection pool upon shutdown."""
    global engine
    if engine is not None:
        try:
            await engine.dispose()
            logger.info("Database engine disposed successfully")
        except Exception as exc:
            logger.warning("Error disposing database engine: %s", exc)
