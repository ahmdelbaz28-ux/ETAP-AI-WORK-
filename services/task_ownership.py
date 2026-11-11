"""services/task_ownership.py — Authoritative Async Task Ownership and Access Enforcement (P0-3).

Enforces:
1. Cryptographic/trusted binding between Celery task_id, caller user_id, tenant_id, and user_role.
2. Tenant isolation: cross-tenant task inspection fails with non-disclosing 404 Not Found.
3. Role enforcement: only task owner or admin can inspect task status/results.
4. Fail-closed: missing task ownership metadata rejects access immediately.
5. Durable storage: PostgreSQL table `engineering_task_ownership` with Redis acceleration.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy import CheckConstraint, DateTime, Index, String, Text, select, update
from sqlalchemy.orm import Mapped, mapped_column

from api.database import Base, async_session
from services.study_service import _run_async

logger = logging.getLogger("engineering_service.task_ownership")

_OWNERSHIP_LOCK = threading.Lock()
_IN_MEMORY_TASK_OWNERSHIP: Dict[str, Dict[str, Any]] = {}
_REDIS_CLIENT = None
_REDIS_INITIALIZED = False


def _get_redis():
    global _REDIS_CLIENT, _REDIS_INITIALIZED
    if not _REDIS_INITIALIZED:
        _REDIS_INITIALIZED = True
        redis_url = os.getenv("REDIS_URL")
        if redis_url:
            try:
                import redis

                _REDIS_CLIENT = redis.Redis.from_url(redis_url, decode_responses=True)
                _REDIS_CLIENT.ping()
                logger.info("Task ownership connected to Redis at %s", redis_url)
            except Exception as e:
                logger.warning("Redis unavailable for task ownership; using database store: %s", e)
                _REDIS_CLIENT = None
    return _REDIS_CLIENT


# ---------------------------------------------------------------------------
# SQLAlchemy ORM Model
# ---------------------------------------------------------------------------


class EngineeringTaskOwnership(Base):
    """Authoritative persistent record of Celery task ownership and execution identity."""

    __tablename__ = "engineering_task_ownership"

    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    user_role: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    study_type: Mapped[str] = mapped_column(String(64), nullable=False, default="unknown")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="accepted")
    trace_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    task_metadata: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("length(task_id) > 0", name="chk_task_ownership_id_nonempty"),
        CheckConstraint("length(user_id) > 0", name="chk_task_ownership_user_nonempty"),
        CheckConstraint("length(tenant_id) > 0", name="chk_task_ownership_tenant_nonempty"),
        CheckConstraint("expires_at > created_at", name="chk_task_ownership_expiry"),
        Index("ix_task_ownership_tenant_user", "tenant_id", "user_id"),
        Index("ix_task_ownership_expires_at", "expires_at"),
        Index("ix_task_ownership_status", "status"),
    )


def _ensure_table_created() -> None:
    """Ensure engineering_task_ownership table is initialized in the database."""
    try:
        from api.database import engine as eng

        async def _init_table():
            async with eng.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: Base.metadata.create_all(
                        sync_conn, tables=[EngineeringTaskOwnership.__table__]
                    )
                )

        _run_async(_init_table())
    except Exception as exc:
        logger.debug("Task ownership table initialization check: %s", exc)


_ensure_table_created()


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class TaskOwnershipError(Exception):
    """Base exception for task ownership errors."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class TaskOwnershipPersistenceError(TaskOwnershipError):
    """Raised when failing to durably record task ownership in the database."""
    pass


class TaskTenantMismatchError(TaskOwnershipError):
    """Raised when caller tenant does not match task owner tenant (non-disclosing 404)."""
    pass


class TaskAccessForbiddenError(TaskOwnershipError):
    """Raised when caller is not the owner or an admin within the same tenant (403 Forbidden)."""
    pass


# ---------------------------------------------------------------------------
# Public Functions
# ---------------------------------------------------------------------------


def record_task_ownership(
    task_id: str,
    user_id: str,
    tenant_id: str,
    user_role: str = "",
    study_type: str = "unknown",
    metadata: Optional[Dict[str, Any]] = None,
    ttl_seconds: int = 604800,  # 7 days
    status: str = "accepted",
) -> Dict[str, Any]:
    """Durably record task ownership at the time of async enqueue.

    Strictly requires non-empty task_id, user_id, and tenant_id.
    Persists to the authoritative database; fail-closed on persistence failure.
    """
    clean_task_id = str(task_id or "").strip()
    clean_user_id = str(user_id or "").strip()
    clean_tenant_id = str(tenant_id or "").strip()
    clean_user_role = str(user_role or "").strip()
    clean_study_type = str(study_type or "unknown").strip()
    clean_status = str(status or "accepted").strip()

    if not clean_task_id:
        raise ValueError("task_id is required to record task ownership")
    if not clean_user_id:
        raise ValueError("user_id is required to record task ownership")
    if not clean_tenant_id:
        raise ValueError("tenant_id is required to record task ownership")

    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=ttl_seconds)
    meta_dict = metadata or {}
    meta_json = json.dumps(meta_dict) if meta_dict else None
    trace_id = str(meta_dict.get("trace_id", "")).strip() or None

    record = {
        "task_id": clean_task_id,
        "user_id": clean_user_id,
        "tenant_id": clean_tenant_id,
        "user_role": clean_user_role,
        "study_type": clean_study_type,
        "created_at": now.timestamp(),
        "expires_at": expires_at.timestamp(),
        "status": clean_status,
        "metadata": meta_dict,
    }

    # 1. Authoritative PostgreSQL persistence (Fail-Closed)
    async def _persist():
        async with async_session() as session:
            async with session.begin():
                entity = EngineeringTaskOwnership(
                    task_id=clean_task_id,
                    user_id=clean_user_id,
                    tenant_id=clean_tenant_id,
                    user_role=clean_user_role,
                    study_type=clean_study_type,
                    created_at=now,
                    expires_at=expires_at,
                    status=clean_status,
                    trace_id=trace_id,
                    task_metadata=meta_json,
                )
                await session.merge(entity)

    try:
        _run_async(_persist())
    except Exception as exc:
        logger.exception("Failed to persist task ownership to database for task %s: %s", clean_task_id, exc)
        raise TaskOwnershipPersistenceError(
            "TASK_OWNERSHIP_PERSISTENCE_FAILED",
            f"Failed to persist authoritative task ownership to database: {exc}",
        ) from exc

    # 2. Update thread-safe local cache
    with _OWNERSHIP_LOCK:
        _IN_MEMORY_TASK_OWNERSHIP[clean_task_id] = record

    # 3. Update Redis cache when available
    r = _get_redis()
    if r is not None:
        try:
            r.setex(f"etap:task_owner:{clean_task_id}", ttl_seconds, json.dumps(record))
        except Exception as e:
            logger.warning("Failed to write task ownership to Redis: %s", e)

    return record


def get_task_ownership(task_id: str) -> Optional[Dict[str, Any]]:
    """Retrieve task ownership record durably from cache or PostgreSQL."""
    clean_task_id = str(task_id or "").strip()
    if not clean_task_id:
        return None

    # 1. Check Redis cache first
    r = _get_redis()
    if r is not None:
        try:
            data = r.get(f"etap:task_owner:{clean_task_id}")
            if data:
                parsed = json.loads(data)
                with _OWNERSHIP_LOCK:
                    _IN_MEMORY_TASK_OWNERSHIP[clean_task_id] = parsed
                return parsed
        except Exception as e:
            logger.error("Failed to read task ownership from Redis: %s", e)

    # 2. Check local in-memory cache
    with _OWNERSHIP_LOCK:
        if clean_task_id in _IN_MEMORY_TASK_OWNERSHIP:
            return dict(_IN_MEMORY_TASK_OWNERSHIP[clean_task_id])

    # 3. Query authoritative PostgreSQL database
    async def _lookup() -> Optional[EngineeringTaskOwnership]:
        async with async_session() as session:
            stmt = select(EngineeringTaskOwnership).where(
                EngineeringTaskOwnership.task_id == clean_task_id
            )
            res = await session.execute(stmt)
            return res.scalar_one_or_none()

    try:
        row = _run_async(_lookup())
        if row is not None:
            raw_meta = row.task_metadata
            meta = json.loads(raw_meta) if raw_meta else {}
            record = {
                "task_id": row.task_id,
                "user_id": row.user_id,
                "tenant_id": row.tenant_id,
                "user_role": row.user_role,
                "study_type": row.study_type,
                "created_at": row.created_at.timestamp() if row.created_at else 0.0,
                "expires_at": row.expires_at.timestamp() if row.expires_at else 0.0,
                "status": row.status,
                "metadata": meta,
            }
            with _OWNERSHIP_LOCK:
                _IN_MEMORY_TASK_OWNERSHIP[clean_task_id] = record
            if r is not None:
                try:
                    ttl = max(60, int(record["expires_at"] - datetime.now(UTC).timestamp()))
                    r.setex(f"etap:task_owner:{clean_task_id}", ttl, json.dumps(record))
                except Exception:
                    pass
            return record
    except Exception as exc:
        logger.error("Failed to query task ownership from database for task %s: %s", clean_task_id, exc)

    return None


def update_task_status(task_id: str, new_status: str) -> bool:
    """Durably update status of a task ownership record."""
    clean_task_id = str(task_id or "").strip()
    clean_status = str(new_status or "").strip()
    if not clean_task_id or not clean_status:
        return False

    async def _update() -> bool:
        async with async_session() as session:
            async with session.begin():
                stmt = (
                    update(EngineeringTaskOwnership)
                    .where(EngineeringTaskOwnership.task_id == clean_task_id)
                    .values(status=clean_status)
                )
                res = await session.execute(stmt)
                return bool(res.rowcount and res.rowcount > 0)

    try:
        updated = _run_async(_update())
    except Exception as exc:
        logger.error("Failed to update task status in database for task %s: %s", clean_task_id, exc)
        updated = False

    with _OWNERSHIP_LOCK:
        if clean_task_id in _IN_MEMORY_TASK_OWNERSHIP:
            _IN_MEMORY_TASK_OWNERSHIP[clean_task_id]["status"] = clean_status

    r = _get_redis()
    if r is not None:
        try:
            cached = r.get(f"etap:task_owner:{clean_task_id}")
            if cached:
                obj = json.loads(cached)
                obj["status"] = clean_status
                r.set(f"etap:task_owner:{clean_task_id}", json.dumps(obj))
        except Exception:
            pass

    return updated


def verify_task_access(
    task_id: str,
    caller_user_id: str,
    caller_tenant_id: str,
    caller_role: str = "",
) -> Dict[str, Any]:
    """Verify caller is authorized to view or access this task.

    Rules:
    1. If no ownership record exists -> fail closed (TaskOwnershipError).
    2. If caller tenant != task owner tenant -> TaskTenantMismatchError (caller sees 404).
    3. If caller user != task owner user and caller role != 'admin' -> TaskAccessForbiddenError (403).
    4. Otherwise authorized -> returns ownership record.
    """
    ownership = get_task_ownership(task_id)
    if not ownership:
        raise TaskOwnershipError("TASK_OWNERSHIP_MISSING", f"Ownership record missing for task '{task_id}'")

    task_tenant = str(ownership.get("tenant_id", "")).strip()
    task_user = str(ownership.get("user_id", "")).strip()

    # Cross-tenant isolation: non-disclosing rejection
    if str(caller_tenant_id).strip() != task_tenant:
        raise TaskTenantMismatchError("TASK_NOT_FOUND", f"Task '{task_id}' not found")

    # Same tenant: enforce owner or admin
    c_role = str(caller_role).lower().strip()
    c_user = str(caller_user_id).strip()
    if c_role != "admin" and c_user != task_user:
        raise TaskAccessForbiddenError(
            "FORBIDDEN",
            f"User '{caller_user_id}' does not have permission to view task '{task_id}' owned by '{task_user}'",
        )

    return ownership
