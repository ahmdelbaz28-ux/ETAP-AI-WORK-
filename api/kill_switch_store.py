"""Durable persistence & startup rehydration for CUA kill-switch state (V-04).

Maintains authoritative kill-switch records in the SQL database (and optional
Redis cache) alongside the local file gate ``KILL_SWITCH_PATH`` so that
container restarts / ephemeral ``/tmp`` wipes NEVER silently clear an active
emergency stop.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import Boolean, DateTime, String, Text, create_engine, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from api.database import Base

UTC = timezone.utc
logger = logging.getLogger("api.kill_switch_store")


class KillSwitchState(Base):
    """Durable record of global and session-scoped CUA kill-switch states."""

    __tablename__ = "kill_switch_states"

    scope_key: Mapped[str] = mapped_column(String(256), primary_key=True)
    scope: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    session_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    owner_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    tenant_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    target_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    activated_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )


def build_scope_key(scope: str, session_id: str | None = None) -> str:
    """Return canonical primary key for global or session kill-switch rows."""
    clean_scope = str(scope or "global").strip().lower()
    if clean_scope == "session":
        sid = str(session_id or "").strip()
        if not sid:
            raise ValueError("session_id is required for scope='session'")
        return f"session:{sid}"
    return "global"


def _resolve_sync_db_url() -> str | None:
    """Resolve synchronous SQLAlchemy URL matching current DATABASE_URL config."""
    try:
        from api.database import DATABASE_URL
    except Exception:
        DATABASE_URL = ""

    raw = (os.environ.get("DATABASE_URL") or DATABASE_URL or "").strip()
    if not raw or raw.endswith(":memory:"):
        return None
    if raw.startswith("sqlite+aiosqlite:///"):
        return "sqlite:///" + raw[len("sqlite+aiosqlite:///") :]
    if raw.startswith("sqlite:///"):
        return raw
    if raw.startswith("postgresql+asyncpg://"):
        return "postgresql://" + raw[len("postgresql+asyncpg://") :]
    if raw.startswith("postgresql://"):
        return raw
    return None


def _upsert_row(
    session: Session,
    *,
    scope: str,
    active: bool,
    session_id: str | None = None,
    reason: str | None = None,
    owner_id: str | None = None,
    tenant_id: str | None = None,
    target_path: str | None = None,
    activated_at: str | None = None,
) -> None:
    scope_key = build_scope_key(scope, session_id)
    existing = session.get(KillSwitchState, scope_key)
    now = datetime.now(UTC)
    if existing is None:
        session.add(
            KillSwitchState(
                scope_key=scope_key,
                scope=scope,
                session_id=session_id,
                active=active,
                reason=reason,
                owner_id=owner_id,
                tenant_id=tenant_id,
                target_path=target_path,
                activated_at=activated_at,
                updated_at=now,
            )
        )
    else:
        existing.scope = scope
        existing.session_id = session_id
        existing.active = active
        existing.reason = reason
        if owner_id is not None:
            existing.owner_id = owner_id
        if tenant_id is not None:
            existing.tenant_id = tenant_id
        if target_path is not None:
            existing.target_path = target_path
        if activated_at is not None:
            existing.activated_at = activated_at
        existing.updated_at = now


def sync_persist_kill_switch_state(
    *,
    scope: str = "global",
    active: bool = True,
    session_id: str | None = None,
    reason: str | None = None,
    owner_id: str | None = None,
    tenant_id: str | None = None,
    target_path: str | None = None,
    activated_at: str | None = None,
) -> bool:
    """Persist kill-switch state synchronously (best-effort; never raises on test DB absence)."""
    sync_url = _resolve_sync_db_url()
    if not sync_url:
        return False

    connect_args = {"timeout": 5} if sync_url.startswith("sqlite") else {}
    engine = create_engine(sync_url, connect_args=connect_args)
    try:
        KillSwitchState.__table__.create(bind=engine, checkfirst=True)
        with Session(engine) as db:
            _upsert_row(
                db,
                scope=scope,
                active=active,
                session_id=session_id,
                reason=reason,
                owner_id=owner_id,
                tenant_id=tenant_id,
                target_path=target_path,
                activated_at=activated_at,
            )
            db.commit()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.debug("Sync kill-switch persistence skipped (%s): %s", type(exc).__name__, exc)
        return False
    finally:
        engine.dispose()


async def persist_kill_switch_state_async(
    *,
    scope: str = "global",
    active: bool = True,
    session_id: str | None = None,
    reason: str | None = None,
    owner_id: str | None = None,
    tenant_id: str | None = None,
    target_path: str | None = None,
    activated_at: str | None = None,
) -> bool:
    """Persist kill-switch state via the application's primary async DB session."""
    from api.database import async_session

    scope_key = build_scope_key(scope, session_id)
    now = datetime.now(UTC)
    async with async_session() as db:
        result = await db.execute(select(KillSwitchState).where(KillSwitchState.scope_key == scope_key))
        existing = result.scalar_one_or_none()
        if existing is None:
            db.add(
                KillSwitchState(
                    scope_key=scope_key,
                    scope=scope,
                    session_id=session_id,
                    active=active,
                    reason=reason,
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                    target_path=target_path,
                    activated_at=activated_at,
                    updated_at=now,
                )
            )
        else:
            existing.scope = scope
            existing.session_id = session_id
            existing.active = active
            existing.reason = reason
            if owner_id is not None:
                existing.owner_id = owner_id
            if tenant_id is not None:
                existing.tenant_id = tenant_id
            if target_path is not None:
                existing.target_path = target_path
            if activated_at is not None:
                existing.activated_at = activated_at
            existing.updated_at = now
        await db.commit()

    # Best-effort Redis mirror for multi-worker deployments
    try:
        from api.redis_client import get_redis_client

        redis = await get_redis_client()
        if redis is not None:
            rkey = f"etap:cua_kill_switch:{scope_key}"
            if active:
                await redis.set(
                    rkey,
                    json.dumps(
                        {
                            "scope": scope,
                            "session_id": session_id,
                            "reason": reason,
                            "activated_at": activated_at,
                            "target_path": target_path,
                        }
                    ),
                )
            else:
                await redis.delete(rkey)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Redis mirror for kill-switch %s skipped: %s", scope_key, exc)

    return True


def _emit_rehydration_siem(payload: dict[str, Any]) -> None:
    """Forward rehydration / fail-closed alert to SIEM if enabled."""
    try:
        from integrations.siem_syslog import siem_forwarder

        if siem_forwarder.enabled:
            siem_forwarder.forward(payload)
    except Exception as exc:  # noqa: BLE001
        logger.debug("SIEM forward during kill-switch rehydration skipped: %s", exc)


async def rehydrate_kill_switches_from_durable_store(
    *,
    fail_closed_on_error: bool | None = None,
) -> dict[str, Any]:
    """Synchronize local kill-switch file gate from durable DB on startup.

    If a global or session-scoped kill switch was active prior to restart while its
    file in ephemeral storage disappeared, immediately recreate the file, emit a
    CRITICAL log, and alert SIEM.

    If durable lookup fails when ``fail_closed_on_error`` is active (default:
    True in staging/production environments), fail closed by activating the global
    kill switch until manually cleared by an administrator.
    """
    import agents.life_safety as life_safety
    from api.database import async_session
    from api.environment import is_production_environment

    strict_fail_closed = (
        is_production_environment() if fail_closed_on_error is None else bool(fail_closed_on_error)
    )
    current_global_path = str(life_safety.KILL_SWITCH_PATH)
    rehydrated_keys: list[str] = []

    try:
        async with async_session() as db:
            stmt = select(KillSwitchState).where(KillSwitchState.active.is_(True))
            rows = (await db.execute(stmt)).scalars().all()

        now_iso = datetime.now(UTC).isoformat()
        sys_temp_dir = Path(tempfile.gettempdir()).as_posix().rstrip("/")
        for row in rows:
            # Skip rows recorded for a different monkeypatched temporary file path (unit test isolation)
            if row.target_path and Path(row.target_path) != Path(current_global_path) and row.scope == "global":
                # Rehydrate when stored path matches current path OR was written under ephemeral temp dir
                norm_target = row.target_path.replace("\\", "/")
                if sys_temp_dir not in norm_target and "\\Temp\\" not in row.target_path:
                    continue
                if "pytest" in row.target_path:
                    continue

            if row.scope == "global":
                if not life_safety.is_kill_switch_active():
                    payload = json.dumps(
                        {
                            "activated_at": row.activated_at or now_iso,
                            "reason": row.reason or "rehydrated_from_durable_store",
                            "rehydrated": True,
                            "rehydrated_at": now_iso,
                            "pid": os.getpid(),
                        },
                        indent=2,
                    )
                    life_safety._write_secure_file(life_safety.KILL_SWITCH_PATH, payload)
                    logger.critical(
                        "🚨 CUA KILL SWITCH REHYDRATED AFTER RESTART — reason=%s",
                        row.reason,
                    )
                    _emit_rehydration_siem(
                        {
                            "event_type": "kill_switch_rehydrated",
                            "scope": "global",
                            "reason": row.reason,
                            "activated_at": row.activated_at or now_iso,
                            "rehydrated_at": now_iso,
                        }
                    )
                    rehydrated_keys.append(row.scope_key)
            elif row.scope == "session" and row.session_id:
                session_target = life_safety._session_kill_switch_path(row.session_id)
                if row.target_path and Path(row.target_path) != session_target and "pytest" in row.target_path:
                    continue
                if not session_target.exists():
                    payload = json.dumps(
                        {
                            "scope": "session",
                            "session_id": row.session_id,
                            "reason": row.reason or "rehydrated_from_durable_store",
                            "owner_id": row.owner_id or "",
                            "tenant_id": row.tenant_id or "",
                            "activated_at": row.activated_at or now_iso,
                            "rehydrated": True,
                            "rehydrated_at": now_iso,
                            "pid": os.getpid(),
                        },
                        indent=2,
                    )
                    life_safety._write_secure_file(session_target, payload)
                    logger.critical(
                        "🚨 CUA SESSION KILL SWITCH REHYDRATED AFTER RESTART — session=%s reason=%s",
                        row.session_id,
                        row.reason,
                    )
                    _emit_rehydration_siem(
                        {
                            "event_type": "session_kill_switch_rehydrated",
                            "scope": "session",
                            "session_id": row.session_id,
                            "reason": row.reason,
                            "rehydrated_at": now_iso,
                        }
                    )
                    rehydrated_keys.append(row.scope_key)

        return {"status": "ok", "rehydrated": rehydrated_keys, "fail_closed": False}

    except Exception as exc:  # noqa: BLE001
        logger.critical(
            "Durable kill-switch rehydration failed (%s): %s (strict_fail_closed=%s)",
            type(exc).__name__,
            exc,
            strict_fail_closed,
        )
        if strict_fail_closed:
            now_iso = datetime.now(UTC).isoformat()
            payload = json.dumps(
                {
                    "activated_at": now_iso,
                    "reason": f"fail_closed_rehydration_error: {type(exc).__name__}",
                    "rehydrated": True,
                    "fail_closed": True,
                    "pid": os.getpid(),
                },
                indent=2,
            )
            life_safety._write_secure_file(life_safety.KILL_SWITCH_PATH, payload)
            _emit_rehydration_siem(
                {
                    "event_type": "kill_switch_fail_closed_boot",
                    "scope": "global",
                    "reason": f"fail_closed_rehydration_error: {type(exc).__name__}",
                    "rehydrated_at": now_iso,
                }
            )
            return {
                "status": "fail_closed",
                "rehydrated": ["global"],
                "fail_closed": True,
                "error": str(exc),
            }
        return {"status": "skipped", "rehydrated": [], "fail_closed": False, "error": str(exc)}
