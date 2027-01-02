"""
services/execution_orchestrator.py — Canonical Execution Orchestrator (Phase 6).

Promoted to the single production engineering execution gateway.
Coordinates governance, identity, validation, idempotency, routing,
risk assessment, and audit provenance across all execution models.

Does NOT contain engineering algorithms:
Governs execution and delegates to specialized executors.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Tuple

from core.exceptions import SpecializedExecutionUnavailableError
from engine.capability_registry import (
    CapabilityDefinition,
    CapabilityRegistry,
    ExecutorKind,
    LifecycleStatus,
    get_capability_registry,
)
from services.execution_request import (
    CanonicalExecutionResult,
    ExecutionRequest,
    IEngineeringExecutor,
)

UTC = timezone.utc  # noqa: UP017
logger = logging.getLogger("engineering_service.orchestrator")


# ─────────────────────────────────────────────────────────────────────────────
# State Store Abstraction (Phase 11: Multi-Replica Ready)
# ─────────────────────────────────────────────────────────────────────────────

from abc import ABC, abstractmethod


class CentralizedStateUnavailableError(RuntimeError):
    """Raised when centralized state is required in multi-replica topology but unavailable."""

    pass


class IExecutionStateStore(ABC):
    """Abstract interface for canonical execution state storage."""

    @abstractmethod
    def get_idempotency(self, key: str) -> Optional[Tuple[CanonicalExecutionResult, float]]:
        """Retrieve idempotent replay result and timestamp if present."""
        ...

    @abstractmethod
    def set_idempotency(self, key: str, result: CanonicalExecutionResult, timestamp: float) -> None:
        """Store idempotent result with timestamp."""
        ...

    @abstractmethod
    def get_result(self, execution_id: str) -> Optional[CanonicalExecutionResult]:
        """Retrieve stored canonical execution result."""
        ...

    @abstractmethod
    def set_result(self, execution_id: str, result: CanonicalExecutionResult) -> None:
        """Store canonical execution result."""
        ...

    @abstractmethod
    def reset(self) -> None:
        """Clear all stored state."""
        ...


class InMemoryExecutionStateStore(IExecutionStateStore):
    """Bounded, self-pruning in-memory store for single-replica environments."""

    def __init__(self, max_entries: int = 4096) -> None:
        self._max_entries = max_entries
        self.idempotency: dict[str, Tuple[CanonicalExecutionResult, float]] = {}
        self.results: dict[str, CanonicalExecutionResult] = {}

    def get_idempotency(self, key: str) -> Optional[Tuple[CanonicalExecutionResult, float]]:
        return self.idempotency.get(key)

    def set_idempotency(self, key: str, result: CanonicalExecutionResult, timestamp: float) -> None:
        if len(self.idempotency) >= self._max_entries:
            # Self-prune oldest 10%
            keys = list(self.idempotency.keys())[: self._max_entries // 10]
            for k in keys:
                self.idempotency.pop(k, None)
        self.idempotency[key] = (result, timestamp)

    def get_result(self, execution_id: str) -> Optional[CanonicalExecutionResult]:
        return self.results.get(execution_id)

    def set_result(self, execution_id: str, result: CanonicalExecutionResult) -> None:
        if len(self.results) >= self._max_entries:
            keys = list(self.results.keys())[: self._max_entries // 10]
            for k in keys:
                self.results.pop(k, None)
        self.results[execution_id] = result

    def reset(self) -> None:
        self.idempotency.clear()
        self.results.clear()


class RedisExecutionStateStore(IExecutionStateStore):
    """Distributed, Redis-backed state store for multi-replica cluster deployments (Gap 8).

    Ensures that idempotency keys, execution states, and canonical results
    are synchronized across distributed worker replicas. In multi-replica
    topology, fails closed if Redis is unavailable.
    """

    def __init__(
        self,
        fallback_store: Optional[IExecutionStateStore] = None,
        ttl_seconds: int = 86400,
        strict_distributed: bool = False,
    ) -> None:
        self._fallback = fallback_store or InMemoryExecutionStateStore()
        self._ttl_seconds = ttl_seconds
        topo = os.getenv("DEPLOYMENT_TOPOLOGY", "").lower()
        self._strict_distributed = strict_distributed or (
            topo in ("multi_replica", "cluster", "distributed")
        )

    def _sync_get_redis(self) -> Any:
        try:
            import redis

            url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
            client = redis.from_url(url, decode_responses=True)
            if self._strict_distributed:
                client.ping()
            return client
        except Exception as exc:
            if self._strict_distributed:
                raise CentralizedStateUnavailableError(
                    f"Centralized Redis state store is unavailable in multi-replica deployment: {exc}"
                ) from exc
            return None

    def get_idempotency(self, key: str) -> Optional[Tuple[CanonicalExecutionResult, float]]:
        r = self._sync_get_redis()
        if r is not None:
            try:
                raw = r.get(f"etap:idemp:{key}")
                if raw:
                    payload = json.loads(raw)
                    res = CanonicalExecutionResult.model_validate(payload["result"])
                    return (res, float(payload["timestamp"]))
                return None
            except CentralizedStateUnavailableError:
                raise
            except Exception as e:
                if self._strict_distributed:
                    raise CentralizedStateUnavailableError(
                        f"Redis get_idempotency failed in multi-replica deployment: {e}"
                    ) from e
                logger.debug("Redis get_idempotency error: %s (using fallback)", e)
        if self._strict_distributed:
            raise CentralizedStateUnavailableError(
                "Centralized Redis state store is mandatory in multi-replica topology (fail-closed)"
            )
        return self._fallback.get_idempotency(key)

    def set_idempotency(self, key: str, result: CanonicalExecutionResult, timestamp: float) -> None:
        r = self._sync_get_redis()
        if r is not None:
            try:
                payload = {
                    "result": result.model_dump(),
                    "timestamp": timestamp,
                }
                r.set(f"etap:idemp:{key}", json.dumps(payload, default=str), ex=self._ttl_seconds)
                return
            except CentralizedStateUnavailableError:
                raise
            except Exception as e:
                if self._strict_distributed:
                    raise CentralizedStateUnavailableError(
                        f"Redis set_idempotency failed in multi-replica deployment: {e}"
                    ) from e
                logger.debug("Redis set_idempotency error: %s", e)
        if self._strict_distributed:
            raise CentralizedStateUnavailableError(
                "Centralized Redis state store is mandatory in multi-replica topology (fail-closed)"
            )
        self._fallback.set_idempotency(key, result, timestamp)

    def get_result(self, execution_id: str) -> Optional[CanonicalExecutionResult]:
        r = self._sync_get_redis()
        if r is not None:
            try:
                raw = r.get(f"etap:res:{execution_id}")
                if raw:
                    return CanonicalExecutionResult.model_validate(json.loads(raw))
                return None
            except CentralizedStateUnavailableError:
                raise
            except Exception as e:
                if self._strict_distributed:
                    raise CentralizedStateUnavailableError(
                        f"Redis get_result failed in multi-replica deployment: {e}"
                    ) from e
                logger.debug("Redis get_result error: %s (using fallback)", e)
        if self._strict_distributed:
            raise CentralizedStateUnavailableError(
                "Centralized Redis state store is mandatory in multi-replica topology (fail-closed)"
            )
        return self._fallback.get_result(execution_id)

    def set_result(self, execution_id: str, result: CanonicalExecutionResult) -> None:
        r = self._sync_get_redis()
        if r is not None:
            try:
                r.set(
                    f"etap:res:{execution_id}",
                    json.dumps(result.model_dump(), default=str),
                    ex=self._ttl_seconds,
                )
                return
            except CentralizedStateUnavailableError:
                raise
            except Exception as e:
                if self._strict_distributed:
                    raise CentralizedStateUnavailableError(
                        f"Redis set_result failed in multi-replica deployment: {e}"
                    ) from e
                logger.debug("Redis set_result error: %s", e)
        if self._strict_distributed:
            raise CentralizedStateUnavailableError(
                "Centralized Redis state store is mandatory in multi-replica topology (fail-closed)"
            )
        self._fallback.set_result(execution_id, result)

    def reset(self) -> None:
        self._fallback.reset()


_GLOBAL_EXECUTION_STATE_STORE: IExecutionStateStore = InMemoryExecutionStateStore()


def get_execution_state_store() -> IExecutionStateStore:
    """Return active canonical execution state store.

    Automatically provides RedisExecutionStateStore when running in
    multi-replica mode (DEPLOYMENT_TOPOLOGY in cluster/multi_replica)
    or when explicit centralized state is configured.
    """
    global _GLOBAL_EXECUTION_STATE_STORE
    topo = os.getenv("DEPLOYMENT_TOPOLOGY", "").lower()
    if topo in ("multi_replica", "cluster", "distributed"):
        if not isinstance(_GLOBAL_EXECUTION_STATE_STORE, RedisExecutionStateStore) or not getattr(
            _GLOBAL_EXECUTION_STATE_STORE, "_strict_distributed", False
        ):
            _GLOBAL_EXECUTION_STATE_STORE = RedisExecutionStateStore(
                fallback_store=None, strict_distributed=True
            )
    return _GLOBAL_EXECUTION_STATE_STORE


def set_execution_state_store(store: IExecutionStateStore) -> None:
    """Swap execution state store (e.g. for multi-replica Redis or Postgres backing)."""
    global _GLOBAL_EXECUTION_STATE_STORE
    _GLOBAL_EXECUTION_STATE_STORE = store


# ─────────────────────────────────────────────────────────────────────────────
# Canonical Validation & Server-Side Governance Helpers (Phase 5)
# ─────────────────────────────────────────────────────────────────────────────


def _validate_canonical_system(system_input: Any) -> None:
    """Validate model required fields, structure, and element references under strict canonical contract."""
    if system_input is None:
        return

    from core_model.specs import SystemSpec
    from core_model.system import System as DomainSystem

    if isinstance(system_input, SystemSpec):
        system_input.validate_references()
        return

    if isinstance(system_input, dict):
        spec = SystemSpec.model_validate(system_input)
        spec.validate_references()
        return

    if isinstance(system_input, DomainSystem):
        # 1. Base quantities check
        base_mva = getattr(system_input, "base_mva", None)
        if base_mva is None or not math.isfinite(float(base_mva)) or float(base_mva) <= 0.0:
            raise ValueError(f"Domain System model has invalid base_mva: {base_mva} (must be positive and finite)")
        base_kv = getattr(system_input, "base_kv", None)
        if base_kv is not None and (not math.isfinite(float(base_kv)) or float(base_kv) <= 0.0):
            raise ValueError(f"Domain System model has invalid base_kv: {base_kv} (must be positive and finite)")

        # 2. Buses collection check
        buses = getattr(system_input, "buses", None)
        if not isinstance(buses, dict):
            raise ValueError("Domain System model has invalid or non-dictionary buses collection")

        for key, bus in buses.items():
            if bus is None:
                raise ValueError(f"Domain System contains null bus object under key '{key}'")
            bus_id = getattr(bus, "bus_id", None)
            if bus_id is None:
                raise ValueError(f"Bus under key '{key}' is missing canonical 'bus_id'")
            if key != bus_id:
                raise ValueError(
                    f"Bus dictionary key '{key}' does not match canonical bus_id '{bus_id}'"
                )
            b_kv = getattr(bus, "base_kv", None)
            if b_kv is not None and (not math.isfinite(float(b_kv)) or float(b_kv) <= 0.0):
                raise ValueError(f"Bus '{bus_id}' has invalid base_kv: {b_kv} (must be positive and finite)")
            vm = getattr(bus, "vm_pu", None)
            if vm is not None and (not math.isfinite(float(vm)) or float(vm) < 0.0):
                raise ValueError(f"Bus '{bus_id}' has invalid vm_pu: {vm}")
            va = getattr(bus, "va_deg", None)
            if va is not None and not math.isfinite(float(va)):
                raise ValueError(f"Bus '{bus_id}' has nonfinite va_deg: {va}")

        known_bus_ids = set(buses.keys())

        # 3. Lines check
        lines = getattr(system_input, "lines", [])
        if not isinstance(lines, (list, tuple)):
            raise ValueError("Domain System lines collection must be a list or tuple")
        for line in lines:
            line_id = getattr(line, "line_id", None)
            from_bus = getattr(line, "from_bus", None)
            to_bus = getattr(line, "to_bus", None)
            if from_bus is None or to_bus is None:
                raise ValueError(f"Line '{line_id}' has null bus references: from_bus={from_bus}, to_bus={to_bus}")
            from_id = getattr(from_bus, "bus_id", None)
            to_id = getattr(to_bus, "bus_id", None)
            if from_id not in known_bus_ids or to_id not in known_bus_ids:
                raise ValueError(
                    f"Line '{line_id}' references unknown bus: from_bus={from_id}, to_bus={to_id}"
                )
            for param in ("r", "x", "b", "r_pos", "x_pos", "b_pos"):
                val = getattr(line, param, None)
                if val is not None and not math.isfinite(float(val)):
                    raise ValueError(f"Line '{line_id}' has nonfinite parameter {param}: {val}")
            for param in ("z1", "z2", "z0", "yshunt1", "yshunt2", "yshunt0"):
                val = getattr(line, param, None)
                if val is not None:
                    if isinstance(val, complex):
                        if not math.isfinite(val.real) or not math.isfinite(val.imag):
                            raise ValueError(f"Line '{line_id}' has nonfinite complex parameter {param}: {val}")
                    elif not math.isfinite(float(val)):
                        raise ValueError(f"Line '{line_id}' has nonfinite parameter {param}: {val}")

        # 4. Transformers check
        xfmrs = getattr(system_input, "transformers", [])
        if not isinstance(xfmrs, (list, tuple)):
            raise ValueError("Domain System transformers collection must be a list or tuple")
        for xf in xfmrs:
            xf_id = getattr(xf, "transformer_id", None)
            from_bus = getattr(xf, "from_bus", None)
            to_bus = getattr(xf, "to_bus", None)
            if from_bus is None or to_bus is None:
                raise ValueError(f"Transformer '{xf_id}' has null bus references: from_bus={from_bus}, to_bus={to_bus}")
            from_id = getattr(from_bus, "bus_id", None)
            to_id = getattr(to_bus, "bus_id", None)
            if from_id not in known_bus_ids or to_id not in known_bus_ids:
                raise ValueError(
                    f"Transformer '{xf_id}' references unknown bus: from_bus={from_id}, to_bus={to_id}"
                )
            for param in ("r", "x", "r_pos", "x_pos", "rating_mva", "s_rated"):
                val = getattr(xf, param, None)
                if val is not None and not math.isfinite(float(val)):
                    raise ValueError(f"Transformer '{xf_id}' has nonfinite parameter {param}: {val}")
            for param in ("z1", "z2", "z0", "yshunt1", "yshunt2", "yshunt0"):
                val = getattr(xf, param, None)
                if val is not None:
                    if isinstance(val, complex):
                        if not math.isfinite(val.real) or not math.isfinite(val.imag):
                            raise ValueError(f"Transformer '{xf_id}' has nonfinite complex parameter {param}: {val}")
                    elif not math.isfinite(float(val)):
                        raise ValueError(f"Transformer '{xf_id}' has nonfinite parameter {param}: {val}")

        # 5. Generators check
        gens = getattr(system_input, "generators", [])
        if not isinstance(gens, (list, tuple)):
            raise ValueError("Domain System generators collection must be a list or tuple")
        for gen in gens:
            gen_id = getattr(gen, "generator_id", None)
            bus = getattr(gen, "bus", None)
            if bus is None:
                raise ValueError(f"Generator '{gen_id}' has null bus reference")
            b_id = getattr(bus, "bus_id", None)
            if b_id not in known_bus_ids:
                raise ValueError(f"Generator '{gen_id}' references unknown bus: {b_id}")
            for param in ("p_mw", "q_mvar", "v_set_pu", "s_rated"):
                val = getattr(gen, param, None)
                if val is not None and not math.isfinite(float(val)):
                    raise ValueError(f"Generator '{gen_id}' has nonfinite parameter {param}: {val}")

        # 6. Loads check
        loads = getattr(system_input, "loads", [])
        if not isinstance(loads, (list, tuple)):
            raise ValueError("Domain System loads collection must be a list or tuple")
        for ld in loads:
            load_id = getattr(ld, "load_id", None)
            bus = getattr(ld, "bus", None)
            if bus is None:
                raise ValueError(f"Load '{load_id}' has null bus reference")
            b_id = getattr(bus, "bus_id", None)
            if b_id not in known_bus_ids:
                raise ValueError(f"Load '{load_id}' references unknown bus: {b_id}")
            for param in ("p_mw", "q_mvar"):
                val = getattr(ld, param, None)
                if val is not None and not math.isfinite(float(val)):
                    raise ValueError(f"Load '{load_id}' has nonfinite parameter {param}: {val}")
            val = getattr(ld, "load_power", None)
            if val is not None:
                if isinstance(val, complex):
                    if not math.isfinite(val.real) or not math.isfinite(val.imag):
                        raise ValueError(f"Load '{load_id}' has nonfinite load_power: {val}")
                elif not math.isfinite(float(val)):
                    raise ValueError(f"Load '{load_id}' has nonfinite load_power: {val}")

        return

    # Any other object, including fake objects with a 'buses' attribute or unvalidated mocks
    raise ValueError(
        f"Unsupported or unvalidated system model type: '{type(system_input).__name__}'. "
        "Only SystemSpec, validated dictionary, or core_model.system.System instances are permitted."
    )


def _validate_and_build_system(system_input: Any, executor: Any = None) -> Any:
    """Validate topology references and build executable power system model."""
    if system_input is None:
        return None

    _validate_canonical_system(system_input)

    from core_model.specs import SystemSpec
    from core_model.system import System as DomainSystem
    from services.study_executor import StudyExecutor

    exec_builder = executor if executor is not None else StudyExecutor(cache=None)

    if isinstance(system_input, SystemSpec):
        return exec_builder._build_system_from_spec(system_input)
    if isinstance(system_input, dict):
        spec = SystemSpec.model_validate(system_input)
        return exec_builder._build_system_from_spec(spec)
    if isinstance(system_input, DomainSystem):
        return system_input

    raise ValueError(f"Cannot build system from type '{type(system_input).__name__}'")


async def _verify_project_authority(
    project_id: str, tenant_id: str
) -> tuple[bool, str, str]:
    """X-c672663c0a: verify the payload's target project belongs to the tenant.

    When the referenced project exists as a platform Project row its tenant_id
    MUST match the executing request's tenant (403-equivalent refusal). A
    project_id without a platform Project row is a new ETAP-side target with
    no platform owner to isolate (the external system is gated separately by
    the tenant allowlist). Database failures fail closed.
    """
    try:
        from sqlalchemy import select

        from api.approvals import _norm_tenant
        from api.database import async_session
        from api.projects import Project

        async with async_session() as session:
            res = await session.execute(select(Project).where(Project.id == project_id))
            project = res.scalar_one_or_none()
        if project is None:
            return True, "", ""
        if _norm_tenant(getattr(project, "tenant_id", None)) != _norm_tenant(tenant_id):
            return (
                False,
                "CROSS_TENANT_PROJECT",
                f"Target project '{project_id}' belongs to another tenant; the approved "
                "action is not bound to the requester's project authority.",
            )
        return True, "", ""
    except Exception as exc:
        logger.error("Project authority check failed for '%s': %s", project_id, exc)
        return (
            False,
            "PROJECT_AUTHORITY_UNAVAILABLE",
            "Target project authority could not be verified; execution refused (fail-closed).",
        )


async def _verify_server_approval(
    request: ExecutionRequest, cap: CapabilityDefinition
) -> tuple[bool, str, str]:
    """Verify authoritative server-side approval record for maker-checker / dual-control capabilities."""
    cached = getattr(request, "_verified_approval_status", None)
    if cached is not None:
        return cached

    approval_ctx = request.approval_context or {}
    approval_id = (
        getattr(request, "approval_id", None)
        or (approval_ctx.get("approval_id") if isinstance(approval_ctx, dict) else None)
        or (approval_ctx.get("id") if isinstance(approval_ctx, dict) else None)
        or (approval_ctx.get("action_id") if isinstance(approval_ctx, dict) else None)
    )
    if not approval_id and isinstance(approval_ctx, dict):
        inner = approval_ctx.get("approval_record") or approval_ctx.get("pending_action")
        if isinstance(inner, dict):
            approval_id = inner.get("id") or inner.get("approval_id") or inner.get("action_id")
        elif hasattr(inner, "id"):
            approval_id = inner.id

    if not approval_id or not isinstance(approval_id, str) or not approval_id.strip():
        if not request.approval_context and not getattr(request, "approval_id", None):
            return (
                False,
                "APPROVAL_REQUIRED",
                f"Capability '{request.capability_id}' requires approved dual-control maker-checker authorization record",
            )
        return (
            False,
            "UNVERIFIED_APPROVAL_ASSERTION",
            "Client-supplied approval lacks verified server-side approval record provenance. Authoritative approval ID reference required.",
        )

    from api.approvals import compute_args_hash, get_persisted_pending_action

    server_record = await get_persisted_pending_action(approval_id)
    if server_record is None:
        return (
            False,
            "APPROVAL_NOT_FOUND",
            f"Persisted approval record '{approval_id}' was not found in authoritative approval store. Execution refused.",
        )

    # 1. State check
    rec_status = getattr(server_record, "status", None)
    if rec_status in ("executing", "completed", "failed"):
        return (
            False,
            "APPROVAL_ALREADY_CONSUMED",
            f"Approval record '{approval_id}' has already been consumed (status: '{rec_status}'). Replay is prohibited.",
        )
    if rec_status != "approved":
        return (
            False,
            "APPROVAL_NOT_APPROVED",
            f"Approval record status is '{rec_status}' (must be 'approved')",
        )

    # 2. Requester identity check
    req_user = getattr(server_record, "requested_by_user_id", None)
    if not req_user:
        return (
            False,
            "APPROVAL_REQUIRED",
            "Approval record missing authenticated requester identity (requested_by_user_id)",
        )
    if req_user != request.user_id:
        return (
            False,
            "REQUESTER_MISMATCH",
            f"Approval was requested by '{req_user}', but execution was requested by '{request.user_id}'",
        )

    # 3. Approver identity and distinctness (maker-checker)
    decider = getattr(server_record, "decided_by_user_id", None)
    if not decider:
        return (
            False,
            "APPROVAL_REQUIRED",
            "Approval record missing authenticated approver identity (decided_by_user_id)",
        )
    if decider == request.user_id:
        return (
            False,
            "MAKER_CHECKER_VIOLATION",
            "Approver must be strictly distinct from the requesting user (self-approval prohibited)",
        )

    # 4. Approver role check
    decider_role = getattr(server_record, "decided_by_role", None)
    if not decider_role or decider_role not in (
        "admin",
        "lead_engineer",
        "checker",
        "supervisor",
        "senior_engineer",
    ):
        return (
            False,
            "UNAUTHORIZED_APPROVER_ROLE",
            f"Approver role '{decider_role}' is not authorized to grant dual-control approval",
        )

    # 5. Tenant isolation check
    rec_tenant = getattr(server_record, "tenant_id", None)
    if not rec_tenant or not request.tenant_id:
        return (
            False,
            "CROSS_TENANT_FORBIDDEN",
            "Tenant identity is mandatory on both approval record and execution request",
        )
    from api.approvals import _norm_tenant

    if _norm_tenant(rec_tenant) != _norm_tenant(request.tenant_id):
        return (
            False,
            "CROSS_TENANT_FORBIDDEN",
            f"Approval record tenant '{rec_tenant}' does not match execution request tenant '{request.tenant_id}'",
        )

    # 6. Expiry check
    expires_at = getattr(server_record, "expires_at", None)
    if not expires_at:
        return (
            False,
            "APPROVAL_EXPIRED",
            "Approval record missing expiration timestamp (expires_at)",
        )
    now = datetime.now(timezone.utc)
    if isinstance(expires_at, str):
        clean_str = expires_at.strip()
        if clean_str.endswith("Z"):
            clean_str = clean_str[:-1] + "+00:00"
        try:
            expires_at = datetime.fromisoformat(clean_str)
        except ValueError:
            pass
    if getattr(expires_at, "tzinfo", None) is None and isinstance(expires_at, datetime):
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if isinstance(expires_at, datetime) and expires_at <= now:
        return (
            False,
            "APPROVAL_EXPIRED",
            f"Approval record expired at {expires_at.isoformat()} (current time {now.isoformat()})",
        )

    # 7. Capability / tool binding
    rec_tool = getattr(server_record, "tool", None)
    if not rec_tool:
        return (
            False,
            "CAPABILITY_MISMATCH",
            "Approval record missing approved tool/capability specification",
        )
    try:
        from agents.ahmed_etap_orchestrator import canonicalize_study_type

        match_tool = canonicalize_study_type(rec_tool) == canonicalize_study_type(
            request.capability_id
        )
    except Exception:
        match_tool = str(rec_tool).lower().strip() == str(request.capability_id).lower().strip()

    if not match_tool:
        return (
            False,
            "CAPABILITY_MISMATCH",
            f"Approval was granted for tool '{rec_tool}', but request executes capability '{request.capability_id}'",
        )

    # 8. Material request payload binding
    stored_hash = getattr(server_record, "args_hash", None)
    stored_args = getattr(server_record, "args", None)
    if not stored_hash or not isinstance(stored_hash, str) or not stored_hash.strip():
        return (
            False,
            "UNVERIFIABLE_APPROVAL",
            f"Approval record '{approval_id}' lacks authoritative SHA-256 args_hash binding.",
        )
    if stored_args is None or not isinstance(stored_args, dict):
        return (
            False,
            "MISSING_ORIGINAL_ARGUMENTS",
            f"Approval record '{approval_id}' lacks original material arguments.",
        )

    from api.approvals import (
        normalize_payload_dict,
        transition_pending_action_to_executing,
    )

    rec_tool = getattr(server_record, "tool", None) or rec_tool or ""
    hash_with_tool = compute_args_hash(stored_args, tool=rec_tool) if rec_tool else None
    hash_without_tool = compute_args_hash(stored_args)

    # Verify that stored_hash is integral to stored_args
    if stored_hash not in (hash_with_tool, hash_without_tool):
        return (
            False,
            "CORRUPTED_APPROVAL_RECORD",
            f"Approval record '{approval_id}' args_hash does not match hash of stored arguments.",
        )

    raw_input = request.input or {}
    norm_input = normalize_payload_dict(raw_input)
    req_tool = getattr(request, "capability_id", None) or rec_tool
    req_hash_with_tool = compute_args_hash(norm_input, tool=req_tool) if req_tool else None
    req_hash_without_tool = compute_args_hash(norm_input)

    matched = False
    if stored_hash == hash_with_tool and req_hash_with_tool == stored_hash:
        matched = True
    elif stored_hash == hash_without_tool and req_hash_without_tool == stored_hash:
        matched = True

    # EXACT payload match required: matching only system, parameters, or partial fragments is strictly forbidden!
    if not matched:
        actual_req_hash = req_hash_with_tool if stored_hash == hash_with_tool else req_hash_without_tool
        return (
            False,
            "PAYLOAD_MISMATCH",
            f"Execution payload does not match approved action arguments (hash mismatch for approval '{approval_id}': expected '{stored_hash}', got '{actual_req_hash}')",
        )

    # 8b. Project authority binding (X-c672663c0a): an approved etap-draw /
    # zenon mutation must be bound to the requester's project authority — the
    # payload's target project must resolve to a Project owned by the
    # requester's tenant before the execution chain may drive it.
    project_ref = ""
    if isinstance(stored_args, dict):
        project_ref = str(stored_args.get("project_id") or "").strip()
    if not project_ref and isinstance(raw_input, dict):
        project_ref = str(raw_input.get("project_id") or "").strip()
    if project_ref:
        proj_ok, proj_code, proj_msg = await _verify_project_authority(
            project_ref, request.tenant_id
        )
        if not proj_ok:
            return (False, proj_code, proj_msg)

    # 9. Atomic guarded transition: approved -> executing
    trans_ok, trans_err, updated_record = await transition_pending_action_to_executing(
        approval_id, stored_hash
    )
    if not trans_ok:
        return (
            False,
            trans_err,
            f"Failed to atomically acquire approval record '{approval_id}': {trans_err}",
        )
    if updated_record is not None:
        server_record = updated_record

    # 10. Immutable snapshot: execute the validated canonical snapshot, not a separately supplied mutable request!
    import copy
    request.input = copy.deepcopy(stored_args)

    res = (True, "", "")
    try:
        object.__setattr__(request, "_verified_approval_status", res)
        object.__setattr__(request, "_verified_approval_record", server_record)
        object.__setattr__(request, "_verified_approval_id", approval_id)
    except Exception:
        pass
    return res


# ─────────────────────────────────────────────────────────────────────────────
# Concrete Executors (Phase 5 Implementations)
# ─────────────────────────────────────────────────────────────────────────────


import concurrent.futures

_MAX_ENGINEERING_WORKERS = int(os.environ.get("MAX_CONCURRENT_STUDIES", "8"))
_ENGINEERING_THREAD_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=_MAX_ENGINEERING_WORKERS,
    thread_name_prefix="etap-eng-pool",
)


def _sync_build_and_dispatch(study_executor, study_type, system_input, params, execution_context=None):
    built = _validate_and_build_system(system_input, study_executor)
    return study_executor._dispatch(study_type, built, params, execution_context=execution_context)


class NativeEngineeringExecutor(IEngineeringExecutor):
    """Executes native numerical power-system studies via PowerSystemEngine / StudyExecutor."""

    def __init__(self, study_executor: Any = None) -> None:
        self._executor = study_executor

    def _get_study_executor(self) -> Any:
        if self._executor is None:
            from services.study_executor import StudyExecutor

            self._executor = StudyExecutor(cache=None)
        return self._executor

    async def execute(self, request: ExecutionRequest) -> CanonicalExecutionResult:
        executor = self._get_study_executor()
        cap_reg = get_capability_registry()
        cap = cap_reg.get_capability_definition(request.capability_id)

        system_input = request.get_system()
        params = request.get_parameters()

        study_type = cap.study_type or request.capability_id

        # Deterministic single execution attempt (NO double-execution fallback)
        try:
            loop = None
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None

            if loop is not None and loop.is_running():
                data = await loop.run_in_executor(
                    _ENGINEERING_THREAD_POOL,
                    _sync_build_and_dispatch,
                    executor,
                    study_type,
                    system_input,
                    params,
                    request,
                )
            else:
                data = _sync_build_and_dispatch(executor, study_type, system_input, params, execution_context=request)
        except Exception as exc:
            logger.exception("Native dispatch error for %s: %s", study_type, exc)
            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap.version if cap else "1.0.0",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="native",
                provider="native",
                solver="native",
                engine_version="unknown",
                status="failed",
                success=False,
                data={},
                errors=[str(exc)],
                warnings=[],
                trace_id=request.trace_id,
            )

        # Parse outcome semantics
        is_dict = isinstance(data, dict)
        dict_data = data if is_dict else (data.to_dict() if hasattr(data, "to_dict") else {})
        from core.bootstrap import _to_jsonable

        dict_data = _to_jsonable(dict_data) or {}
        success = True
        errors: list[str] = []
        warnings: list[str] = []

        # Q5 Warning for ignored parameters
        canonical_st = (cap.study_type if cap else None) or request.capability_id
        if canonical_st in ("load_flow", "etap_load_flow") and isinstance(params, dict):
            known_lf_params = {
                "tol", "tolerance", "convergence_tolerance", "max_iter", "max_iterations",
                "mode", "solver_type", "algorithm", "use_warm_start", "trace_id", "task_id",
            }
            for k in params:
                if k not in known_lf_params:
                    warn_msg = f"Ignored unrecognized parameter in load_flow study: '{k}'"
                    if warn_msg not in warnings:
                        warnings.append(warn_msg)
                        logger.warning(warn_msg)

        if is_dict:
            if data.get("success") is False:
                success = False
            if data.get("converged") is False and "converged" in data:
                success = False
                errors.append(f"Native study '{study_type}' did not converge")
            if data.get("errors"):
                errors.extend(str(e) for e in data["errors"])
                success = False
            if data.get("error"):
                errors.append(str(data["error"]))
                success = False
            if data.get("warnings"):
                for w in data["warnings"]:
                    if str(w) not in warnings:
                        warnings.append(str(w))

        if is_dict and isinstance(dict_data, dict):
            dict_data["warnings"] = list(warnings)

        solver_opts = (
            getattr(request, "solver_options", {}) if hasattr(request, "solver_options") else {}
        )
        solver_method = None
        if isinstance(solver_opts, dict):
            solver_method = solver_opts.get("solver")
        if not solver_method:
            solver_method = (
                params.get("solver")
                or params.get("method")
                or (dict_data.get("solver") if is_dict else None)
                or ("newton_raphson" if "load_flow" in str(study_type).lower() else "native")
            )
        if not solver_method:
            solver_method = "native"

        return CanonicalExecutionResult(
            execution_id=request.execution_id,
            request_id=request.request_id,
            capability_id=request.capability_id,
            capability_version=cap.version if cap else "1.0.0",
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            executor_kind="native",
            provider="native",
            solver=solver_method,
            engine_version="unknown",
            status="completed" if success else "failed",
            success=success,
            data=dict_data,
            errors=errors,
            warnings=warnings,
            trace_id=request.trace_id,
        )


class AgentEngineeringExecutor(IEngineeringExecutor):
    """Executes AI specialist agent studies via BaseAgent subclasses."""

    def __init__(self, agent_registry: Any = None) -> None:
        self._agents = agent_registry

    def _get_agents(self) -> dict[str, Any]:
        if self._agents is None:
            from agents.registry import create_agent_registry

            self._agents = create_agent_registry()
        return self._agents

    async def execute(self, request: ExecutionRequest) -> CanonicalExecutionResult:
        from agents.models import AgentStatus, EngineeringTask, StudyType
        from engine.capability_registry import get_capability_registry

        cap_reg = get_capability_registry()
        # Resolve aliases
        alias_map = {
            "harmonic": "harmonic_analysis",
            "opf": "optimal_power_flow",
            "protection": "protection_coordination",
            "ahmed_etap": "ahmed_etap_orchestration",
            "fault": "short_circuit",
            "fault_analysis": "short_circuit",
            "coordination": "protection_coordination",
        }
        resolved_cap_id = alias_map.get(request.capability_id, request.capability_id)
        cap = cap_reg.get(resolved_cap_id)
        agent_key = (cap.agent_key if cap else None) or resolved_cap_id
        agent_key = alias_map.get(agent_key, agent_key)

        # Defense-in-depth: Validate lifecycle, feature flag, pilot grants, & approvals BEFORE agent resolution/dispatch
        from services.execution_policy import evaluate_canonical_execution_policy

        approval_ok = True
        approval_err = None
        if cap and cap.approval_policy in ("maker_checker", "dual_control"):
            approval_ok, _, approval_err = await _verify_server_approval(request, cap)

        allowed, reason, err_msg, cap_def = evaluate_canonical_execution_policy(
            capability_id=request.capability_id,
            user_id=request.user_id,
            tenant_id=request.tenant_id,
            user_role=getattr(request, "user_role", ""),
            is_public_ingress=True,
            approval_verified=approval_ok,
            approval_error=approval_err,
        )
        if not allowed:
            raise SpecializedExecutionUnavailableError(
                request.capability_id, f"{reason}: {err_msg}"
            )

        params = dict(request.get_parameters())
        agents = self._get_agents()
        agent = agents.get(agent_key)
        if agent is None and cap and getattr(cap, "handler", "") and str(cap.handler).startswith("cad_bim."):
            from cad_bim.agents.cad_drafting_agent import CadDraftingAgent

            agent = CadDraftingAgent()
            if "action" not in params:
                default_cad_actions = {
                    "CAD_SLD_DXF_EXPORT": "generate_sld",
                    "BIM_REVIT_EXPORT": "sync_bim",
                    "AUTOCAD_DRAWING": "draw_sld_detailed",
                    "REVIT_SYNC": "sync_revit_model",
                }
                params["action"] = default_cad_actions.get(cap.capability_id, "generate_sld")
        if agent is None:
            raise SpecializedExecutionUnavailableError(
                request.capability_id,
                f"No agent registered for key '{agent_key}' in canonical agent registry",
            )
        system = request.get_system()
        built_system = None
        if system is not None:
            try:
                built_system = _validate_and_build_system(system)
            except Exception as exc:
                logger.error("Topology/model validation failed for %s: %s", request.capability_id, exc)
                return CanonicalExecutionResult(
                    execution_id=request.execution_id,
                    request_id=request.request_id,
                    capability_id=request.capability_id,
                    capability_version=cap.version if cap else "1.0.0",
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    executor_kind="agent",
                    provider="agent",
                    solver=type(agent).__name__,
                    status="failed",
                    success=False,
                    data={},
                    errors=[f"Model validation error: {exc}"],
                    warnings=[],
                    trace_id=request.trace_id,
                )
            params["system"] = built_system

        study_types: list[Any] = []
        if cap and cap.study_type:
            try:
                study_types = [StudyType(cap.study_type)]
            except ValueError:
                pass

        task = EngineeringTask(
            task_id=request.request_id or request.execution_id,
            description=request.metadata.get("goal")
            or f"Agent execution for {request.capability_id}",
            study_types=study_types,
            parameters=params,
        )

        try:
            if asyncio.iscoroutinefunction(getattr(agent, "execute", None)):
                agent_res = await agent.execute(task)
            else:
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    agent_res = await loop.run_in_executor(None, agent.execute, task)
                else:
                    agent_res = agent.execute(task)
        except Exception as exc:
            logger.exception("Agent execution failed for %s: %s", agent_key, exc)
            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap.version if cap else "1.0.0",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="agent",
                provider="agent",
                solver=type(agent).__name__,
                status="failed",
                success=False,
                data={},
                errors=[str(exc)],
                warnings=[],
                trace_id=request.trace_id,
            )

        status_enum = getattr(agent_res, "status", None)
        is_failed = status_enum == AgentStatus.FAILED or (
            hasattr(status_enum, "value") and status_enum.value == "failed"
        )
        errors = list(getattr(agent_res, "validation_errors", []) or [])
        warnings = list(getattr(agent_res, "warnings", []) or [])
        data = getattr(agent_res, "data", {}) or {}

        if is_failed and not errors:
            errors.append(f"Agent execution reported failure for '{request.capability_id}'")

        success = not is_failed and not errors

        return CanonicalExecutionResult(
            execution_id=request.execution_id,
            request_id=request.request_id,
            capability_id=request.capability_id,
            capability_version=cap.version if cap else "1.0.0",
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            executor_kind="agent",
            provider="agent",
            solver=type(agent).__name__,
            status="completed" if success else "failed",
            success=success,
            data=data,
            errors=errors,
            warnings=warnings,
            trace_id=request.trace_id,
        )


class EtapEngineeringExecutor(IEngineeringExecutor):
    """Executes studies via ETAP COM integration / provider interface."""

    def __init__(self, etap_executor: Any = None) -> None:
        self._executor = etap_executor

    def _get_etap_executor(self) -> Any:
        if self._executor is None:
            from etap_integration.etap_provider import get_etap_executor

            self._executor = get_etap_executor()
        return self._executor

    async def execute(self, request: ExecutionRequest) -> CanonicalExecutionResult:
        executor = self._get_etap_executor()
        cap_reg = get_capability_registry()
        cap = cap_reg.get(request.capability_id)
        params = request.get_parameters()

        provider_name = (
            type(executor.provider).__name__
            if hasattr(executor, "provider")
            and type(executor.provider).__name__ not in ("Mock", "MagicMock")
            else "etap"
        )

        # Fail closed immediately if underlying provider is unavailable
        if not executor.is_available():
            err_msg = f"ETAP backend ({provider_name}) is unavailable or disabled"
            logger.warning("EtapEngineeringExecutor fail-closed: %s", err_msg)
            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap.version if cap else "1.0.0",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="etap",
                provider=provider_name,
                solver="etap",
                status="failed",
                success=False,
                data={"unavailable": True},
                errors=[err_msg],
                warnings=[],
                trace_id=request.trace_id,
            )

        project_path = (
            params.get("etap_project_path")
            or params.get("project_path")
            or (request.input.get("etap_project_path") if isinstance(request.input, dict) else "")
            or ""
        )

        study_type = (cap.study_type if cap and cap.study_type else None) or request.capability_id

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                etap_res = await loop.run_in_executor(
                    None,
                    executor.execute_study,
                    project_path,
                    study_type,
                    False,
                    params,
                    request.execution_id,
                    request.tenant_id,
                )
            else:
                etap_res = executor.execute_study(
                    project_path=project_path,
                    study_type=study_type,
                    parameters=params,
                    execution_id=request.execution_id,
                    tenant_id=request.tenant_id,
                )
        except Exception as exc:
            logger.exception("ETAP execution threw exception: %s", exc)
            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap.version if cap else "1.0.0",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="etap",
                provider=provider_name,
                solver="etap",
                status="failed",
                success=False,
                data={},
                errors=[str(exc)],
                warnings=[],
                trace_id=request.trace_id,
            )

        success = bool(getattr(etap_res, "success", False))
        data = getattr(etap_res, "data", {}) or {}
        errors = list(getattr(etap_res, "errors", []) or [])
        warnings = list(getattr(etap_res, "warnings", []) or [])

        provider_name = (
            type(executor.provider).__name__
            if hasattr(executor, "provider")
            and type(executor.provider).__name__ not in ("Mock", "MagicMock")
            else "etap"
        )

        if not success and not errors:
            errors.append("ETAP study reported execution failure")

        return CanonicalExecutionResult(
            execution_id=request.execution_id,
            request_id=request.request_id,
            capability_id=request.capability_id,
            capability_version=cap.version if cap else "1.0.0",
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            executor_kind="etap",
            provider=provider_name,
            solver="etap",
            status="completed" if success else "failed",
            success=success,
            data=data,
            errors=errors,
            warnings=warnings,
            trace_id=request.trace_id,
        )


def _sanitize_external_text(value: str, max_len: int) -> str:
    """F-6c5e821b14: truncate external text and strip control characters.

    External response bodies / exception text must never be reflected into
    result payloads verbatim (size-bounded, control chars escaped).
    """
    try:
        cleaned = "".join(
            ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in str(value)
        )
    except Exception:  # noqa: BLE001
        cleaned = "<unprintable external text>"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len] + "…[truncated]"
    return cleaned


def _validate_external_endpoint(endpoint: Any, client_supplied: bool) -> str:
    """F-6c5e821b14: SSRF gate for external_service endpoints.

    Returns an empty string when the endpoint is acceptable, otherwise a
    refusal reason. Policy:
    - https only (scheme allowlist);
    - literal-IP / localhost / link-local / cloud-metadata targets refused;
    - client-supplied (metadata) endpoints additionally require an operator
      host allowlist (EXTERNAL_SERVICE_HOST_ALLOWLIST); in strict production
      a metadata-supplied endpoint without a configured allowlist is refused;
    - operator-configured env endpoints bypass the allowlist requirement but
      still pass scheme + private-range checks.
    """
    from urllib.parse import urlparse

    raw = str(endpoint or "").strip()
    if not raw:
        return "no endpoint configured"
    try:
        parsed = urlparse(raw)
    except Exception:
        return "endpoint URL could not be parsed"

    scheme = (parsed.scheme or "").lower()
    if scheme not in ("https",):
        return f"scheme '{scheme or 'none'}' not allowed (https only)"

    host = (parsed.hostname or "").lower()
    if not host:
        return "endpoint host missing"

    # Always refuse loopback / link-local / private-range literal IPs and
    # well-known metadata hostnames.
    if host in ("localhost", "metadata.google.internal", "instance-data") or host.endswith(
        (".internal", ".local", ".localhost")
    ):
        return f"host '{host}' is not a routable external target"
    try:
        import ipaddress

        ip = ipaddress.ip_address(host)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return f"host '{host}' resolves to a non-routable address"
    except ValueError:
        pass  # hostname (not an IP literal) — allowlist decision below

    if client_supplied:
        allow_env = os.getenv("EXTERNAL_SERVICE_HOST_ALLOWLIST", "").strip()
        allowed_hosts = {h.strip().lower() for h in allow_env.split(",") if h.strip()}
        if not allowed_hosts:
            try:
                from api.environment import is_strict_production_environment

                strict_prod = is_strict_production_environment()
            except Exception:
                strict_prod = True  # fail closed when the environment is unclear
            if strict_prod:
                return (
                    "metadata-supplied external endpoints require the operator "
                    "host allowlist (EXTERNAL_SERVICE_HOST_ALLOWLIST) in strict production"
                )
            return (
                "metadata-supplied external endpoints require the operator "
                "host allowlist (EXTERNAL_SERVICE_HOST_ALLOWLIST)"
            )
        if host not in allowed_hosts:
            return f"host '{host}' is not in the external host allowlist"

    return ""


class ExternalServiceExecutor(IEngineeringExecutor):
    """Executes external engineering bridges and remote solver endpoints.

    Phase 3 Contract:
    - Truly represents external execution boundary.
    - Requires configured external endpoint (via request metadata or environment).
    - If no external backend is configured, fails closed truthfully as unavailable.
    - Never invokes local StudyExecutor or relabels local execution as external.
    - F-6c5e821b14: endpoints are scheme/host validated before any request is
      issued; client-supplied endpoints additionally require an operator
      host allowlist (fail-closed in strict production); timeouts are capped
      and external response bodies are never reflected verbatim into errors.
    """

    async def execute(self, request: ExecutionRequest) -> CanonicalExecutionResult:
        cap_reg = get_capability_registry()
        cap = cap_reg.get(request.capability_id)
        cap_version = cap.version if cap else "1.0.0"

        provider = (
            request.metadata.get("external_provider")
            or os.getenv(f"EXTERNAL_{request.capability_id.upper()}_PROVIDER")
            or os.getenv("EXTERNAL_SERVICE_PROVIDER")
            or "external_service"
        )
        endpoint = (
            request.metadata.get("external_endpoint")
            or os.getenv(f"EXTERNAL_{request.capability_id.upper()}_URL")
            or os.getenv("EXTERNAL_SERVICE_URL")
        )
        timeout_sec = float(
            request.metadata.get("timeout_sec")
            or os.getenv("EXTERNAL_SERVICE_TIMEOUT_SEC", "30.0")
        )
        # F-6c5e821b14 (SSRF): the timeout is caller-influenced via metadata —
        # cap it so one request cannot pin a worker for minutes.
        timeout_sec = min(max(timeout_sec, 1.0), 30.0)

        # F-6c5e821b14: fail closed FIRST when no external backend is
        # configured at all (distinct failure reason from a policy refusal).
        # Fail closed if no external service backend is configured
        if not endpoint:
            logger.warning(
                "External service backend unavailable for %s: no external endpoint configured",
                request.capability_id,
            )
            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap_version,
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="external_service",
                provider=provider,
                solver="external",
                engine_version="unknown",
                status="failed",
                success=False,
                data={},
                errors=[
                    f"External service backend unavailable: No external endpoint configured for '{request.capability_id}'"
                ],
                warnings=[],
                provenance={
                    "executor_kind": "external_service",
                    "provider": provider,
                    "external_endpoint": None,
                    "external_execution_id": None,
                    "status": "unavailable",
                    "failure_reason": "NO_EXTERNAL_ENDPOINT_CONFIGURED",
                },
                trace_id=request.trace_id,
            )

        # F-6c5e821b14 (SSRF): validate the endpoint before any request is
        # made. Scheme allowlist (https), host allowlist for metadata-supplied
        # endpoints (operator-managed via EXTERNAL_SERVICE_HOST_ALLOWLIST),
        # fail-closed in strict production, and private/loopback/link-local
        # targets are always refused.
        endpoint_error = _validate_external_endpoint(
            endpoint,
            client_supplied=bool(request.metadata.get("external_endpoint")),
        )
        if endpoint_error:
            logger.warning(
                "External endpoint refused for %s: %s", request.capability_id, endpoint_error
            )
            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap_version,
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="external_service",
                provider=provider,
                solver="external",
                engine_version="unknown",
                status="failed",
                success=False,
                data={},
                errors=[f"External endpoint refused: {endpoint_error}"],
                warnings=[],
                provenance={
                    "executor_kind": "external_service",
                    "provider": provider,
                    "external_endpoint": None,
                    "external_execution_id": None,
                    "status": "refused",
                    "failure_reason": "EXTERNAL_ENDPOINT_POLICY_REFUSED",
                },
                trace_id=request.trace_id,
            )

        # Real external service HTTP bridge execution
        try:
            import httpx

            submission_payload = {
                "request_id": request.request_id,
                "execution_id": request.execution_id,
                "capability_id": request.capability_id,
                "tenant_id": request.tenant_id,
                "user_id": request.user_id,
                "parameters": request.get_parameters(),
                "system": request.get_system(),
            }

            headers = {
                "X-Trace-ID": request.trace_id or "",
                "X-Tenant-ID": request.tenant_id,
                "X-User-ID": request.user_id,
            }

            async with httpx.AsyncClient(timeout=timeout_sec) as client:
                response = await client.post(endpoint, json=submission_payload, headers=headers)

            ext_status_code = response.status_code
            ext_exec_id = response.headers.get("X-External-Execution-ID")

            try:
                data = response.json()
            except Exception:
                # F-6c5e821b14: never retain/reflect a raw external body at
                # full size — truncate and strip control characters.
                data = {"raw_text": _sanitize_external_text(response.text, 512)}

            if isinstance(data, dict) and not ext_exec_id:
                ext_exec_id = data.get("external_execution_id") or data.get("execution_id")

            is_failed = (
                ext_status_code >= 400
                or (isinstance(data, dict) and data.get("success") is False)
                or (isinstance(data, dict) and str(data.get("status", "")).lower() in ("failed", "rejected", "unavailable"))
            )

            errors: list[str] = []
            if ext_status_code >= 400:
                errors.append(f"External service returned HTTP {ext_status_code}")
            if isinstance(data, dict):
                if data.get("errors"):
                    errors.extend(_sanitize_external_text(str(e), 300) for e in data["errors"])
                elif data.get("error"):
                    errors.append(_sanitize_external_text(str(data["error"]), 300))
                warnings = [_sanitize_external_text(str(w), 300) for w in data.get("warnings", [])]
            else:
                warnings = []

            success = not is_failed and not errors

            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap_version,
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="external_service",
                provider=provider,
                solver="external_http_bridge",
                engine_version="unknown",
                status="completed" if success else "failed",
                success=success,
                data=data if isinstance(data, dict) else {"response": data},
                errors=errors,
                warnings=warnings,
                provenance={
                    "executor_kind": "external_service",
                    "provider": provider,
                    "external_endpoint": endpoint,
                    "external_execution_id": ext_exec_id,
                    "external_status_code": ext_status_code,
                },
                trace_id=request.trace_id,
            )

        except Exception as exc:
            logger.exception("External service bridge request failed for %s: %s", request.capability_id, exc)
            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap_version,
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="external_service",
                provider=provider,
                solver="external_http_bridge",
                engine_version="unknown",
                status="failed",
                success=False,
                data={},
                errors=[f"External service call failed: {_sanitize_external_text(str(exc), 300)}"],
                warnings=[],
                provenance={
                    "executor_kind": "external_service",
                    "provider": provider,
                    "external_endpoint": endpoint,
                    "external_execution_id": None,
                    "failure_reason": _sanitize_external_text(type(exc).__name__, 64),
                },
                trace_id=request.trace_id,
            )


class CompositeEngineeringExecutor(IEngineeringExecutor):
    """Executes composite multi-stage and multi-agent study orchestrations."""

    def __init__(self, agent_executor: Any = None) -> None:
        self._agent_executor = agent_executor or AgentEngineeringExecutor()

    async def execute(self, request: ExecutionRequest) -> CanonicalExecutionResult:
        params = request.get_parameters()
        stages = (
            params.get("stages")
            or params.get("sub_studies")
            or (request.input.get("stages") if isinstance(request.input, dict) else None)
            or (request.input.get("sub_studies") if isinstance(request.input, dict) else None)
        )

        cap_reg = get_capability_registry()
        cap = cap_reg.get(request.capability_id)

        # ── Path A: Explicit multi-stage workflow execution (Stage 1 -> Stage 2 -> ... -> Stage N) ──
        if stages and isinstance(stages, (list, tuple)):
            from services.execution_orchestrator import get_execution_orchestrator

            orchestrator = get_execution_orchestrator()
            stages_executed: list[dict[str, Any]] = []
            aggregated_data: dict[str, Any] = {}
            previous_stage_result: Optional[dict[str, Any]] = None

            for idx, stage_item in enumerate(stages):
                stage_cap_id = (
                    stage_item if isinstance(stage_item, str) else stage_item.get("capability_id")
                )
                if not stage_cap_id:
                    return CanonicalExecutionResult(
                        execution_id=request.execution_id,
                        request_id=request.request_id,
                        capability_id=request.capability_id,
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        executor_kind="composite",
                        status="failed",
                        success=False,
                        data={},
                        errors=[f"Stage {idx + 1} definition missing capability_id"],
                        trace_id=request.trace_id,
                    )

                stage_cap = cap_reg.get(stage_cap_id)
                if stage_cap is None:
                    return CanonicalExecutionResult(
                        execution_id=request.execution_id,
                        request_id=request.request_id,
                        capability_id=request.capability_id,
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        executor_kind="composite",
                        status="failed",
                        success=False,
                        data={},
                        errors=[
                            f"Composite stage '{stage_cap_id}' is not registered in canonical registry"
                        ],
                        trace_id=request.trace_id,
                    )

                # Lifecycle availability check (fail-closed if stage disabled or unavailable).
                # The stage runs under the same lifecycle the single-study path uses: the
                # arc flash reference path runs as PILOT while it is open (owner item 3b).
                from engine.arc_flash_policy import arc_flash_lifecycle_status

                stage_status = arc_flash_lifecycle_status(
                    stage_cap.capability_id,
                    (
                        stage_cap.lifecycle_status.value
                        if isinstance(stage_cap.lifecycle_status, LifecycleStatus)
                        else str(stage_cap.lifecycle_status).lower()
                    ),
                )
                if stage_status in ("disabled", "unavailable"):
                    return CanonicalExecutionResult(
                        execution_id=request.execution_id,
                        request_id=request.request_id,
                        capability_id=request.capability_id,
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        executor_kind="composite",
                        status="failed",
                        success=False,
                        data={},
                        errors=[f"Required composite stage '{stage_cap_id}' is {stage_status}"],
                        trace_id=request.trace_id,
                    )

                # Prepare stage input, passing forward data from earlier stages
                stage_params = dict(params)
                if isinstance(stage_item, dict):
                    stage_params.update(stage_item.get("parameters", {}))
                if previous_stage_result:
                    prior = dict(stage_params.get("prior_stage_results", {}))
                    prior.update(aggregated_data)
                    stage_params["prior_stage_results"] = prior

                stage_req = ExecutionRequest(
                    execution_id=f"{request.execution_id}_stage_{idx + 1}",
                    request_id=f"{request.request_id}_stage_{idx + 1}",
                    capability_id=stage_cap_id,
                    tenant_id=request.tenant_id,
                    user_id=request.user_id,
                    user_role=request.user_role,
                    input={
                        "system": request.get_system(),
                        "parameters": stage_params,
                    },
                    system_snapshot=request.system_snapshot,
                    trace_id=request.trace_id,
                    metadata={"parent_execution_id": request.execution_id, "stage_index": idx + 1},
                )

                stage_res = await orchestrator.execute(stage_req)

                if not stage_res.success or stage_res.status != "completed":
                    stage_err = (
                        "; ".join(stage_res.errors)
                        if stage_res.errors
                        else f"stage {stage_cap_id} failed"
                    )
                    return CanonicalExecutionResult(
                        execution_id=request.execution_id,
                        request_id=request.request_id,
                        capability_id=request.capability_id,
                        tenant_id=request.tenant_id,
                        user_id=request.user_id,
                        executor_kind="composite",
                        status="failed",
                        success=False,
                        data=aggregated_data,
                        errors=[
                            f"Composite workflow halted: stage {idx + 1} ('{stage_cap_id}') failed: {stage_err}"
                        ],
                        provenance={
                            "composite_workflow": {
                                "orchestration_type": "composite_multi_stage",
                                "capability_id": request.capability_id,
                                "failed_stage": stage_cap_id,
                                "stages_executed": stages_executed,
                                "verdict": "rejected",
                            }
                        },
                        trace_id=request.trace_id,
                    )

                stages_executed.append(
                    {
                        "stage_index": idx + 1,
                        "capability_id": stage_cap_id,
                        "execution_id": stage_res.execution_id,
                        "status": stage_res.status,
                        "executor_kind": stage_res.executor_kind,
                        "duration_sec": stage_res.execution_time_sec,
                    }
                )
                aggregated_data[stage_cap_id] = stage_res.data
                previous_stage_result = stage_res.data

            composite_provenance = {
                "orchestration_type": "composite_multi_stage",
                "capability_id": request.capability_id,
                "stages_executed": stages_executed,
                "stages_count": len(stages_executed),
                "verdict": "approved",
            }
            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap.version if cap else "1.0.0",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="composite",
                provider="composite",
                solver="composite_multi_stage_orchestrator",
                status="completed",
                success=True,
                data={
                    "composite_results": aggregated_data,
                    "stages": [s["capability_id"] for s in stages_executed],
                },
                provenance={"composite_workflow": composite_provenance},
                trace_id=request.trace_id,
            )

        # ── Path B: Multi-agent orchestration via AhmedETAPSkillAgent (Lead -> MathGuard -> PeerReview) ──
        res = await self._agent_executor.execute(request)
        res.executor_kind = "composite"

        stages_info = []
        lead_agent = res.data.get("lead_agent") or res.solver or request.capability_id
        reviewer_agent = res.data.get("reviewer_agent") or "validation"
        math_guard_passed = res.data.get("math_guard_passed", res.success)
        verdict = res.data.get("verdict") or ("approved" if res.success else "rejected")

        stages_info.append(
            {
                "stage": "lead_agent_execution",
                "agent": lead_agent,
                "status": "completed" if res.success else "failed",
            }
        )
        stages_info.append({"stage": "math_guard_validation", "passed": math_guard_passed})
        stages_info.append({"stage": "peer_review", "reviewer": reviewer_agent, "verdict": verdict})

        composite_provenance = {
            "orchestration_type": "composite_multi_agent",
            "capability_id": request.capability_id,
            "lead_agent": lead_agent,
            "reviewer_agent": reviewer_agent,
            "verdict": verdict,
            "math_guard_passed": math_guard_passed,
            "stages_executed": stages_info,
        }
        res.provenance["composite_workflow"] = composite_provenance
        return res


# ─────────────────────────────────────────────────────────────────────────────
def _compute_standards_hash(
    cap: Optional[CapabilityDefinition],
    params: dict[str, Any],
    request: ExecutionRequest,
) -> str:
    """Deterministic hash of applicable validation policy, engineering standards, and rule versions."""
    import json

    val_policy = str(getattr(cap, "validation_policy", "default") or "default")
    cap_ver = str(getattr(cap, "version", "1.0.0") or "1.0.0")
    study_type = str(getattr(cap, "study_type", "") or "")
    std_param = (
        str(
            params.get("standard")
            or params.get("std")
            or (request.metadata or {}).get("standard")
            or ""
        )
        .strip()
        .upper()
    )
    standards_context = {
        "validation_policy": val_policy,
        "capability_version": cap_ver,
        "study_type": study_type,
        "standard": std_param,
        "rule_set_version": "v1.0-canonical-assertions",
    }
    s = json.dumps(standards_context, sort_keys=True)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


class ExecutionOrchestrator:
    """Canonical Execution Orchestrator (Phase 6).

    Single authoritative gateway for all engineering study executions.
    Enforces the 19 core governance and execution responsibilities:
    1. Authenticate
    2. Validate tenant
    3. Validate capability
    4. Validate lifecycle state
    5. Validate authorization
    6. Validate approval requirements
    7. Validate request schema
    8. Resolve capability
    9. Resolve executor
    10. Enforce idempotency
    11. Create execution identity
    12. Create audit context
    13. Execute selected executor
    14. Perform canonical validation
    15. Calculate risk
    16. Attach provenance
    17. Persist canonical result
    18. Emit execution events
    19. Return canonical result
    """

    def __init__(
        self,
        capability_registry: Optional[CapabilityRegistry] = None,
        state_store: Optional[IExecutionStateStore] = None,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        self._explicit_registry: Optional[CapabilityRegistry] = capability_registry
        self._executors: dict[str, IEngineeringExecutor] = {}
        self._state_store = state_store or get_execution_state_store()
        self._event_listeners: list[Callable[[str, CanonicalExecutionResult], Any]] = []

        # Wire default executors
        native_exec = kwargs.get("native_executor") or NativeEngineeringExecutor()
        self.register_executor(ExecutorKind.NATIVE, native_exec)
        self.register_executor(ExecutorKind.AGENT, AgentEngineeringExecutor())
        self.register_executor(ExecutorKind.ETAP, EtapEngineeringExecutor())
        self.register_executor(ExecutorKind.EXTERNAL_SERVICE, ExternalServiceExecutor())
        self.register_executor(ExecutorKind.COMPOSITE, CompositeEngineeringExecutor())

    @property
    def _registry(self) -> CapabilityRegistry:
        if self._explicit_registry is not None:
            return self._explicit_registry
        return get_capability_registry()

    @_registry.setter
    def _registry(self, value: Optional[CapabilityRegistry]) -> None:
        self._explicit_registry = value

    @property
    def _idempotency_cache(self) -> dict:
        if isinstance(self._state_store, InMemoryExecutionStateStore):
            return self._state_store.idempotency
        return {}

    @property
    def _result_store(self) -> dict:
        if isinstance(self._state_store, InMemoryExecutionStateStore):
            return self._state_store.results
        return {}

    def register_executor(self, kind: ExecutorKind | str, executor: IEngineeringExecutor) -> None:
        """Register an executor for a specific executor kind."""
        k = kind.value if isinstance(kind, ExecutorKind) else str(kind).lower()
        self._executors[k] = executor

    def get_executor(self, kind: ExecutorKind | str) -> Optional[IEngineeringExecutor]:
        """Retrieve registered executor for an executor kind."""
        k = kind.value if isinstance(kind, ExecutorKind) else str(kind).lower()
        return self._executors.get(k)

    def register_event_listener(
        self, listener: Callable[[str, CanonicalExecutionResult], Any]
    ) -> None:
        """Register an observer callback for execution lifecycle events."""
        self._event_listeners.append(listener)

    async def verify_server_approval(
        self, request: ExecutionRequest, cap: CapabilityDefinition
    ) -> tuple[bool, str, str]:
        """Unified mediator for maker-checker / dual-control server-side approval verification."""
        if cap.approval_policy not in ("maker_checker", "dual_control"):
            return True, "", ""
        return await _verify_server_approval(request, cap)

    async def execute(
        self, request: ExecutionRequest, *, raise_on_error: bool = False
    ) -> CanonicalExecutionResult:
        """The single production engineering execution gateway.

        Executes the canonical request through all 19 governance steps.
        """
        start_time = time.perf_counter()
        started_at = datetime.now(timezone.utc).isoformat()

        # ── 1. Authenticate ──────────────────────────────────────────────────
        user_id_str = str(request.user_id or "").strip()
        if not user_id_str or user_id_str.lower() in ("anonymous", "none", "null"):
            return self._build_rejection(
                request,
                reason="AUTHENTICATION_REQUIRED",
                message="Valid authenticated user identification (user_id) is required. Anonymous access is strictly prohibited.",
                raise_on_error=raise_on_error,
            )

        # ── 2. Validate Tenant ───────────────────────────────────────────────
        tenant_id_str = str(request.tenant_id or "").strip()
        if not tenant_id_str or tenant_id_str.lower() in ("default", "none", "null"):
            return self._build_rejection(
                request,
                reason="TENANT_VALIDATION_FAILED",
                message="Valid tenant identification (tenant_id) is mandatory for multi-tenant isolation. 'default' tenant is forbidden.",
                raise_on_error=raise_on_error,
            )

        # ── 3. Validate Capability ───────────────────────────────────────────
        cap = self._registry.get(request.capability_id) or self._registry.get(
            request.capability_id.lower()
        )
        if cap is None:
            return self._build_rejection(
                request,
                reason="CAPABILITY_NOT_FOUND",
                message=f"Capability '{request.capability_id}' is not registered in canonical registry",
                raise_on_error=raise_on_error,
            )

        # ── 3a. Policy Gate Enforcement (Permanent Fail-Closed) ──────────────
        from api.feature_flags import GATED_CAPABILITY_KEYS

        cap_identifiers = {
            request.capability_id.lower(),
            (cap.capability_id or "").lower(),
            (cap.study_type or "").lower(),
            (cap.agent_key or "").lower(),
            (cap.feature_flag or "").lower(),
        }
        if any(g in GATED_CAPABILITY_KEYS for g in cap_identifiers if g):
            return self._build_rejection(
                request,
                reason="POLICY_DENIED",
                message=f"POLICY_DENIED: Capability '{request.capability_id}' is permanently restricted by policy and cannot be executed.",
                cap=cap,
                raise_on_error=raise_on_error,
            )

        # ── 3b. Validate Lifecycle State & Feature Flag Binding ──────────────
        status_str = (
            cap.lifecycle_status.value
            if isinstance(cap.lifecycle_status, LifecycleStatus)
            else str(cap.lifecycle_status).lower()
        )
        from engine.arc_flash_policy import arc_flash_lifecycle_status

        status_str = arc_flash_lifecycle_status(cap.capability_id, status_str)

        if status_str == "disabled":
            # DISABLED: always reject execution — a flag must NEVER override it.
            # A quarantined capability (e.g. the simplified arc flash model) carries its
            # domain-specific reason so every caller can explain the block.
            blocked_reason = str(getattr(cap, "blocked_reason", "") or "").strip()
            exc = SpecializedExecutionUnavailableError(
                request.capability_id,
                f"Capability '{request.capability_id}' is DISABLED and cannot be executed."
                + (f" {blocked_reason}" if blocked_reason else ""),
            )
            if raise_on_error:
                raise exc
            return self._build_rejection(
                request,
                reason="CAPABILITY_DISABLED",
                message=str(exc),
                cap=cap,
                raise_on_error=False,
            )
        elif status_str == "unavailable":
            # UNAVAILABLE: always reject
            exc = SpecializedExecutionUnavailableError(
                request.capability_id,
                f"Specialized execution backend is UNAVAILABLE for capability '{request.capability_id}'",
            )
            if raise_on_error:
                raise exc
            return self._build_rejection(
                request,
                reason="CAPABILITY_UNAVAILABLE",
                message=str(exc),
                cap=cap,
                raise_on_error=False,
            )
        elif status_str == "internal":
            # INTERNAL: reject on public-user paths; rely strictly on server-derived claims
            caller_role = getattr(request, "user_role", None)
            if caller_role not in ("admin", "system", "internal"):
                exc = SpecializedExecutionUnavailableError(
                    request.capability_id,
                    f"Capability '{request.capability_id}' is INTERNAL and unreachable via public execution paths.",
                )
                if raise_on_error:
                    raise exc
                return self._build_rejection(
                    request,
                    reason="CAPABILITY_INTERNAL_RESTRICTED",
                    message=str(exc),
                    cap=cap,
                    raise_on_error=False,
                )
        elif status_str in ("pilot", "experimental"):
            # Pilot / Experimental capabilities must fail closed:
            # 1. Missing Feature Flag binding must fail closed.
            if not cap.feature_flag:
                reason_code = "PILOT_FEATURE_FLAG_DISABLED"
                err_msg = (
                    f"{reason_code}: Capability '{request.capability_id}' is in {status_str.upper()} status "
                    f"and has no governing feature flag binding. Uncontrolled execution prohibited."
                )
                exc = SpecializedExecutionUnavailableError(request.capability_id, err_msg)
                if raise_on_error:
                    raise exc
                return self._build_rejection(
                    request,
                    reason=reason_code,
                    message=err_msg,
                    cap=cap,
                    raise_on_error=False,
                )

        # ── 3c. Enforce Deterministic Production Maturity Gate for demands ───
        caller_demands_prod = (
            bool((request.metadata or {}).get("demand_production_certification", False))
            or str(request.execution_policy or "").lower() in ("strict_production", "production_certified")
        )
        if caller_demands_prod and status_str != "production":
            err_msg = (
                f"Capability '{request.capability_id}' fails production maturity criteria: "
                f"lifecycle_status='{status_str}', benchmark_status='{getattr(cap, 'benchmark_status', 'NONE')}', "
                f"standards_scope='{getattr(cap, 'standards_scope', '')}'. "
                f"Production execution refused."
            )
            return self._build_rejection(
                request,
                reason="PRODUCTION_MATURITY_GATE_REJECTED",
                message=err_msg,
                cap=cap,
                raise_on_error=raise_on_error,
            )

        # ── 3d. Central Feature-Flag Authorization Enforcement (P0-A) ────────
        # Every capability with a non-empty feature_flag must be strictly enabled
        if cap.feature_flag:
            flag_enabled = False
            try:
                from api.feature_flags import is_strict_feature_enabled

                flag_enabled = is_strict_feature_enabled(cap.feature_flag)
            except Exception as flag_err:
                logger.error(
                    "Error evaluating feature flag '%s' for capability '%s': %s",
                    cap.feature_flag,
                    request.capability_id,
                    flag_err,
                )
                flag_enabled = False

            if not flag_enabled:
                reason_code = "PILOT_FEATURE_FLAG_DISABLED" if status_str in ("pilot", "experimental") else "FEATURE_FLAG_DISABLED"
                err_msg = (
                    f"{reason_code}: Capability '{request.capability_id}' is in {status_str.upper()} status and its feature flag '{cap.feature_flag}' is disabled."
                    if status_str in ("pilot", "experimental")
                    else f"{reason_code}: Capability '{request.capability_id}' requires feature flag '{cap.feature_flag}' to be enabled."
                )
                exc = SpecializedExecutionUnavailableError(request.capability_id, err_msg)
                if raise_on_error:
                    raise exc
                return self._build_rejection(
                    request,
                    reason=reason_code,
                    message=err_msg,
                    cap=cap,
                    raise_on_error=False,
                )

        # ── 4. Validate Authorization ────────────────────────────────────────
        if cap.authorization_policy:
            auth_policy = str(cap.authorization_policy).lower().strip()
            # Security: Rely strictly on server-derived claims from CurrentUser.role; never trust metadata
            raw_role = getattr(request, "user_role", None)
            user_role = str(raw_role or "").lower().strip()
            if not user_role:
                return self._build_rejection(
                    request,
                    reason="AUTHORIZATION_DENIED",
                    message=f"Missing trusted user role for capability protected by policy '{auth_policy}'",
                    cap=cap,
                    raise_on_error=raise_on_error,
                )

            if auth_policy == "admin":
                if user_role != "admin":
                    return self._build_rejection(
                        request,
                        reason="AUTHORIZATION_DENIED",
                        message="Administrator privileges required for this capability",
                        cap=cap,
                        raise_on_error=raise_on_error,
                    )
            elif auth_policy in ("lead_engineer", "lead"):
                if user_role not in ("lead_engineer", "lead", "admin", "service_principal"):
                    return self._build_rejection(
                        request,
                        reason="AUTHORIZATION_DENIED",
                        message=f"Lead engineer role required for capability '{request.capability_id}' (current: '{user_role}')",
                        cap=cap,
                        raise_on_error=raise_on_error,
                    )
            elif auth_policy in ("engineer", "standard"):
                if user_role not in (
                    "engineer",
                    "lead_engineer",
                    "lead",
                    "admin",
                    "service_principal",
                ):
                    return self._build_rejection(
                        request,
                        reason="AUTHORIZATION_DENIED",
                        message=f"Engineer role required for capability '{request.capability_id}' (current: '{user_role}')",
                        cap=cap,
                        raise_on_error=raise_on_error,
                    )
            elif auth_policy in ("viewer", "read_only", "any"):
                pass
            else:
                return self._build_rejection(
                    request,
                    reason="AUTHORIZATION_DENIED",
                    message=f"Unknown authorization policy '{auth_policy}' for capability '{request.capability_id}'",
                    cap=cap,
                    raise_on_error=raise_on_error,
                )

        # ── 5. Validate Approval Requirements ────────────────────────────────
        if cap.approval_policy in ("maker_checker", "dual_control"):
            ok, err_code, err_msg = await self.verify_server_approval(request, cap)
            if not ok:
                return self._build_rejection(
                    request,
                    reason=err_code,
                    message=err_msg,
                    cap=cap,
                    raise_on_error=raise_on_error,
                )

        # ── 6. Pilot Authorization & Entitlement Grant Enforcement ───────────
        if status_str in ("pilot", "experimental"):
            # Explicit authorization check for pilot / experimental access
            # Security: Rely strictly on server-derived claims from CurrentUser.role; never trust metadata
            raw_role = getattr(request, "user_role", None)
            user_role = str(raw_role or "").lower().strip()
            allow_pilot = user_role in ("admin", "lead_engineer", "pilot_tester")
            if not allow_pilot:
                reason_code = "AUTHORIZATION_DENIED"
                err_msg = (
                    f"AUTHORIZATION_DENIED: Capability '{request.capability_id}' is in {status_str.upper()} status "
                    f"and requires explicit pilot access authorization."
                )
                exc = SpecializedExecutionUnavailableError(request.capability_id, err_msg)
                if raise_on_error:
                    raise exc
                return self._build_rejection(
                    request,
                    reason=reason_code,
                    message=err_msg,
                    cap=cap,
                    raise_on_error=False,
                )

            # Authoritative capability-scoped Pilot Grant verification from PilotEntitlementStore
            from services.pilot_entitlements import get_pilot_store

            has_grant, grant_msg, _ = get_pilot_store().verify_grant(
                user_id=str(request.user_id or "").strip(),
                tenant_id=str(request.tenant_id or "").strip(),
                capability_id=cap.capability_id,
            )
            if not has_grant:
                exc = SpecializedExecutionUnavailableError(request.capability_id, grant_msg)
                if raise_on_error:
                    raise exc
                return self._build_rejection(
                    request,
                    reason="PILOT_GRANT_REQUIRED",
                    message=grant_msg,
                    cap=cap,
                    raise_on_error=False,
                )

            # PILOT dual-control approval gate (must have verified server approval context)
            if cap.approval_policy in ("maker_checker", "dual_control"):
                ok, err_code, err_msg = await self.verify_server_approval(request, cap)
                if not ok:
                    exc = SpecializedExecutionUnavailableError(
                        request.capability_id,
                        f"Capability '{request.capability_id}' requires verified dual-control server-side approval: {err_msg}",
                    )
                    if raise_on_error:
                        raise exc
                    return self._build_rejection(
                        request,
                        reason="APPROVAL_REQUIRED",
                        message=str(exc),
                        cap=cap,
                        raise_on_error=False,
                    )
        elif status_str == "production":
            is_eligible = getattr(cap, "is_production_eligible", lambda: False)()
            if not is_eligible:
                err_msg = (
                    f"Capability '{request.capability_id}' fails production maturity criteria: "
                    f"lifecycle_status='{status_str}', benchmark_status='{getattr(cap, 'benchmark_status', 'NONE')}', "
                    f"standards_scope='{getattr(cap, 'standards_scope', '')}'. "
                    f"Production execution refused."
                )
                return self._build_rejection(
                    request,
                    reason="PRODUCTION_MATURITY_GATE_REJECTED",
                    message=err_msg,
                    cap=cap,
                    raise_on_error=raise_on_error,
                )

        # ── 7. Validate Request Schema & Topology ────────────────────────────
        params = request.get_parameters()
        if cap.required_params:
            missing_params = []
            for p in cap.required_params:
                v = params.get(p)
                if v is None or (isinstance(v, str) and not v.strip()):
                    # 2026-12-24 (remediation P3): the list-form "fault_buses"
                    # parameter satisfies the faulted-node requirement for
                    # short-circuit studies (one IEC 60909 computation per
                    # listed node; fail-closed when the list is empty).
                    if (
                        p == "bus_id"
                        and params.get("fault_buses") is not None
                        and (
                            isinstance(params.get("fault_buses"), (list, tuple))
                            and len(params.get("fault_buses")) > 0
                            or not isinstance(params.get("fault_buses"), (list, tuple))
                        )
                    ):
                        continue
                    missing_params.append(p)
            if missing_params:
                return self._build_rejection(
                    request,
                    reason="SCHEMA_VALIDATION_FAILED",
                    message=f"Missing mandatory parameters: {missing_params}",
                    cap=cap,
                    raise_on_error=raise_on_error,
                )

        system = request.get_system()
        if cap.requires_system or cap.required_system_data:
            if system is None:
                return self._build_rejection(
                    request,
                    reason="SYSTEM_MODEL_REQUIRED",
                    message=f"Capability '{request.capability_id}' requires a populated System model",
                    cap=cap,
                    raise_on_error=raise_on_error,
                )

        if system is not None:
            from core_model.specs import SystemSpec
            from core_model.system import System as DomainSystem

            # 1. Reject invalid system types early
            if not isinstance(system, (dict, SystemSpec, DomainSystem)):
                return self._build_rejection(
                    request,
                    reason="TOPOLOGY_VALIDATION_FAILED",
                    message=(
                        f"Unsupported or unvalidated system model type: '{type(system).__name__}'. "
                        "Only SystemSpec, validated dictionary, or core_model.system.System instances are permitted."
                    ),
                    cap=cap,
                    raise_on_error=raise_on_error,
                )

            # 2. DomainSystem instances undergo domain topology validation
            if isinstance(system, DomainSystem):
                try:
                    _validate_canonical_system(system)
                except Exception as model_err:
                    logger.error(
                        "Topology/model validation rejected before execution for %s: %s",
                        request.capability_id,
                        model_err,
                    )
                    return self._build_rejection(
                        request,
                        reason="TOPOLOGY_VALIDATION_FAILED",
                        message=f"Model validation error: {model_err}",
                        cap=cap,
                        raise_on_error=raise_on_error,
                    )

            # 3. Required system components check (buses, lines, base_mva)
            if cap.required_system_data:
                missing_components = self._validate_required_system_data(
                    system, cap.required_system_data
                )
                if missing_components:
                    return self._build_rejection(
                        request,
                        reason="MISSING_REQUIRED_SYSTEM_DATA",
                        message=(
                            f"Capability '{request.capability_id}' requires system components: "
                            f"{missing_components}. System model is missing or empty for these components."
                        ),
                        cap=cap,
                        raise_on_error=raise_on_error,
                    )

            # 4. Canonical SystemSpec / dictionary reference validation
            if not isinstance(system, DomainSystem):
                try:
                    _validate_canonical_system(system)
                except Exception as model_err:
                    logger.error(
                        "Topology/model validation rejected before execution for %s: %s",
                        request.capability_id,
                        model_err,
                    )
                    return self._build_rejection(
                        request,
                        reason="TOPOLOGY_VALIDATION_FAILED",
                        message=f"Model validation error: {model_err}",
                        cap=cap,
                        raise_on_error=raise_on_error,
                    )

        # ── 7b. Dry-Run Short-Circuit (Guaranteed Zero Solver Invocation) ─────
        is_dry_run = bool(
            (request.input or {}).get("dry_run")
            or (request.metadata or {}).get("dry_run")
        )
        if is_dry_run:
            logger.info(
                "Dry-run execution requested for capability '%s'; validated preconditions without solver invocation.",
                request.capability_id,
            )
            return CanonicalExecutionResult(
                execution_id=request.execution_id,
                request_id=request.request_id,
                capability_id=request.capability_id,
                capability_version=cap.version if cap else "1.0.0",
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                executor_kind="dry_run",
                provider="validation_gate",
                solver="dry_run_validator",
                engine_version=getattr(cap, "version", "1.0.0"),
                status="dry_run",
                success=True,
                data={
                    "dry_run": True,
                    "validated": True,
                    "capability_id": request.capability_id,
                    "parameters": request.get_parameters(),
                    "system_validated": request.get_system() is not None,
                },
                validation_status="passed",
                validation_report={"dry_run": True, "message": "Preconditions, system model, and schema validated successfully"},
                risk_class=getattr(cap, "risk_class", "low"),
                risk_score=0.0,
                warnings=[],
                errors=[],
                authoritative=False,
                execution_path="DRY_RUN_VALIDATION",
            )

        # ── 8. Resolve Capability & Policies ─────────────────────────────────
        provider_policy = request.provider_policy or cap.provider_policy
        execution_policy = request.execution_policy or "default_policy"

        # ── 9. Resolve Executor ──────────────────────────────────────────────
        executor_kind_str = (
            cap.executor_kind.value
            if isinstance(cap.executor_kind, ExecutorKind)
            else str(cap.executor_kind).lower()
        )
        executor = self.get_executor(executor_kind_str)
        if executor is None:
            return self._build_rejection(
                request,
                reason="NO_EXECUTOR_REGISTERED",
                message=f"No executor registered for kind '{executor_kind_str}'",
                cap=cap,
                raise_on_error=raise_on_error,
            )

        # ── 10. Enforce Idempotency ──────────────────────────────────────────
        idempotency_key = f"{request.tenant_id}:{request.idempotency_key}"
        try:
            cached_entry = self._state_store.get_idempotency(idempotency_key)
        except CentralizedStateUnavailableError as csu_err:
            logger.error(
                "Centralized state store unavailable during idempotency check: %s", csu_err
            )
            return self._build_rejection(
                request,
                reason="CENTRALIZED_STATE_UNAVAILABLE",
                message=f"Multi-replica centralized state store unavailable: {csu_err}",
                cap=cap,
                raise_on_error=raise_on_error,
            )

        if cached_entry is not None:
            cached_res, cached_time = cached_entry
            if time.time() - cached_time < 86400:  # 24 hour TTL
                logger.info(
                    "Idempotent replay detected for execution %s (key %s)",
                    request.execution_id,
                    request.idempotency_key,
                )
                replay_res = cached_res.model_copy(
                    update={
                        "idempotent_replay": True,
                        "request_id": request.request_id,
                        "execution_id": request.execution_id,
                    }
                )
                return replay_res

        # ── 11. Create Execution Identity ────────────────────────────────────
        execution_id = request.execution_id or uuid.uuid4().hex

        # ── 12. Create Audit Context ─────────────────────────────────────────
        audit_context = {
            "execution_id": execution_id,
            "request_id": request.request_id,
            "tenant_id": request.tenant_id,
            "user_id": request.user_id,
            "capability_id": request.capability_id,
            "capability_version": cap.version,
            "trace_id": request.trace_id,
            "started_at": started_at,
            "executor_kind": executor_kind_str,
            "provider_policy": str(provider_policy),
            "execution_policy": str(execution_policy),
        }

        # ── 12b. Canonical Semantic Cache Resolution (Gap 1 & Gap 2) ─────────
        import json

        def _safe_hash(obj: Any) -> str:
            if not obj:
                return ""
            try:
                s = json.dumps(obj, sort_keys=True, default=str)
                return hashlib.sha256(s.encode("utf-8")).hexdigest()
            except Exception:
                return hashlib.sha256(str(obj).encode("utf-8")).hexdigest()

        param_hash = _safe_hash(params)
        sys_hash = _safe_hash(request.system_snapshot or request.get_system())
        input_hash = _safe_hash(request.input)
        standards_hash = _compute_standards_hash(cap, params, request)

        use_cache = False
        try:
            from api.feature_flags import is_feature_enabled, is_strict_feature_enabled

            use_cache = is_strict_feature_enabled("token_governance") or is_feature_enabled(
                "token_governance", default=False
            )
        except Exception:
            use_cache = False

        if request.metadata.get("use_cache", True) and use_cache:
            try:
                from api.semantic_cache_redis import get_distributed_semantic_cache

                cache = get_distributed_semantic_cache()
                sys_obj = request.get_system() or request.system_snapshot
                sys_dict = (
                    sys_obj.model_dump()
                    if hasattr(sys_obj, "model_dump")
                    else (sys_obj if isinstance(sys_obj, dict) else {})
                )
                prov_key = (
                    request.provider_policy
                    or getattr(cap, "provider_policy", None)
                    or executor_kind_str
                ).lower()
                cached_entry = await cache.lookup(
                    system_data=sys_dict,
                    parameters=params,
                    agent_handle=cap.study_type or request.capability_id,
                    tenant_id=request.tenant_id,
                    provider=prov_key,
                    capability_id=request.capability_id,
                    capability_version=cap.version,
                    executor_kind=executor_kind_str,
                    solver=getattr(cap, "handler", executor_kind_str),
                    engine_version=getattr(cap, "engine_version", "1.0.0"),
                    standards_hash=standards_hash,
                )
                if cached_entry and getattr(cached_entry, "result", None):
                    cached_raw = cached_entry.result
                    if isinstance(cached_raw, dict):
                        cached_tenant = cached_raw.get("tenant_id")
                        cached_prov = cached_raw.get("provider")
                        cached_succ = cached_raw.get("success", False)
                        cached_val_status = cached_raw.get("validation_status")
                        cached_cap = cached_raw.get("capability_id")
                        cached_kind = cached_raw.get("executor_kind")
                        orig_prov = cached_raw.get("provenance")
                        orig_val_report = cached_raw.get("validation_report")

                        # Authoritative cache hit requires authentic provenance & valid status
                        if (
                            cached_succ
                            and orig_prov
                            and isinstance(orig_prov, dict)
                            and (not cached_tenant or str(cached_tenant) == str(request.tenant_id))
                            and (not cached_prov or str(cached_prov).lower() == prov_key)
                            and (
                                not cached_cap
                                or str(cached_cap).lower() == request.capability_id.lower()
                            )
                            and (
                                not cached_kind
                                or str(cached_kind).lower() == executor_kind_str.lower()
                            )
                            and cached_val_status in ("passed", "warning")
                        ):
                            cached_data = cached_raw.get("data", cached_raw)
                            logger.info(
                                "Canonical cache hit for capability %s tenant %s",
                                request.capability_id,
                                request.tenant_id,
                            )
                            orig_solver = cached_raw.get("solver") or getattr(
                                cap, "handler", executor_kind_str
                            )
                            orig_engine_ver = cached_raw.get("engine_version") or getattr(
                                cap, "engine_version", "1.0.0"
                            )
                            orig_risk_score = cached_raw.get("risk_score")
                            orig_risk_class = cached_raw.get("risk_class") or cap.risk_class
                            orig_risk_assessment = cached_raw.get("risk_assessment") or {}

                            return CanonicalExecutionResult(
                                execution_id=execution_id,
                                request_id=request.request_id,
                                capability_id=request.capability_id,
                                capability_version=cap.version,
                                tenant_id=request.tenant_id,
                                user_id=request.user_id,
                                executor_kind=executor_kind_str,
                                provider=cached_prov or prov_key,
                                solver=orig_solver,
                                engine_version=orig_engine_ver,
                                input_snapshot_hash=cached_raw.get("input_snapshot_hash")
                                or input_hash,
                                system_snapshot_hash=cached_raw.get("system_snapshot_hash")
                                or sys_hash,
                                parameter_hash=cached_raw.get("parameter_hash") or param_hash,
                                status="completed",
                                success=True,
                                data=cached_data if isinstance(cached_data, dict) else {},
                                validation_status=cached_val_status,
                                validation_report=orig_val_report
                                if isinstance(orig_val_report, dict)
                                else {"cached": True, "source": "canonical_semantic_cache"},
                                risk_class=orig_risk_class,
                                risk_score=float(
                                    orig_risk_score if orig_risk_score is not None else 0.1
                                ),
                                risk_assessment=orig_risk_assessment,
                                provenance={
                                    **orig_prov,
                                    "cached": True,
                                    "cache_hit_at": datetime.now(timezone.utc).isoformat(),
                                    "replayed_for_execution_id": execution_id,
                                    "replayed_for_tenant_id": request.tenant_id,
                                    "replayed_for_user_id": request.user_id,
                                },
                                audit_context={
                                    **audit_context,
                                    "cached": True,
                                    "original_execution_id": cached_raw.get("execution_id"),
                                },
                                execution_time_sec=time.perf_counter() - start_time,
                            )
            except Exception as cache_err:
                logger.debug("Canonical semantic cache lookup error: %s", cache_err)

        # ── 13. Execute Selected Executor ────────────────────────────────────
        exec_res: Optional[CanonicalExecutionResult] = None
        try:
            exec_res = await executor.execute(request)
            data = exec_res.data
            errors = list(exec_res.errors or [])
            warnings = list(exec_res.warnings or [])
            success = exec_res.success
        except SpecializedExecutionUnavailableError:
            if raise_on_error:
                raise
            return self._build_rejection(
                request,
                reason="SPECIALIZED_EXECUTION_UNAVAILABLE",
                message=f"Specialized execution unavailable for '{request.capability_id}'",
                cap=cap,
                raise_on_error=False,
            )
        except Exception as exc:
            logger.exception("Execution error for %s: %s", request.capability_id, exc)
            if raise_on_error:
                raise
            data = {}
            errors = [str(exc)]
            warnings = []
            success = False

        duration = time.perf_counter() - start_time

        # ── 14. Perform Canonical Validation (Phase 5: Real Authority) ──────
        validation_report = {}
        if success and data:
            try:
                from copilot.ai.engineering_assertions import EngineeringAssertionLayer

                assertion_layer = EngineeringAssertionLayer(strict_mode=False)
                study_key = cap.study_type or request.capability_id
                report = assertion_layer.validate(data, study_key)
                validation_report = report.to_dict()

                if not report.passed or report.has_critical_failures:
                    success = False
                    validation_status = "failed"
                    crit_msgs = [
                        f.message
                        for f in report.failures
                        if getattr(f.severity, "value", str(f.severity)) in ("critical", "fatal")
                    ]
                    max_sev = (
                        "fatal"
                        if any(
                            getattr(f.severity, "value", str(f.severity)) == "fatal"
                            for f in report.failures
                        )
                        else "critical"
                    )
                    err_msg = (
                        f"Canonical engineering assertions blocked result: {len(crit_msgs)} {max_sev.upper()} "
                        f"violations detected ({'; '.join(crit_msgs[:2])})"
                    )
                    errors.insert(0, err_msg)
                elif getattr(report, "warnings", []):
                    validation_status = "warning"
                    for w in report.warnings:
                        warnings.append(f"[Validation Warning] {w.message}")
                elif getattr(report, "failures", []):
                    validation_status = "warning"
                else:
                    validation_status = "passed"
            except (ImportError, ModuleNotFoundError) as mod_exc:
                # F-aa6c90461f (fail-open validation): a missing/broken
                # EngineeringAssertionLayer module used to mark the result
                # "passed" with zero assertion checks — unvalidated results
                # were presented as canonical. Fail CLOSED instead: the run
                # is marked failed and never persisted as validated.
                logger.error(
                    "Canonical safety validation unavailable (%s); failing closed", mod_exc
                )
                validation_status = "failed"
                success = False
                errors.append(
                    "Canonical safety validation unavailable: the EngineeringAssertionLayer "
                    "module could not be loaded; the result is NOT validated."
                )
            except Exception as val_exc:
                logger.exception("Canonical validation error: %s", val_exc)
                validation_status = "failed"
                success = False
                errors.append(f"Canonical validation error: {val_exc}")
        elif not success:
            validation_status = "failed"
        else:
            validation_status = "passed"

        # ── 15. Calculate Risk ───────────────────────────────────────────────
        try:
            from api.risk_scoring import compute_risk

            risk_info = compute_risk(cap.study_type or request.capability_id, data)
        except Exception:
            risk_info = {"risk_score": 0.1 if success else 1.0, "risk_violations": []}

        raw_score = risk_info.get("risk_score", 0.0)
        risk_level_map = {"low": 0.1, "medium": 0.4, "high": 0.7, "critical": 1.0}
        if isinstance(raw_score, (int, float)):
            risk_score = float(raw_score)
            risk_class = cap.risk_class
        elif isinstance(raw_score, str) and raw_score.lower() in risk_level_map:
            risk_score = risk_level_map[raw_score.lower()]
            risk_class = raw_score.lower()
        else:
            try:
                risk_score = float(raw_score or 0.0)
                risk_class = cap.risk_class
            except (ValueError, TypeError):
                risk_score = 0.1 if success else 1.0
                risk_class = cap.risk_class

        risk_assessment = {
            "risk_class": risk_class,
            "risk_score": risk_score,
            "violations": risk_info.get("risk_violations", []),
        }

        # ── 16. Attach Provenance & Compute Input Hashes ──────────────────────

        def _safe_hash(obj: Any) -> str:
            if not obj:
                return ""
            try:
                s = json.dumps(obj, sort_keys=True, default=str)
                return hashlib.sha256(s.encode("utf-8")).hexdigest()
            except Exception:
                return hashlib.sha256(str(obj).encode("utf-8")).hexdigest()

        param_hash = _safe_hash(params)
        sys_hash = _safe_hash(request.system_snapshot or request.get_system())
        input_hash = _safe_hash(request.input)

        final_provider = (
            getattr(exec_res, "provider", None)
            or getattr(cap, "provider_policy", None)
            or executor_kind_str
        )
        final_solver = (
            getattr(exec_res, "solver", None) or getattr(cap, "handler", None) or executor_kind_str
        )
        final_engine_version = (
            getattr(exec_res, "engine_version", None)
            or getattr(cap, "engine_version", None)
            or "unknown"
        )

        provenance = {
            "executor_kind": executor_kind_str,
            "handler": cap.handler,
            "capability_id": cap.capability_id,
            "capability_version": cap.version,
            "provider": final_provider,
            "solver": final_solver,
            "engine_version": final_engine_version,
            "standards_scope": getattr(cap, "standards_scope", ""),
            "benchmark_status": getattr(cap, "benchmark_status", "NONE"),
            "capability_maturity": {
                "lifecycle_status": status_str,
                "production_eligible": cap.is_production_eligible() if hasattr(cap, "is_production_eligible") else False,
                "benchmark_status": getattr(cap, "benchmark_status", "NONE"),
                "standards_scope": getattr(cap, "standards_scope", ""),
            },
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "trace_id": request.trace_id,
            "tenant_id": request.tenant_id,
            "user_id": request.user_id,
        }
        if exec_res and hasattr(exec_res, "provenance") and isinstance(exec_res.provenance, dict):
            for k, v in exec_res.provenance.items():
                if k not in provenance or k in (
                    "composite_workflow",
                    "stages",
                    "stages_executed",
                    "sub_studies",
                ):
                    provenance[k] = v

        if isinstance(data, dict):
            data["warnings"] = list(warnings)

        # ── 17. Persist Canonical Result ─────────────────────────────────────
        result = CanonicalExecutionResult(
            execution_id=execution_id,
            request_id=request.request_id,
            capability_id=request.capability_id,
            capability_version=cap.version,
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            executor_kind=executor_kind_str,
            provider=final_provider,
            solver=final_solver,
            engine_version=final_engine_version,
            input_snapshot_hash=input_hash,
            system_snapshot_hash=sys_hash,
            parameter_hash=param_hash,
            status="completed" if success else "failed",
            success=success,
            data=data,
            provenance=provenance,
            validation_status=validation_status,
            validation_report=validation_report,
            risk_class=cap.risk_class,
            risk_score=risk_score,
            risk_assessment=risk_assessment,
            audit_context=audit_context,
            execution_time_sec=duration,
            errors=errors,
            warnings=warnings,
            trace_id=request.trace_id,
            task_id=request.request_id,
            result_id=f"res_{uuid.uuid4().hex}",
            created_at=started_at,
            completed_at=datetime.now(timezone.utc).isoformat(),
            approval_state=request.approval_context.get("state")
            if request.approval_context
            else None,
            idempotent_replay=False,
            metadata=request.metadata,
        )

        try:
            self._state_store.set_result(execution_id, result)
            self._state_store.set_idempotency(idempotency_key, result, time.time())
        except CentralizedStateUnavailableError as csu_err:
            logger.error(
                "Centralized state store unavailable during result persistence: %s", csu_err
            )
            if raise_on_error:
                raise
            return self._build_rejection(
                request,
                reason="CENTRALIZED_STATE_UNAVAILABLE",
                message=f"Multi-replica centralized state store failed to persist result: {csu_err}",
                cap=cap,
                raise_on_error=False,
            )

        # ── 17b. Store Validated Result in Canonical Semantic Cache ──────────
        if (
            success
            and validation_status in ("passed", "warning")
            and use_cache
            and request.metadata.get("use_cache", True)
        ):
            try:
                from api.semantic_cache_redis import get_distributed_semantic_cache

                cache = get_distributed_semantic_cache()
                sys_obj = request.get_system() or request.system_snapshot
                sys_dict = (
                    sys_obj.model_dump()
                    if hasattr(sys_obj, "model_dump")
                    else (sys_obj if isinstance(sys_obj, dict) else {})
                )
                prov_key = (
                    request.provider_policy
                    or getattr(cap, "provider_policy", None)
                    or executor_kind_str
                ).lower()
                await cache.store(
                    system_data=sys_dict,
                    parameters=params,
                    agent_handle=cap.study_type or request.capability_id,
                    result=result.model_dump() if hasattr(result, "model_dump") else result.dict(),
                    tenant_id=request.tenant_id,
                    provider=prov_key,
                    capability_id=request.capability_id,
                    capability_version=cap.version,
                    executor_kind=executor_kind_str,
                    solver=final_solver,
                    engine_version=final_engine_version,
                    standards_hash=standards_hash,
                )
            except Exception as store_err:
                logger.debug("Failed to store canonical result in semantic cache: %s", store_err)

        # ── 18. Transition Approval State to Final ───────────────────────────
        verified_app_id = getattr(request, "_verified_approval_id", None)
        if verified_app_id:
            try:
                from api.approvals import transition_pending_action_final

                await transition_pending_action_final(
                    verified_app_id, "completed" if success else "failed"
                )
            except Exception as final_err:
                logger.warning(
                    "Failed to record final status for approval %s: %s", verified_app_id, final_err
                )

        # ── 18b. Emit Execution Events ───────────────────────────────────────
        self._emit_event("execution_completed", result)

        # ── 19. Return Canonical Result ──────────────────────────────────────
        return result

    @staticmethod
    def _validate_required_system_data(
        system: Any, required_components: tuple[str, ...]
    ) -> list[str]:
        """Verify that mandatory system components exist and are non-empty in the provided model."""
        missing: list[str] = []
        is_dict = isinstance(system, dict)

        for comp in required_components:
            if comp in ("base_mva", "sbase"):
                val = (
                    system.get("base_mva", system.get("sbase"))
                    if is_dict
                    else getattr(system, "base_mva", getattr(system, "sbase", None))
                )
                if val is None or not isinstance(val, (int, float)) or val <= 0:
                    missing.append(comp)
            elif comp in ("lines", "branches"):
                val = (
                    system.get("lines") or system.get("branches")
                    if is_dict
                    else (getattr(system, "lines", None) or getattr(system, "branches", None))
                )
                if val is None or len(val) == 0:
                    # 2026-12-24 (remediation P3): a network composed solely of
                    # transformers (e.g. an IEC 60909 generating station: machine
                    # → step-up transformer → fault node) is a valid system model.
                    # "lines" is satisfied when transformers exist.
                    xf = (
                        system.get("transformers")
                        if is_dict
                        else getattr(system, "transformers", None)
                    )
                    if not (xf is not None and len(xf) > 0):
                        missing.append(comp)
            else:
                val = system.get(comp) if is_dict else getattr(system, comp, None)
                if val is None or len(val) == 0:
                    missing.append(comp)

        return missing

    def _build_rejection(
        self,
        request: ExecutionRequest,
        reason: str,
        message: str,
        cap: Optional[CapabilityDefinition] = None,
        raise_on_error: bool = False,
    ) -> CanonicalExecutionResult:
        """Construct a standardized rejection result for governance violations."""
        if raise_on_error:
            raise ValueError(f"{reason}: {message}")

        audit_context = {
            "execution_id": request.execution_id,
            "request_id": request.request_id,
            "tenant_id": request.tenant_id,
            "user_id": request.user_id,
            "capability_id": request.capability_id,
            "rejection_reason": reason,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        res = CanonicalExecutionResult(
            execution_id=request.execution_id,
            request_id=request.request_id,
            capability_id=request.capability_id,
            tenant_id=request.tenant_id,
            user_id=request.user_id,
            status="rejected",
            success=False,
            data={},
            provenance={
                "rejection_reason": reason,
                "capability_id": request.capability_id,
            },
            validation_status="failed",
            risk_assessment={
                "risk_class": cap.risk_class if cap else "high",
                "risk_score": "high",
                "violations": [message],
            },
            audit_context=audit_context,
            execution_time_sec=0.0,
            errors=[f"{reason}: {message}"],
            warnings=[],
            trace_id=request.trace_id,
            idempotent_replay=False,
        )
        self._emit_event("execution_rejected", res)
        return res

    def _emit_event(self, event_type: str, result: CanonicalExecutionResult) -> None:
        """Dispatch lifecycle event to observers."""
        logger.info(
            "ExecutionEvent [%s] id=%s capability=%s status=%s tenant=%s",
            event_type,
            result.execution_id,
            result.capability_id,
            result.status,
            result.tenant_id,
        )
        for listener in self._event_listeners:
            try:
                res = listener(event_type, result)
                if asyncio.iscoroutine(res):
                    asyncio.create_task(res)
            except Exception as e:
                logger.warning("Event listener failed: %s", e)


# Singleton Orchestrator Instance
_DEFAULT_ORCHESTRATOR: Optional[ExecutionOrchestrator] = None


def get_execution_orchestrator() -> ExecutionOrchestrator:
    """Return the global singleton canonical execution orchestrator."""
    global _DEFAULT_ORCHESTRATOR
    if _DEFAULT_ORCHESTRATOR is None:
        _DEFAULT_ORCHESTRATOR = ExecutionOrchestrator()
    return _DEFAULT_ORCHESTRATOR
