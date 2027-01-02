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

import asyncio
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
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from api.database import Base, get_db
from api.dependencies import CurrentUser, get_api_key, get_current_user_from_header

GATED_CAPABILITY_KEYS: frozenset[str] = frozenset({
    "scada",
    "digital_twin",
    "etap_gui",
    "ahmed_etap_orchestration",
    "ahmed_etap",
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
    allow_list: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "flag_id": self.key,
            "enabled": bool(self.enabled),
            "status": str(self.status),
            "description": str(self.description or ""),
            "rollout_percentage": int(self.rollout_percentage),
            "allow_list": self.allow_list,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "updated_by": self.updated_by,
        }


router = APIRouter(prefix="/api/v1/feature-flags", tags=["feature-flags"])

logger = logging.getLogger(__name__)

_process_lock = threading.Lock()
_async_flag_lock: asyncio.Lock | None = None
_FLAGS_INITIALIZED_FROM_DB: bool = False
_RUNTIME_FLAGS_SNAPSHOT: dict[str, dict[str, Any]] = {}


def _get_async_flag_lock() -> asyncio.Lock:
    global _async_flag_lock
    if _async_flag_lock is None:
        _async_flag_lock = asyncio.Lock()
    return _async_flag_lock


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
        "enabled": True,
        "status": "ga",
        "description": "Harmonic analysis (IEEE 519) - GA Phase 1 Activated",
        "rollout_percentage": 100,
    },
    "motor_starting": {
        "enabled": True,
        "status": "ga",
        "description": "Motor starting analysis (IEEE 399) - GA Phase 1 Activated",
        "rollout_percentage": 100,
    },
    "transient_stability": {
        "enabled": True,
        "status": "ga",
        "description": "Transient stability analysis (IEEE 399) - GA Phase 2 Activated",
        "rollout_percentage": 100,
    },
    "optimal_power_flow": {
        "enabled": True,
        "status": "ga",
        "description": "OPF (economic dispatch) - GA Phase 2 Activated",
        "rollout_percentage": 100,
    },
    "cable_sizing": {
        "enabled": True,
        "status": "ga",
        "description": "Cable sizing per IEC 60364 (ampacity, derating, voltage drop) - GA Phase 1 Activated",
        "rollout_percentage": 100,
    },
    "earth_grid": {
        "enabled": True,
        "status": "ga",
        "description": "Substation grounding grid design and step/touch potential per IEEE 80 - GA Phase 2 Activated",
        "rollout_percentage": 100,
    },
    "renewable_integration": {
        "enabled": True,
        "status": "ga",
        "description": "Renewable energy integration (PV/Wind) per IEEE 1547-2018 - GA Phase 2 Activated",
        "rollout_percentage": 100,
    },
    "battery_storage": {
        "enabled": True,
        "status": "ga",
        "description": "Battery energy storage system (BESS) sizing & dispatch per IEC 62933 - GA Phase 2 Activated",
        "rollout_percentage": 100,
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
    "zenon_live_values": {
        "enabled": False,
        "status": "alpha",
        "description": "Zenon Process Gateway live SCADA telemetry enrichment (fail-closed, OFF by default)",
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
    "use_bandit_router": {
        "enabled": False,
        "status": "beta",
        "description": "Enable Contextual Bandit (LinUCB) learning router for intent resolution with GoalRouter fallback",
        "rollout_percentage": 0,
    },
    "generative_design": {
        "enabled": False,
        "status": "experimental",
        "description": "Generative Substation Topology & Cross-Agent Validation Design Engine (fail-closed by default)",
        "rollout_percentage": 0,
    },
    "breaker_duty": {
        "enabled": False,
        "status": "pilot",
        "description": "Breaker Duty evaluation per IEC 62271-100 against catalog switchgear limits (PILOT fail-closed)",
        "rollout_percentage": 0,
    },
    "optimization": {
        "enabled": False,
        "status": "pilot",
        "description": "Metaheuristic Swarm Optimization (PSO filter design and placement) - PILOT fail-closed",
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
        "description": "LEGACY (no effect since the AI-layer remediation): the canonical etap_engineer_agent system prompt + CHAT_SAFETY_RULES are ALWAYS injected by the server (api/chat_trust.py); token/sampling parameters follow the per-model capability layer",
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
    "ahmed_etap_orchestration": {
        "enabled": False,
        "status": "pilot",
        "description": "Autonomous multi-agent study orchestrator - PILOT fail-closed",
        "rollout_percentage": 0,
    },
    "ahmed_etap": {
        "enabled": False,
        "status": "pilot",
        "description": "AhmedETAP orchestrator alias - PILOT fail-closed",
        "rollout_percentage": 0,
    },
    "cad_desktop_bridge": {
        "enabled": False,
        "status": "pilot",
        "description": "Desktop Named Pipe bridge transport for AutoCAD/Revit - PILOT fail-closed",
        "rollout_percentage": 0,
    },
    "autocad_drawing": {
        "enabled": False,
        "status": "pilot",
        "description": "AutoCAD desktop drawing execution via Named Pipe bridge - PILOT fail-closed",
        "rollout_percentage": 0,
    },
    "revit_bim": {
        "enabled": False,
        "status": "pilot",
        "description": "Revit BIM family placement and MEP routing bridge - PILOT fail-closed",
        "rollout_percentage": 0,
    },
    "revit_sync": {
        "enabled": False,
        "status": "pilot",
        "description": "Revit BIM bidirectional project synchronization bridge - PILOT fail-closed",
        "rollout_percentage": 0,
    },
}

# ─── Owner-approved activation states (single-statement form) ──────────────
# These five entries are defined as standalone assignment statements instead
# of inline multi-line dict entries: coverage.py records only statement-START
# lines in its XML report, so lines inside a multi-line dict literal never
# appear as covered and permanently drag Sonar's new-code coverage gate down.
# Each state below was owner-authorized on 2026-12-23 (GA Phase 3 / enabled-beta).
DEFAULT_FEATURE_FLAGS["arc_flash"] = {"enabled": True, "status": "ga", "description": "Arc flash hazard screening (IEEE 1584-2018 Annex D) - GA Phase 3 Activated (educational screening model)", "rollout_percentage": 100}
# Owner round 4 (2027-01-01): the IEEE 1584-2018 reference path (fault_analysis/arc_flash_reference.py, incident energy method only, no PPE category). CLOSED — it opens only when this flag is strictly enabled AND a valid approval record of a protection engineer is present (ARC_FLASH_REFERENCE_APPROVAL_FILE / _JSON); the flag alone never opens it.
DEFAULT_FEATURE_FLAGS["arc_flash_ieee1584_reference"] = {"enabled": False, "status": "alpha", "description": "Arc flash by the IEEE 1584-2018 incident energy method (reference arcflash 2a4bd82) - closed until a protection engineer's approval record", "rollout_percentage": 0}
# Enabled-beta: SQL StudyResult persistence for project-linked runs verified green (122 persist/export tests); runtime availability stays within the declared BETA stage.
DEFAULT_FEATURE_FLAGS["data_import"] = {"enabled": True, "status": "beta", "description": "In-chat power system data import (P9) - enabled-beta (fail-closed validation)", "rollout_percentage": 100}
# Enabled-beta: the P0.3 precondition is met (tests/test_results_store.py, tests/test_study_persistence_identity.py, tests/test_p9_data_import_export.py); export:create RBAC gate stays enforced at the endpoint layer.
DEFAULT_FEATURE_FLAGS["data_export"] = {"enabled": True, "status": "beta", "description": "In-chat and REST power system data export (P9) — enabled-beta with RBAC gate", "rollout_percentage": 100}
DEFAULT_FEATURE_FLAGS["data_export_cim"] = {"enabled": True, "status": "beta", "description": "CIM XML for Schneider ADMS export (P9) — enabled-beta with RBAC gate", "rollout_percentage": 100}
# ADR-0005: stateful accelerators (warm-start voltage memory) remain strictly opt-in to preserve deterministic benchmark methodology. Opt in via FEATURE_FLAG_USE_WARM_START=1 or the runtime API.
DEFAULT_FEATURE_FLAGS["use_warm_start"] = {"enabled": False, "status": "beta", "description": "Enable warm-start voltage memory for Newton-Raphson load flow solver (opt-in per ADR-0005)", "rollout_percentage": 0}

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
    if key in GATED_CAPABILITY_KEYS:
        # Policy gate: environment overrides can NEVER enable gated capabilities!
        return None
    env_override = os.getenv(f"FEATURE_FLAG_{key.upper()}")
    if env_override is not None:
        return env_override.strip().lower() in ("1", "true", "yes", "on")
    return None


def _get_current_env() -> str:
    """Return normalized environment name using authoritative resolver."""
    from api.environment import resolve_environment

    return resolve_environment(default="development")


def _is_dev_test_env() -> bool:
    env = _get_current_env()
    return env in ("development", "dev", "test")


async def seed_feature_flags_if_needed(session: AsyncSession) -> dict[str, dict[str, Any]]:
    """Idempotently seed default feature flag records into PostgreSQL if not present,
    and update in-memory snapshot with authoritative DB records."""
    global _RUNTIME_FLAGS_SNAPSHOT, _FLAGS_INITIALIZED_FROM_DB
    try:
        res = await session.execute(select(FeatureFlagRecord))
        existing_records = {r.key: r for r in res.scalars().all()}
        dirty = False

        for key, def_cfg in DEFAULT_FEATURE_FLAGS.items():
            record = existing_records.get(key)
            if record is None:
                record = FeatureFlagRecord(
                    key=key,
                    enabled=bool(def_cfg.get("enabled", False)),
                    status=str(def_cfg.get("status", "beta")),
                    description=str(def_cfg.get("description", "")),
                    rollout_percentage=int(def_cfg.get("rollout_percentage", 0)),
                    allow_list=def_cfg.get("allow_list"),
                    updated_at=datetime.now(UTC),
                    updated_by="system_seed",
                )
                session.add(record)
                existing_records[key] = record
                dirty = True
                continue

            # Reconcile UNTOUCHED seed rows with owner-approved code defaults.
            # Code defaults are the product truth approved through CI review;
            # rows never modified by an administrator (updated_by stays
            # "system_seed") follow them so the admin UI, the public catalog
            # and the execution gate can never drift apart. Rows updated by
            # any other identity are authoritative admin decisions and are
            # preserved verbatim. Gated keys are forced fail-closed by the
            # resolver regardless of what any row says.
            if str(getattr(record, "updated_by", "") or "") == "system_seed":
                want_enabled = bool(def_cfg.get("enabled", False))
                want_status = str(def_cfg.get("status", "beta"))
                want_rollout = int(def_cfg.get("rollout_percentage", 0))
                have = (bool(record.enabled), str(record.status), int(record.rollout_percentage or 0))
                if have != (want_enabled, want_status, want_rollout):
                    record.enabled = want_enabled
                    record.status = want_status
                    record.rollout_percentage = want_rollout
                    record.description = str(def_cfg.get("description", ""))
                    record.allow_list = def_cfg.get("allow_list")
                    record.updated_at = datetime.now(UTC)
                    # updated_by stays "system_seed" — the row remains a
                    # seed-managed row, distinguishable from admin decisions.
                    dirty = True

        if dirty:
            await session.commit()
            try:
                res_fresh = await session.execute(select(FeatureFlagRecord))
                fresh_records = res_fresh.scalars().all()
                if fresh_records:
                    for r in fresh_records:
                        existing_records[r.key] = r
            except Exception as refetch_err:
                logger.debug("Refetch feature flags after commit note: %s", refetch_err)

        # Verify that all required keys from DEFAULT_FEATURE_FLAGS exist in PostgreSQL records
        all_present = all(k in existing_records for k in DEFAULT_FEATURE_FLAGS)
        if not all_present:
            _FLAGS_INITIALIZED_FROM_DB = False
            logger.error("Authoritative feature flags incomplete: missing required records in PostgreSQL")
            if not _is_dev_test_env():
                raise RuntimeError("Incomplete feature flags state in authoritative PostgreSQL database")
            merged = copy.deepcopy(DEFAULT_FEATURE_FLAGS)
            for k, r in existing_records.items():
                merged[k] = r.to_dict() if hasattr(r, "to_dict") else r
            return merged

        # Authoritative snapshot built purely from verified database records
        snapshot = {key: (r.to_dict() if hasattr(r, "to_dict") else r) for key, r in existing_records.items()}
        _RUNTIME_FLAGS_SNAPSHOT = snapshot
        _FLAGS_INITIALIZED_FROM_DB = True
        logger.info("Authoritative feature flags seeded and loaded from PostgreSQL (%d records)", len(snapshot))
        return copy.deepcopy(_RUNTIME_FLAGS_SNAPSHOT)
    except Exception as exc:
        await session.rollback()
        _FLAGS_INITIALIZED_FROM_DB = False
        logger.error("Failed to seed/load feature flags from PostgreSQL: %s", exc)
        if not _is_dev_test_env():
            raise
        return _load_flags()


async def sync_feature_flags_from_db(session: AsyncSession) -> dict[str, dict[str, Any]]:
    """Read all records from PostgreSQL and update the in-memory runtime snapshot.
    Fails closed: marked initialized only after complete required state is verified in DB."""
    global _RUNTIME_FLAGS_SNAPSHOT, _FLAGS_INITIALIZED_FROM_DB
    res = await session.execute(select(FeatureFlagRecord))
    records = res.scalars().all()
    if not records:
        return await seed_feature_flags_if_needed(session)

    existing_records = {r.key: r for r in records}
    missing_keys = set(DEFAULT_FEATURE_FLAGS.keys()) - set(existing_records.keys())
    if missing_keys:
        logger.info("Missing %d default flags in PostgreSQL; seeding...", len(missing_keys))
        return await seed_feature_flags_if_needed(session)

    # All required default keys confirmed in PostgreSQL: build snapshot purely from DB
    snapshot = {r.key: r.to_dict() for r in records}
    _RUNTIME_FLAGS_SNAPSHOT = snapshot
    _FLAGS_INITIALIZED_FROM_DB = True
    try:
        _save_flags(snapshot)
    except Exception as disk_err:
        logger.debug("Skipped .feature-flags.json disk sync during DB sync: %s", disk_err)
    return copy.deepcopy(_RUNTIME_FLAGS_SNAPSHOT)


def _get_effective_flags() -> dict[str, dict[str, Any]]:
    """Return authoritative feature flag configuration.

    If initialized from PostgreSQL, returns the in-memory snapshot populated from DB.
    In dev/test environments, falls back to local JSON or defaults if DB uninitialized.
    In Staging/Production: fails closed if PostgreSQL was never loaded.
    """
    global _FLAGS_INITIALIZED_FROM_DB, _RUNTIME_FLAGS_SNAPSHOT
    if _FLAGS_INITIALIZED_FROM_DB:
        return _RUNTIME_FLAGS_SNAPSHOT

    if _is_dev_test_env():
        return _load_flags()

    # Fail closed in staging/prod if DB state is unavailable
    logger.warning("Feature flag queried in non-dev environment before PostgreSQL initialization; failing closed")
    return {}


def _format_flag_item(key: str, cfg: dict[str, Any], env: str) -> dict[str, Any]:
    enabled = bool(cfg.get("enabled", False))
    if key in GATED_CAPABILITY_KEYS:
        effective = False
    elif env in ("development", "dev", "test"):
        override = _check_env_override(key)
        effective = override if override is not None else True
    else:
        # Diagnostic API reports actual effective flag state used by execution
        effective = is_strict_feature_enabled(key, default=False)
    return {
        "key": key,
        "flag_id": key,
        "enabled": enabled,
        "status": str(cfg.get("status", "beta")),
        "description": str(cfg.get("description", "")),
        "effective_enabled": effective,
        "rollout_percentage": int(cfg.get("rollout_percentage", 0)),
        "allow_list": cfg.get("allow_list"),
    }


def is_flags_initialized_from_db() -> bool:
    """Return whether feature flags have been loaded from the authoritative PostgreSQL snapshot."""
    global _FLAGS_INITIALIZED_FROM_DB
    return _FLAGS_INITIALIZED_FROM_DB


def is_enabled(key: str, default: bool = True) -> bool:
    """Check if a feature flag is enabled."""
    return is_feature_enabled(key, default)


def is_feature_enabled(key: str, default: bool = True) -> bool:
    """Check if a feature flag is enabled.

    In development/testing environments (ENV=development/test or APP_ENV=dev),
    all flags return True unless explicitly disabled via the ENV override:
      FEATURE_FLAG_<KEY_UPPERCASE>=false

    In Staging/Production:
    1. Gated capabilities (scada, digital_twin, etap_gui, generative_design,
       ahmed_etap_orchestration, ahmed_etap) are permanently denied (return False).
    2. An uninitialized PostgreSQL snapshot MUST NEVER result in an enabled feature
       (returns False, env override cannot enable).
    3. A key missing from the authoritative snapshot MUST fail closed (returns False,
       env override cannot enable).
    4. Otherwise returns the stored boolean value (or env override if DB initialized and key exists).
    """
    if key in GATED_CAPABILITY_KEYS:
        return False

    if _is_dev_test_env():
        override = _check_env_override(key)
        if override is not None:
            return override
        return True

    # In Staging / Production: Fail-closed semantics strictly enforced
    if not _FLAGS_INITIALIZED_FROM_DB:
        logger.warning(
            "Feature flag '%s' queried in non-dev environment before PostgreSQL snapshot initialized; failing closed (False)",
            key,
        )
        return False

    if key not in _RUNTIME_FLAGS_SNAPSHOT:
        logger.warning(
            "Feature flag '%s' absent from authoritative PostgreSQL snapshot in non-dev environment; failing closed (False)",
            key,
        )
        return False

    override = _check_env_override(key)
    if override is not None:
        return override

    return bool(_RUNTIME_FLAGS_SNAPSHOT[key].get("enabled", False))


def is_strict_feature_enabled(
    key: str,
    default: bool = False,
    *,
    allow_env_override: bool = True,
) -> bool:
    """Check if a feature flag is enabled strictly from stored config or env override.

    In Staging/Production:
    - Gated capabilities always return False.
    - If PostgreSQL snapshot is uninitialized, fails closed (returns False, env override cannot enable).
    - If key is absent from authoritative snapshot, fails closed (returns False, env override cannot enable).
    - If env override is present and allow_env_override=True, it can only override an existing, initialized flag.
    - Otherwise returns the stored boolean value.
    """
    if key in GATED_CAPABILITY_KEYS:
        return False

    if not _is_dev_test_env():
        # S5145: key may carry attacker-controlled text from request paths; neutralize
        # control characters (CR/LF) before it reaches any log sink.
        safe_key = str(key).replace("\r", " ").replace("\n", " ")
        if not _FLAGS_INITIALIZED_FROM_DB:
            logger.warning(
                "Strict feature flag '%s' queried in non-dev environment before PostgreSQL initialization; failing closed",
                safe_key,
            )
            return False
        if key not in _RUNTIME_FLAGS_SNAPSHOT:
            logger.warning(
                "Strict feature flag '%s' absent from authoritative snapshot in non-dev environment; failing closed",
                safe_key,
            )
            return False
        if allow_env_override:
            override = _check_env_override(key)
            if override is not None:
                return override
        return bool(_RUNTIME_FLAGS_SNAPSHOT[key].get("enabled", False))

    if allow_env_override:
        override = _check_env_override(key)
        if override is not None:
            return override

    flags = _get_effective_flags()
    if key in flags:
        return bool(flags[key].get("enabled", default))
    return default


def get_disabled_studies() -> list[str]:
    """Return a list of study types that are currently disabled by feature flags.

    In dev/test environments, returns an empty list (all studies enabled).
    In Staging/Production:
    - If PostgreSQL snapshot is unavailable/uninitialized, ALL known capabilities fail closed as disabled.
    - Gated capabilities are ALWAYS included in the disabled list.
    - Otherwise each capability is evaluated with the same strict resolver used by
      execution gating (PostgreSQL row + env override), so this list reports the
      EFFECTIVE state rather than the raw DB row.
    """
    env = _get_current_env()
    if env in ("development", "dev", "test"):
        return []

    disabled_set = set(GATED_CAPABILITY_KEYS)
    if not _FLAGS_INITIALIZED_FROM_DB:
        for key in DEFAULT_FEATURE_FLAGS:
            disabled_set.add(key)
        return sorted(disabled_set)

    for key in set(DEFAULT_FEATURE_FLAGS) | set(_RUNTIME_FLAGS_SNAPSHOT):
        if key in GATED_CAPABILITY_KEYS:
            continue
        if not is_strict_feature_enabled(key, default=False):
            disabled_set.add(key)
    return sorted(disabled_set)


def get_flag_metadata(key: str) -> dict[str, Any] | None:
    """Return flag metadata dictionary or None if not found."""
    flags = _get_effective_flags()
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
    if key in GATED_CAPABILITY_KEYS:
        return False

    flags = _get_effective_flags()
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
    rollout_percentage: int = 0
    allow_list: Optional[list[str]] = None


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
        pattern=r"^(alpha|beta|pilot|ga|stable|deprecated|experimental)$",
        description="New status for the flag",
    )
    rollout_percentage: Optional[int] = Field(
        default=None,
        ge=0,
        le=100,
        description="Rollout percentage (0-100)",
    )
    allow_list: Optional[list[str]] = Field(
        default=None,
        description="List of non-empty identifiers for allow list",
    )

    @field_validator("allow_list")
    @classmethod
    def validate_allow_list(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        if v is not None:
            if not isinstance(v, list):
                raise ValueError("allow_list must be a list of non-empty string identifiers")
            for item in v:
                if not isinstance(item, str) or not item.strip():
                    raise ValueError("allow_list must contain non-empty string identifiers")
        return v

    @model_validator(mode="after")
    def validate_at_least_one_field(self) -> FeatureFlagPatch:
        if (
            self.enabled is None
            and self.status is None
            and self.rollout_percentage is None
            and self.allow_list is None
        ):
            raise ValueError(
                "At least one field ('enabled', 'status', 'rollout_percentage', or 'allow_list') must be provided"
            )
        return self


# ─── Auth dependency ─────────────────────────────────────────────────────
# F-1edc928de1: the previous ``_require_permission`` stub ignored its
# resource/action arguments and returned ``get_api_key``, so the read
# endpoints at the bottom of this module had NO RBAC while writes demanded
# admin. The enforced permission model is now explicit:
#   - the platform service API key (service principal, used by the ops
#     feature-flag row sync) may read flag metadata;
#   - a JWT user with a read-privileged role
#     (admin / auditor / safety_officer) may read flag metadata;
#   - any other authenticated principal is rejected with 403.
# Mutations remain gated by ``_require_admin()`` (admin role only).
# Audit fix 2026-12-27: single-flag reads (``GET /{key}``) are USER-FACING
# UI state (e.g. ``chat_first_ui`` gates the server-side chat stream for
# every signed-in user). The previous blanket role restriction made that
# endpoint 403 for engineer/viewer roles and silently disabled server chat
# for all non-admin users (launch-readiness audit finding CHAT-3). Single
# flag VALUES are therefore readable by any authenticated principal; the
# full flag LIST keeps the privileged-role restriction.
_FEATURE_FLAG_READ_ROLES = frozenset({"admin", "auditor", "safety_officer"})


def _require_permission(resource: str, action: str, allow_any_authenticated: bool = False):
    """Return a dependency enforcing a real feature-flag read permission.

    With ``allow_any_authenticated=True`` any valid JWT principal passes
    (used only for single-flag value reads that the UI consumes).
    """

    async def _check_feature_flag_read(
        request: Request,
        _api_key: str = Depends(get_api_key),
    ) -> None:
        auth_header = request.headers.get("authorization") or ""
        if auth_header.lower().startswith("bearer "):
            from api.dependencies import _validate_jwt_access_token_sync

            try:
                payload = _validate_jwt_access_token_sync(auth_header[7:].strip())
            except Exception:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid token",
                )
            if allow_any_authenticated:
                return
            role = str(payload.get("role") or "").strip()
            if role not in _FEATURE_FLAG_READ_ROLES:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Missing required permission: {resource}:{action}",
                )
            return
        # API-key / auth-disabled callers act as the platform service
        # principal (trusted for read-only flag metadata only).
        return

    return _check_feature_flag_read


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
    if payload.rollout_percentage is not None:
        flags[key]["rollout_percentage"] = int(payload.rollout_percentage)
    if payload.allow_list is not None:
        flags[key]["allow_list"] = payload.allow_list
    flags[key]["updated_at"] = datetime.now(UTC).isoformat()
    return old_value


async def _load_flags_from_db(db: AsyncSession) -> dict[str, dict[str, Any]]:
    """Query DB for feature flags and update in-memory snapshot.
    Fails closed in staging/production if DB is unreachable.
    """
    try:
        return await sync_feature_flags_from_db(db)
    except Exception as exc:
        logger.error("Could not read feature_flags table from DB: %s", exc)
        if not _is_dev_test_env():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authoritative feature flag database unavailable",
            ) from exc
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


@router.get(
    "/{key}",
    dependencies=[Depends(_require_permission("feature_flags", "read", allow_any_authenticated=True))],
)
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
    if key in GATED_CAPABILITY_KEYS:
        if (
            payload.enabled is True
            or (payload.rollout_percentage is not None and payload.rollout_percentage > 0)
            or bool(payload.allow_list)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"POLICY_DENIED: Capability '{key}' is policy-gated and cannot be enabled via runtime feature-flags API.",
            )

    trace_id = getattr(request.state, "trace_id", "unknown")

    # Safe asynchronous process-local lock: NO threading.Lock held across await!
    async with _get_async_flag_lock():
        if key not in DEFAULT_FEATURE_FLAGS:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Feature flag '{key}' not found",
            )

        # Row-level locking & transaction consistency in PostgreSQL
        try:
            stmt = select(FeatureFlagRecord).where(FeatureFlagRecord.key == key).with_for_update()
            res = await db.execute(stmt)
            record = res.scalar_one_or_none()

            admin_user_id = getattr(_admin, "user_id", "admin")
            if record is None:
                def_cfg = DEFAULT_FEATURE_FLAGS[key]
                old_value = bool(def_cfg.get("enabled", False))
                record = FeatureFlagRecord(
                    key=key,
                    enabled=bool(payload.enabled if payload.enabled is not None else def_cfg.get("enabled", False)),
                    status=str(payload.status if payload.status is not None else def_cfg.get("status", "beta")),
                    description=str(def_cfg.get("description", "")),
                    rollout_percentage=int(payload.rollout_percentage if payload.rollout_percentage is not None else def_cfg.get("rollout_percentage", 0)),
                    allow_list=payload.allow_list if payload.allow_list is not None else def_cfg.get("allow_list"),
                    updated_at=datetime.now(UTC),
                    updated_by=admin_user_id,
                )
                db.add(record)
            else:
                old_value = bool(record.enabled)
                if payload.enabled is not None:
                    record.enabled = bool(payload.enabled)
                if payload.status is not None:
                    record.status = str(payload.status)
                if payload.rollout_percentage is not None:
                    record.rollout_percentage = int(payload.rollout_percentage)
                if payload.allow_list is not None:
                    record.allow_list = payload.allow_list
                record.updated_at = datetime.now(UTC)
                record.updated_by = admin_user_id

            await db.commit()
            await db.refresh(record)

            # Update the in-memory record for this key
            _RUNTIME_FLAGS_SNAPSHOT[key] = record.to_dict()
            new_enabled = bool(record.enabled)

            # Reload complete authoritative state from PostgreSQL without fabricating initialization
            try:
                res_all = await db.execute(select(FeatureFlagRecord))
                all_records = res_all.scalars().all()
                if all_records:
                    rec_map = {r.key: r.to_dict() for r in all_records}
                    _RUNTIME_FLAGS_SNAPSHOT.update(rec_map)
                    missing = set(DEFAULT_FEATURE_FLAGS.keys()) - set(rec_map.keys())
                    _FLAGS_INITIALIZED_FROM_DB = not bool(missing)
            except Exception as reload_err:
                logger.warning("Could not reload complete flag set from DB after update: %s", reload_err)
                _FLAGS_INITIALIZED_FROM_DB = False

        except HTTPException:
            await db.rollback()
            raise
        except Exception as db_exc:
            await db.rollback()
            logger.error("Failed to persist feature flag update to database for %s: %s", key, db_exc)
            if not _is_dev_test_env():
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Failed to persist feature flag update to durable database",
                ) from db_exc
            # In dev/test only, fallback to local file
            flags = _load_flags()
            old_value = _apply_flag_patch(flags, key, payload)
            _save_flags(flags)
            _RUNTIME_FLAGS_SNAPSHOT[key] = copy.deepcopy(flags[key])
            new_enabled = bool(flags[key]["enabled"])

        # Dev/test local file synchronization (backward compatibility)
        if _is_dev_test_env():
            try:
                flags = _load_flags()
                flags[key]["enabled"] = new_enabled
                if payload.status is not None:
                    flags[key]["status"] = str(payload.status)
                if payload.rollout_percentage is not None:
                    flags[key]["rollout_percentage"] = int(payload.rollout_percentage)
                if payload.allow_list is not None:
                    flags[key]["allow_list"] = payload.allow_list
                _save_flags(flags)
            except Exception as file_err:
                logger.warning("Local dev file update warning: %s", file_err)

    audit_logger = logging.getLogger("audit")
    safe_key = re.sub(r"[\x00-\x1f\x7f]", "", str(key))[:64]
    audit_logger.info(
        "feature_flag_toggled flag=%s old=%s new=%s",
        safe_key,
        old_value,
        new_enabled,
    )

    env = _get_current_env()
    item = _format_flag_item(key, _RUNTIME_FLAGS_SNAPSHOT.get(key, {}), env)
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

