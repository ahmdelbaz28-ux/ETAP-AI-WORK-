"""
api/feature_flags.py — Feature Flags Management API.

Exposes endpoints for listing, viewing, and toggling runtime feature flags
for AhmedETAP modules (e.g. harmonic analysis, motor starting, stability).

Endpoints:
* ``GET   /api/v1/feature-flags``         — List all feature flags
* ``GET   /api/v1/feature-flags/{key}``    — Get a single feature flag
* ``PUT   /api/v1/feature-flags/{key}``    — Update / toggle a feature flag
* ``PATCH /api/v1/feature-flags/{key}``    — Toggle a feature flag
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

try:
    from typing import Annotated
except ImportError:
    from typing_extensions import Annotated

try:
    from filelock import FileLock

    _HAS_FILELOCK = True
except ImportError:
    _HAS_FILELOCK = False

UTC = timezone.utc  # noqa: UP017

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import Boolean, DateTime, Integer, String, Text, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from api.database import Base, get_db
from api.dependencies import CurrentUser, get_api_key, get_current_user_from_header

GATED_CAPABILITY_KEYS: frozenset[str] = frozenset({
    "scada",
    "digital_twin",
    "etap_gui",
    "generative_design",
    "ahmed_etap_orchestration",
})


class FeatureFlagRecord(Base):
    """Database model for durable PostgreSQL feature flag persistence."""

    __tablename__ = "feature_flags"
    __table_args__ = {"extend_existing": True}

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="beta", nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    rollout_percentage: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)


router = APIRouter(prefix="/api/v1/feature-flags", tags=["feature-flags"])

logger = logging.getLogger(__name__)

_process_lock = threading.Lock()


@contextmanager
def _acquire_flags_lock():
    """Acquire process-level and optional file-level lock for atomic RMW."""
    lock_path = _db_path().with_suffix(".lock")
    with _process_lock:
        if _HAS_FILELOCK:
            lock = FileLock(str(lock_path), timeout=10)
            with lock:
                yield
        else:
            yield


# ─── Defaults (loaded on first import or when DB file is missing) ────────
DEFAULT_FEATURE_FLAGS: dict[str, dict[str, Any]] = {
    "harmonic_analysis": {
        "enabled": False,
        "status": "beta",
        "description": "Harmonic analysis (IEEE 519) - Beta fail-closed",
        "rollout_percentage": 0,
    },
    "motor_starting": {
        "enabled": False,
        "status": "beta",
        "description": "Motor starting analysis (IEEE 399) - Beta fail-closed",
        "rollout_percentage": 0,
    },
    "transient_stability": {
        "enabled": False,
        "status": "beta",
        "description": "Transient stability analysis (IEEE 399) - Beta fail-closed",
        "rollout_percentage": 0,
    },
    "optimal_power_flow": {
        "enabled": False,
        "status": "beta",
        "description": "OPF (economic dispatch) - Beta fail-closed",
        "rollout_percentage": 0,
    },
    "cable_sizing": {
        "enabled": False,
        "status": "beta",
        "description": "Cable sizing per IEC 60364 (ampacity, derating, voltage drop) - Beta fail-closed",
        "rollout_percentage": 0,
    },
    "earth_grid": {
        "enabled": False,
        "status": "beta",
        "description": "Substation grounding grid design and step/touch potential per IEEE 80 - Beta fail-closed",
        "rollout_percentage": 0,
    },
    "renewable_integration": {
        "enabled": False,
        "status": "beta",
        "description": "Renewable energy integration (PV/Wind) per IEEE 1547-2018 - Beta fail-closed",
        "rollout_percentage": 0,
    },
    "battery_storage": {
        "enabled": False,
        "status": "beta",
        "description": "Battery energy storage system (BESS) sizing & dispatch per IEC 62933 - Beta fail-closed",
        "rollout_percentage": 0,
    },
    "scada": {
        "enabled": False,
        "status": "pilot",
        "description": "SCADA integration, state estimation, and IEC 61850 data mapping - PILOT fail-closed",
        "rollout_percentage": 0,
    },
    "etap_gui": {
        "enabled": False,
        "status": "pilot",
        "description": "ETAP GUI Agent (CUA automation with kill-switch safeguards - PILOT fail-closed)",
        "rollout_percentage": 0,
    },
    "data_import": {
        "enabled": False,
        "status": "beta",
        "description": "In-chat power system data import (P9) - fail-closed by default",
        "rollout_percentage": 0,
    },
    "data_export": {
        # P0.3 — Fail-closed: production requires explicit admin activation.
        # In dev/test ENV, is_feature_enabled() forces True for all flags, so
        # developers are unaffected. In production, add to allow_list or set
        # rollout_percentage > 0 after the export:create RBAC gate is verified.
        "enabled": False,
        "status": "beta",
        "description": "In-chat and REST power system data export (P9) — fail-closed by default",
        "rollout_percentage": 0,
    },
    "data_export_cim": {
        "enabled": False,
        "status": "beta",
        "description": "CIM XML for Schneider ADMS export (P9) — fail-closed by default",
        "rollout_percentage": 0,
    },
    "arcgis_provider": {
        "enabled": False,
        "status": "beta",
        "description": "ArcGIS Online / Portal REST API integration",
        "rollout_percentage": 0,
    },
    "gis_write": {
        "enabled": False,
        "status": "beta",
        "description": "Safe ArcGIS Online / Enterprise write operations via applyEdits",
        "rollout_percentage": 0,
    },
    "etap_rest_draw": {
        "enabled": False,
        "status": "alpha",
        "description": "Automatic ETAP drawing via DataHub etapAPI (dual-control, OFF by default)",
        "rollout_percentage": 0,
    },
    "zenon_import": {
        "enabled": False,
        "status": "alpha",
        "description": "Zenon network export v1 parsing and IR conversion (fail-closed, OFF by default)",
        "rollout_percentage": 0,
    },
    "etap_draw_full_network": {
        "enabled": False,
        "status": "alpha",
        "description": "Full multi-element ETAP drawing from project assets (dual-control, OFF by default)",
        "rollout_percentage": 0,
    },
    "arcfm_connector": {
        "enabled": False,
        "status": "alpha",
        "description": "ArcFM / Feeder Services connector (abstract, fail-closed BLOCKED)",
        "rollout_percentage": 0,
    },
    "adms_ecostruxure_connector": {
        "enabled": False,
        "status": "alpha",
        "description": "EcoStruxure ADMS / GRR connector (abstract, fail-closed BLOCKED)",
        "rollout_percentage": 0,
    },
    "production_hardening": {
        "enabled": True,
        "status": "ga",
        "description": "Enforce real integrations, fail closed on mock",
        "rollout_percentage": 100,
    },
    "chat_first_ui": {
        "enabled": True,
        "status": "ga",
        "description": "Unified chat-first conversational engineering workspace (ChatWorkspace)",
        "rollout_percentage": 100,
    },
    "token_governance": {
        "enabled": False,
        "status": "beta",
        "description": "Token Governance Layer (Token Budgeting, Semantic Cache, RAG & Prompt Versioning)",
        "rollout_percentage": 0,
    },
    "use_pso_coordination": {
        "enabled": False,
        "status": "beta",
        "description": "Enable PSO-based protection coordination optimization (replaces linear TMS sweep)",
        "rollout_percentage": 0,
    },
    "use_warm_start": {
        "enabled": False,
        "status": "beta",
        "description": "Enable warm-start voltage memory for Newton-Raphson load flow solver",
        "rollout_percentage": 0,
    },
    "use_bandit_router": {
        "enabled": False,
        "status": "beta",
        "description": "Enable Contextual Bandit (LinUCB) learning router for intent resolution with GoalRouter fallback",
        "rollout_percentage": 0,
    },
    "generative_design": {
        "enabled": False,
        "status": "experimental",
        "description": "Generative Substation & Feeder Design Scaffold (topology, equipment sizing, protection scheme)",
        "rollout_percentage": 0,
    },
    "breaker_duty": {
        "enabled": False,
        "status": "beta",
        "description": "Breaker Duty evaluation per IEC 62271-100 against catalog switchgear limits",
        "rollout_percentage": 0,
    },
    "digital_twin": {
        "enabled": False,
        "status": "pilot",
        "description": "Digital twin sync (PILOT silent-observer, fail-closed)",
        "rollout_percentage": 0,
    },
    "chat_system_prompt": {
        "enabled": False,
        "status": "beta",
        "description": "Inject canonical etap_engineer_agent system prompt and engineering temperature/token limits",
        "rollout_percentage": 0,
    },
    "chat_history_prune": {
        "enabled": False,
        "status": "beta",
        "description": "Prune chat conversation history exceeding token budget while preserving system prompt",
        "rollout_percentage": 0,
    },
    "rag_model2vec": {
        "enabled": False,
        "status": "beta",
        "description": "Enable CPU-optimized model2vec embedding inference for engineering knowledge search",
        "rollout_percentage": 0,
    },
    "chat_structured": {
        "enabled": False,
        "status": "beta",
        "description": "Enforce Pydantic EngineerAnswer schema validation for chat responses",
        "rollout_percentage": 0,
    },
    "langfuse_output_capture": {
        "enabled": False,
        "status": "beta",
        "description": "Allow capturing chat stream response output in Langfuse LLM traces",
        "rollout_percentage": 0,
    },
}

FEATURE_FLAGS = DEFAULT_FEATURE_FLAGS
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / ".feature-flags.json"


def _db_path() -> Path:
    """Return the path to the feature-flags JSON file (env-overridable)."""
    p = os.getenv("FEATURE_FLAGS_PATH") or os.getenv("FEATURE_FLAGS_DB_PATH")
    if p:
        return Path(p)
    return DEFAULT_DB_PATH


def _load_flags() -> dict[str, dict[str, Any]]:
    """Load flags from disk, falling back to defaults if the file is missing/corrupt."""
    path = _db_path()
    if not path.exists():
        return copy.deepcopy(DEFAULT_FEATURE_FLAGS)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                merged = copy.deepcopy(DEFAULT_FEATURE_FLAGS)
                for k, v in data.items():
                    if isinstance(v, dict):
                        merged[k] = copy.deepcopy(v)
                return merged
    except Exception as e:
        logger.warning("Failed to read feature flags from %s: %s; using defaults", path, e)
    return copy.deepcopy(DEFAULT_FEATURE_FLAGS)


def _save_flags(flags: dict[str, dict[str, Any]]) -> None:
    """Persist flags to disk."""
    path = _db_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(flags, f, indent=2, ensure_ascii=False)
        tmp.replace(path)
    except Exception as e:
        logger.error("Failed to persist feature flags to %s: %s", path, e)
        raise RuntimeError(f"Failed to persist feature flags to {path}: {e}") from e


def _check_env_override(key: str) -> bool | None:
    env_override = os.getenv(f"FEATURE_FLAG_{key.upper()}")
    if env_override is not None:
        return env_override.strip().lower() in ("1", "true", "yes", "on")
    return None


def _get_current_env() -> str:
    """Return normalized environment name.

    If ENV is explicitly set (e.g. in test suites using monkeypatch.setenv('ENV', ...)),
    it takes precedence. Otherwise checks ENVIRONMENT (used by Docker and staging containers),
    falling back to APP_ENV or 'development'.
    """
    env = os.getenv("ENV")
    if env:
        return env.strip().lower()
    raw = os.getenv("ENVIRONMENT") or os.getenv("APP_ENV") or "development"
    return raw.strip().lower()


def _is_dev_test_env() -> bool:
    env = _get_current_env()
    return env in ("development", "dev", "test")


def _format_flag_item(key: str, cfg: dict[str, Any], env: str) -> dict[str, Any]:
    enabled = bool(cfg.get("enabled", False))
    effective = True if env in ("development", "dev", "test") else enabled
    return {
        "key": key,
        "flag_id": key,
        "enabled": enabled,
        "status": cfg.get("status", "beta"),
        "description": cfg.get("description", ""),
        "effective_enabled": effective,
    }


def is_enabled(key: str, default: bool = True) -> bool:
    """Check if a feature flag is enabled."""
    return is_feature_enabled(key, default)


def is_feature_enabled(key: str, default: bool = True) -> bool:
    """Check if a feature flag is enabled.

    In development/testing environments (ENV=development/test or APP_ENV=dev),
    all flags return True unless explicitly disabled via the ENV override:
      FEATURE_FLAG_<KEY_UPPERCASE>=false
    """
    override = _check_env_override(key)
    if override is not None:
        return override

    if _is_dev_test_env():
        return True

    flags = _load_flags()
    if key in flags:
        return bool(flags[key].get("enabled", default))
    return default


def is_strict_feature_enabled(key: str, default: bool = False) -> bool:
    """Check if a feature flag is enabled strictly from stored config or env override.

    Unlike is_feature_enabled(), this helper does not force True in dev/test environments.
    This guarantees that performance accelerators and experimental optimizers (e.g.
    use_pso_coordination, use_warm_start) remain strictly opt-in,
    preventing non-deterministic side-effects or regressions in standard regression suites.
    (M4.5: `use_model_cascade` was removed from the flag registry — LLM provider/model
    policy now lives exclusively in config/llm-provider-policy.json.)
    """
    override = _check_env_override(key)
    if override is not None:
        return override

    flags = _load_flags()
    if key in flags:
        return bool(flags[key].get("enabled", default))
    return default


def get_disabled_studies() -> list[str]:
    """Return a list of study types that are currently disabled by feature flags.

    In dev/test environments, returns an empty list (all studies enabled).
    """
    env = _get_current_env()
    if env in ("development", "dev", "test"):
        return []

    flags = _load_flags()
    disabled = []
    for key, cfg in flags.items():
        if not cfg.get("enabled", False):
            disabled.append(key)
    return disabled


def get_flag_metadata(key: str) -> dict[str, Any] | None:
    """Return flag metadata dictionary or None if not found."""
    flags = _load_flags()
    return flags.get(key)


def _check_allow_list(allow_list: Any, user_id: str | None, roles: list[str] | None) -> bool:
    if not isinstance(allow_list, (list, tuple, set)):
        return False
    if user_id is not None and str(user_id).strip() and user_id in allow_list:
        return True
    if roles:
        return any(role in allow_list for role in roles)
    return False


def _check_rollout_pct(rollout: Any, user_id: str | None) -> bool:
    if rollout is None or rollout == "" or user_id is None or not str(user_id).strip():
        return False
    try:
        pct = int(rollout)
    except (TypeError, ValueError):
        return False
    pct = max(0, min(100, pct))
    if pct <= 0:
        return False
    digest = hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()
    bucket = int(digest, 16) % 100
    return bucket < pct


def evaluate_flag_with_rollout(
    key: str,
    user_id: str | None = None,
    roles: list[str] | None = None,
) -> bool:
    """Evaluate a feature flag with optional gradual-rollout rules."""
    flags = _load_flags()
    cfg = flags.get(key, {})
    if not isinstance(cfg, dict):
        cfg = {}

    if bool(cfg.get("enabled", False)):
        return True

    if _check_allow_list(cfg.get("allow_list"), user_id, roles):
        return True

    return _check_rollout_pct(cfg.get("rollout_percentage"), user_id)


# ─── Pydantic schemas ────────────────────────────────────────────────────
class FeatureFlagOut(BaseModel):
    key: str
    flag_id: str
    enabled: bool
    status: str
    description: str
    effective_enabled: bool


class FeatureFlagListOut(BaseModel):
    success: bool = True
    flags: list[dict[str, Any]]
    data: list[dict[str, Any]]
    total: int
    env: str


class FeatureFlagPatch(BaseModel):
    enabled: Optional[bool] = Field(default=None, description="New enabled state for the flag")
    status: Optional[str] = Field(
        default=None,
        pattern=r"^(alpha|beta|stable|deprecated|experimental)$",
        description="New status for the flag",
    )

    @model_validator(mode="after")
    def validate_at_least_one_field(self) -> FeatureFlagPatch:
        if self.enabled is None and self.status is None:
            raise ValueError("At least one field ('enabled' or 'status') must be provided")
        return self


# ─── Auth dependency ─────────────────────────────────────────────────────
def _require_permission(resource: str, action: str):
    return get_api_key


async def _verify_admin(  # NOSONAR python:S7503 async required for FastAPI dependency resolution
    api_key: str = Depends(get_api_key),
    user: CurrentUser = Depends(get_current_user_from_header),
) -> CurrentUser:
    if getattr(user, "role", None) != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="MAKER_CHECKER_VIOLATION: Admin role required to modify feature flags",
        )
    return user


def _require_admin():
    return _verify_admin


def _apply_flag_patch(
    flags: dict[str, dict[str, Any]], key: str, payload: FeatureFlagPatch
) -> bool:
    old_value = bool(flags[key].get("enabled", False))
    if payload.enabled is not None:
        flags[key]["enabled"] = bool(payload.enabled)
    if payload.status is not None:
        flags[key]["status"] = payload.status
    flags[key]["updated_at"] = datetime.now(UTC).isoformat()
    return old_value


async def _load_flags_from_db(db: AsyncSession) -> dict[str, dict[str, Any]]:
    """Query DB for feature flags and overlay them onto loaded defaults."""
    try:
        res = await db.execute(select(FeatureFlagRecord))
        records = res.scalars().all()
        if not records:
            return _load_flags()
        flags = _load_flags()
        for r in records:
            if r.key in flags:
                flags[r.key]["enabled"] = bool(r.enabled)
                flags[r.key]["status"] = str(r.status)
                if r.description:
                    flags[r.key]["description"] = str(r.description)
                flags[r.key]["rollout_percentage"] = int(r.rollout_percentage)
                if r.updated_at:
                    flags[r.key]["updated_at"] = r.updated_at.isoformat()
        return flags
    except Exception as exc:
        logger.warning("Could not read feature_flags table from DB: %s; using local cache", exc)
        return _load_flags()


# ─── Endpoints ───────────────────────────────────────────────────────────
@router.get("", dependencies=[Depends(_require_permission("feature_flags", "read"))])
@router.get(
    "/",
    dependencies=[Depends(_require_permission("feature_flags", "read"))],
    include_in_schema=False,
)
async def list_feature_flags(request: Request, db: AsyncSession = Depends(get_db)):
    """List all feature flags with their effective state for the current ENV."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    env = _get_current_env()
    flags = await _load_flags_from_db(db)
    items = [_format_flag_item(k, v, env) for k, v in flags.items()]
    return JSONResponse(
        content={
            "success": True,
            "flags": items,
            "data": items,
            "total": len(items),
            "env": env,
            "trace_id": trace_id,
        }
    )


@router.get("/{key}", dependencies=[Depends(_require_permission("feature_flags", "read"))])
async def get_feature_flag(request: Request, key: str, db: AsyncSession = Depends(get_db)):
    """Return a single feature flag by key."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    flags = await _load_flags_from_db(db)
    if key not in flags:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Feature flag '{key}' not found",
        )
    env = _get_current_env()
    item = _format_flag_item(key, flags[key], env)
    return JSONResponse(
        content={
            "success": True,
            **item,
            "data": item,
            "trace_id": trace_id,
        }
    )


@router.put("/{key}")
@router.patch("/{key}")
async def update_feature_flag(
    request: Request,
    key: str,
    payload: FeatureFlagPatch,
    _admin: Annotated[CurrentUser, Depends(_require_admin())],
    db: AsyncSession = Depends(get_db),
):
    """Toggle or update a feature flag with durable PostgreSQL persistence and policy-gate enforcement."""
    # Fail-closed policy gate: gated features must never be enabled via runtime API
    if key in GATED_CAPABILITY_KEYS and payload.enabled is True:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"POLICY_DENIED: Capability '{key}' is policy-gated and cannot be enabled via runtime feature-flags API.",
        )

    trace_id = getattr(request.state, "trace_id", "unknown")
    with _acquire_flags_lock():
        flags = _load_flags()
        if key not in flags:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Feature flag '{key}' not found",
            )
        old_value = _apply_flag_patch(flags, key, payload)

        # Durable PostgreSQL persistence
        try:
            record = await db.get(FeatureFlagRecord, key)
            if record is None:
                record = FeatureFlagRecord(
                    key=key,
                    enabled=bool(flags[key].get("enabled", False)),
                    status=str(flags[key].get("status", "beta")),
                    description=str(flags[key].get("description", "")),
                    rollout_percentage=int(flags[key].get("rollout_percentage", 0)),
                    updated_at=datetime.now(UTC),
                    updated_by=_admin.user_id if hasattr(_admin, "user_id") else "admin",
                )
                db.add(record)
            else:
                if payload.enabled is not None:
                    record.enabled = bool(payload.enabled)
                if payload.status is not None:
                    record.status = str(payload.status)
                record.updated_at = datetime.now(UTC)
                record.updated_by = _admin.user_id if hasattr(_admin, "user_id") else "admin"
            await db.commit()
        except Exception as db_exc:
            await db.rollback()
            logger.error("Failed to persist feature flag update to database for %s: %s", key, db_exc)
            if not _is_dev_test_env():
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Failed to persist feature flag update to durable database",
                ) from db_exc

        try:
            _save_flags(flags)
        except Exception as e:
            logger.error("Failed to persist feature flag update to disk: %s", e)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to persist feature flag update: {e}",
            )

    audit_logger = logging.getLogger("audit")
    safe_key = re.sub(r"[\x00-\x1f\x7f]", "", str(key))[:64]
    audit_logger.info(  # NOSONAR pythonsecurity:S5145: sanitized flag key, validated against flags
        "feature_flag_toggled flag=%s old=%s new=%s",
        safe_key,
        old_value,
        flags[key]["enabled"],
    )

    env = _get_current_env()
    item = _format_flag_item(key, flags[key], env)
    item_data = dict(item)
    item_data["previous_enabled"] = old_value
    item_data["env"] = env
    return JSONResponse(
        content={
            "success": True,
            **item,
            "data": item_data,
            "trace_id": trace_id,
        }
    )

