"""
api/agent_executor.py — Secure Agent Execution Path (P4a).

The narrow gateway through which an autonomous agent may turn a *tool plan*
into real work:

* ``POST /api/v1/agent-exec/plan``     — submit a :class:`ToolPlan` for vetting.
  Runs the Tool Policy Engine (:func:`api.tool_policy.evaluate_tool_policy`),
  enforces engineering provenance and refuses tools denied for agent exec.
* ``POST /api/v1/agent-exec/execute``  — execute a previously vetted plan by
  ``plan_id``, guarded by an ``Idempotency-Key`` header (single logical run;
  replays return the stored response with ``idempotent_replay: true``).

Security invariants (all enforced server-side, per request):

1. Tools flagged ``deny_in_agent_exec`` (and the hard-denied constant list
   ``powershell-tool`` / ``node-tool``) are rejected at /plan AND re-checked
   at /execute — belt and braces, independent of the policy table contents.
2. Engineering values must carry provenance: when the tool policy marks the
   tool ``requires_engineering_source`` OR any argument key appears in
   ``ENGINEERING_PARAMS``, a valid ``source.kind``
   (user_input | project_data | computed | standard) is mandatory,
   otherwise the plan is refused with 422 ``UNSOURCED_ENGINEERING_VALUE``.
   Agents/LLMs may never invent engineering numbers.
3. Plans are ephemeral (TTL ``PLAN_TTL_SECONDS = 300 s``); executing an
   expired plan is refused with 410 ``PLAN_EXPIRED``.
4. Only ``auto_approved`` plans reach execution directly. ``pending`` plans
   become executable ONLY when the Approval Gateway proves an APPROVED
   :class:`api.approvals.PendingAction` bound to this exact plan identity
   (tool + ``args_hash`` + session + tenant, still inside its TTL) —
   otherwise 409 ``APPROVAL_REQUIRED``. Executing a plan across tenant
   boundaries is refused with 403 ``CROSS_TENANT_DENIED``.
5. Every endpoint requires a Bearer access token
   (:func:`api.dependencies.get_current_user_from_header`).

Streaming integration (P3): lifecycle events are published on the
:class:`api.session_stream.SessionStreamHub` for the plan's ``session_id``:
``action_proposed`` + ``approval_result`` for pending/rejected decisions,
``job_progress`` / ``result_ready`` around executions. Streaming is strictly
best-effort and never breaks the HTTP flow.

Deployment Topology & Multi-Replica State (Phase 17):
- Default deployment topology: Single-replica controlled environment (e.g. Hugging Face
  Spaces single-container, local engineering workstation). State is managed via
  ``InMemoryAgentExecutionStateStore`` with self-pruning bounded to ``MAX_REGISTRIES_PER_MAP``.
- Limitation: In single-replica mode, in-memory state is bounded to the process.
  A cluster deployment without a centralized store cannot share in-flight idempotency
  locks, plan vetting, or execution records across replicas.
- Multi-replica readiness: All operations are mediated by ``IAgentExecutionStateStore``
  (accessed via ``get_state_store()`` / ``set_state_store()``). When multiple replicas
  are deployed, authoritative execution state is moved to a centralized store
  (Redis or PostgreSQL idempotency_keys & audit tables) so that authorization,
  idempotency, execution identity, execution status, audit, and result retrieval
  do not silently depend on process-local state.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import timezone
from typing import Any, Awaitable, Callable, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.database import get_db
from api.dependencies import CurrentUser, get_current_user_from_header
from api.tool_policy import (
    ALLOWED_SOURCE_KINDS,
    TOOL_ALIASES,
    TOOL_DENIED_IN_AGENT_EXEC,
    UNSOURCED_ENGINEERING_VALUE,
    _contains_engineering_param,
    _resolve_policy,
    evaluate_tool_policy,
)

logger = logging.getLogger("api.agent_executor")

from engine.resilience import IdempotencyStore as _ResilienceIdempotencyStore

_PLAN_IDEMPOTENCY_STORE = _ResilienceIdempotencyStore(ttl_seconds=86400.0)

router = APIRouter(prefix="/api/v1/agent-exec", tags=["agent-exec"])

# ─── Configuration ─────────────────────────────────────────────────────────
PLAN_TTL_SECONDS = 300  # vetted plans live for 5 minutes
IDEMPOTENCY_TTL_SECONDS = 86400  # replay window: 24 h
MAX_REGISTRIES_PER_MAP = 4096  # self-prune threshold for every in-memory map
EXECUTION_RECORD_TTL_SECONDS = 3600.0  # F-a3361fbac2: finished executions TTL

# Tools that must NEVER run through the agent loop, regardless of any future
# change to TOOL_POLICIES (e.g. someone deleting their registry entry).
HARD_DENIED_TOOLS = frozenset({"powershell-tool", "node-tool"})

EXECUTION_STATUS_COMPLETED = "completed"
EXECUTION_STATUS_FAILED = "failed"

# Reason codes surfaced by this module.
MISSING_IDEMPOTENCY_KEY = "MISSING_IDEMPOTENCY_KEY"
PLAN_NOT_FOUND = "PLAN_NOT_FOUND"
PLAN_EXPIRED = "PLAN_EXPIRED"
APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
IDEMPOTENCY_KEY_CONFLICT = "IDEMPOTENCY_KEY_CONFLICT"
NO_EXECUTOR_REGISTERED = "NO_EXECUTOR_REGISTERED"
CROSS_TENANT_DENIED = "CROSS_TENANT_DENIED"
PLAN_USER_MISMATCH = "PLAN_USER_MISMATCH"


def _norm_tenant(tenant_id: Optional[str]) -> str:
    """Normalise a tenant id for equality checks ('' for unscoped/None)."""
    return tenant_id or ""


def _utc_ts() -> float:
    return time.time()


def _canonical_tool(tool_name: str) -> str:
    """Map a Mastra-style alias onto its canonical policy key."""
    return TOOL_ALIASES.get(tool_name, tool_name)


# ─── Request models ────────────────────────────────────────────────────────


class EngineeringSource(BaseModel):
    """Provenance of an engineering value (who/what produced it)."""

    kind: str
    ref: Optional[str] = Field(
        default=None,
        description="Free-form reference: standard clause, dataset id, hash, ...",
    )


class ToolPlan(BaseModel):
    """A single tool invocation proposed by an agent."""

    tool: str
    args: Dict[str, Any] = Field(default_factory=dict)
    source: Optional[EngineeringSource] = None
    session_id: Optional[str] = None
    tenant_id: Optional[str] = None
    project_id: Optional[str] = None
    idempotency_key: Optional[str] = None


class ExecuteRequest(BaseModel):
    plan_id: str


# ─── In-memory registries ──────────────────────────────────────────────────


@dataclass
class PlanRecord:
    plan_id: str
    tool: str  # canonical name
    requested_tool: str  # exactly as the caller wrote it
    args: Dict[str, Any] = field(default_factory=dict)
    source: Optional[Dict[str, Any]] = None
    session_id: Optional[str] = None
    tenant_id: Optional[str] = None
    project_id: Optional[str] = None
    user_id: Optional[str] = None
    decision: str = ""
    reason: str = ""
    created_at: float = 0.0
    expires_at: float = 0.0


@dataclass
class ExecutionRecord:
    execution_id: str
    plan_id: str
    tool: str
    status: str
    result: Dict[str, Any] = field(default_factory=dict)
    started_at: float = 0.0
    finished_at: float = 0.0


# ─── State Management Abstraction (Phase 17 — Multi-Replica Support) ──────


class IAgentExecutionStateStore:
    """Interface for agent execution state management.

    Architectural Deployment Topology:
    - Single-Replica (Default): Uses ``InMemoryAgentExecutionStateStore``
      with bounded self-pruning (``MAX_REGISTRIES_PER_MAP = 4096``).
      Limitation note: In single-replica mode, state is process-local.
    - Multi-Replica Production: When running with multiple replicas (e.g. Kubernetes,
      HF Space multi-replica cluster), authoritative execution state is moved
      to a centralized persistent store (Redis or PostgreSQL ``idempotency_keys`` &
      ``agent_plans`` tables) behind this interface.
      This ensures authorization, idempotency, execution identity, execution status,
      audit, and result retrieval are consistent across all worker replicas.
    """

    def get_plan(self, plan_id: str) -> Optional[PlanRecord]:
        raise NotImplementedError

    def save_plan(self, plan: PlanRecord) -> None:
        raise NotImplementedError

    def get_execution(self, execution_id: str) -> Optional[ExecutionRecord]:
        raise NotImplementedError

    def save_execution(self, execution: ExecutionRecord) -> None:
        raise NotImplementedError

    async def resolve_idempotency(self, key: str, plan_id: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def finish_idempotency(self, key: str, payload: Dict[str, Any]) -> None:
        raise NotImplementedError

    def prune(self, now: float) -> None:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError


class InMemoryAgentExecutionStateStore(IAgentExecutionStateStore):
    """Process-local bounded state store for single-replica deployments."""

    def __init__(self) -> None:
        self.plans: Dict[str, PlanRecord] = {}
        self.executions: Dict[str, ExecutionRecord] = {}
        self.idempotency: Dict[str, Dict[str, Any]] = {}

    def get_plan(self, plan_id: str) -> Optional[PlanRecord]:
        rec = self.plans.get(plan_id)
        if rec is None or rec.expires_at <= _utc_ts():
            return None
        return rec

    def save_plan(self, plan: PlanRecord) -> None:
        self.plans[plan.plan_id] = plan

    def get_execution(self, execution_id: str) -> Optional[ExecutionRecord]:
        return self.executions.get(execution_id)

    def save_execution(self, execution: ExecutionRecord) -> None:
        self.executions[execution.execution_id] = execution

    async def resolve_idempotency(self, key: str, plan_id: str) -> Optional[Dict[str, Any]]:
        existing = self.idempotency.get(key)
        if existing is None:
            self.idempotency[key] = {
                "plan_id": plan_id,
                "response": None,
                "expires_at": _utc_ts() + IDEMPOTENCY_TTL_SECONDS,
                "done": asyncio.Event(),
            }
            return None

        if existing.get("plan_id") != plan_id:
            raise _http_error(
                IDEMPOTENCY_KEY_CONFLICT,
                "Idempotency-Key was already used for a different plan.",
                status.HTTP_409_CONFLICT,
            )

        response = existing.get("response")
        if response is not None:
            return {**response, "idempotent_replay": True}

        done: Optional[asyncio.Event] = existing.get("done")
        if done is not None:
            try:
                await asyncio.wait_for(done.wait(), timeout=60.0)
            except TimeoutError:
                pass
            response = existing.get("response")
            if response is not None:
                return {**response, "idempotent_replay": True}
        raise _http_error(
            IDEMPOTENCY_KEY_CONFLICT,
            "Idempotency-Key is currently in flight for another request.",
            status.HTTP_409_CONFLICT,
        )

    def finish_idempotency(self, key: str, payload: Dict[str, Any]) -> None:
        entry = self.idempotency.get(key)
        if entry is None:
            return
        entry["response"] = payload
        done = entry.get("done")
        if done is not None:
            done.set()

    def prune(self, now: float) -> None:
        for pmap in (self.plans, self.idempotency):
            if len(pmap) <= MAX_REGISTRIES_PER_MAP:
                continue
            for k in [
                k
                for k, v in list(pmap.items())
                if (isinstance(v, dict) and v.get("expires_at", 0) <= now)
                or (isinstance(v, PlanRecord) and v.expires_at <= now)
            ]:
                pmap.pop(k, None)

        # F-a3361fbac2 (resource-exhaustion): the executions map is bounded
        # too — finished records are TTL-evicted, then (when still over the
        # cap) the OLDEST finished records are dropped. Running records are
        # never evicted by this prune.
        if self.executions:
            finished = sorted(
                (
                    (k, v.finished_at)
                    for k, v in self.executions.items()
                    if v.finished_at > 0
                ),
                key=lambda kv: kv[1],
            )
            for k, finished_at in finished:
                if finished_at <= now - EXECUTION_RECORD_TTL_SECONDS:
                    self.executions.pop(k, None)
            if len(self.executions) > MAX_REGISTRIES_PER_MAP:
                still_finished = [
                    (k, v.finished_at)
                    for k, v in self.executions.items()
                    if v.finished_at > 0
                ]
                still_finished.sort(key=lambda kv: kv[1])
                excess = len(self.executions) - MAX_REGISTRIES_PER_MAP
                for k, _ts in still_finished[:excess]:
                    self.executions.pop(k, None)

    def reset(self) -> None:
        self.plans.clear()
        self.executions.clear()
        self.idempotency.clear()


_STATE_STORE: IAgentExecutionStateStore = InMemoryAgentExecutionStateStore()


def get_state_store() -> IAgentExecutionStateStore:
    """Return active execution state store."""
    return _STATE_STORE


def set_state_store(store: IAgentExecutionStateStore) -> None:
    """Swap execution state store (e.g. for multi-replica Redis/DB backing)."""
    global _STATE_STORE, _PLANS, _EXECUTIONS, _IDEMPOTENCY
    _STATE_STORE = store
    if isinstance(store, InMemoryAgentExecutionStateStore):
        _PLANS = store.plans
        _EXECUTIONS = store.executions
        _IDEMPOTENCY = store.idempotency


# Direct dictionary aliases for backward compatibility and test access
_PLANS: Dict[str, PlanRecord] = getattr(_STATE_STORE, "plans", {})
_EXECUTIONS: Dict[str, ExecutionRecord] = getattr(_STATE_STORE, "executions", {})
_IDEMPOTENCY: Dict[str, Dict[str, Any]] = getattr(_STATE_STORE, "idempotency", {})

ExecutorFn = Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]
_EXECUTORS: Dict[str, ExecutorFn] = {}


def register_executor(tool_name: str, fn: ExecutorFn) -> None:
    """Register the coroutine ``(args, ctx) -> result`` that runs *tool*."""
    _EXECUTORS[_canonical_tool(tool_name)] = fn


def reset_agent_exec_state() -> None:
    """Test/deploy helper — drop plans, executions, idempotency + executors."""
    _STATE_STORE.reset()
    _EXECUTORS.clear()


def _prune_registries(now: float) -> None:
    """Self-prune so long-lived processes cannot grow without bound."""
    _STATE_STORE.prune(now)


def _http_error(code: str, message: str, http_status: int) -> HTTPException:
    """Consistent error envelope: ``{"detail": {"code", "message"}}``."""
    return HTTPException(status_code=http_status, detail={"code": code, "message": message})


def get_plan(plan_id: str) -> Optional[PlanRecord]:
    """Return a live (non-expired) plan record, or ``None``."""
    return _STATE_STORE.get_plan(plan_id)


# ─── Session-stream bridge (P3) ────────────────────────────────────────────


async def _verify_plan_session_ownership(
    session_id: Optional[str], user: CurrentUser
) -> None:
    """F-04d41cb0ff: fail closed when the caller does not own plan.session_id.

    The session_id drives BOTH the auto-approval decision and every lifecycle
    event published on the session stream — a caller-supplied session they do
    not own must never be honoured.
    """
    if not session_id or not str(session_id).strip():
        return
    from api.session_ownership import verify_ownership_shared

    try:
        owned = await verify_ownership_shared(
            str(session_id).strip(),
            str(user.user_id),
            is_admin=(getattr(user, "role", "") == "admin"),
            tenant_id=str(getattr(user, "tenant_id", "") or ""),
        )
    except Exception:
        owned = False
    if not owned:
        raise _http_error(
            "SESSION_OWNERSHIP_DENIED",
            "Session does not belong to the requesting user.",
            status.HTTP_403_FORBIDDEN,
        )


async def _emit(session_id: Optional[str], etype: str, payload: Dict[str, Any]) -> None:
    """Best-effort publish on the session stream hub (never raises)."""
    if not session_id:
        return
    try:  # pragma: no cover - exercised via live WS tests in P3 suite
        from api.session_stream import get_hub

        # publish() is sync + thread-safe; it fans out and records the event.
        get_hub().publish(session_id, etype, dict(payload))
        await asyncio.sleep(0)
    except Exception:  # noqa: BLE001 — streaming must never break HTTP flow
        logger.debug("session-stream emit failed (%s)", etype, exc_info=True)


# ─── /plan ─────────────────────────────────────────────────────────────────


def _source_enforcement_required(policy: Dict[str, Any], raw_args: Dict[str, Any]) -> bool:
    """True when this invocation MUST carry a provenance source object.

    Security Gate: uses the recursive engineering-value detector so nesting
    an unsourced parameter (e.g. under ``parameters``) cannot bypass Gate 2.
    """
    if policy.get("requires_engineering_source"):
        return True
    return _contains_engineering_param(raw_args)


_CAD_EXPORT_CAPABILITIES = frozenset(
    {
        "CAD_SLD_DXF_EXPORT",
        "BIM_REVIT_EXPORT",
        "AUTOCAD_DRAWING",
        "REVIT_SYNC",
        "REVIT_DRAWING",
        "CAD_DRAFTING",
    }
)


def _sanitize_plan_args(raw_args_input: Any) -> Dict[str, Any]:
    """Sanitize string entries inside an incoming ToolPlan args dictionary."""
    from security.prompt_shield import sanitize_prompt_input

    sanitized: Dict[str, Any] = {}
    for key, val in dict(raw_args_input or {}).items():
        if isinstance(val, str):
            clean_v, _ws, _pats = sanitize_prompt_input(val, source="api.agent_executor.plan")
            sanitized[key] = clean_v
        else:
            sanitized[key] = val
    return sanitized


def _is_cad_export_plan(canonical: str, requested_tool: str, raw_args: Dict[str, Any]) -> bool:
    """Return True when the plan invokes a CAD/BIM SLD export capability."""
    return (
        canonical in ("cad_bim_export", "cad_sld_dxf_export", "cad_drafting")
        or requested_tool in ("cad_bim_export", "cad_sld_dxf_export", "cad_drafting", "cad_drafting_agent")
        or str(raw_args.get("capability_id", "")).upper() in _CAD_EXPORT_CAPABILITIES
    )


async def _enforce_submit_plan_gates(
    plan: ToolPlan,
    canonical: str,
    requested_tool: str,
    policy: Dict[str, Any],
    raw_args: Dict[str, Any],
    src_dict: Optional[Dict[str, Any]],
    user: CurrentUser,
) -> str:
    """Validate tenant identity, hard-denied tools, CAD RBAC, and source provenance."""
    effective_tenant = str(user.tenant_id or "").strip()
    if not effective_tenant or effective_tenant.lower() == "default":
        raise _http_error(
            "INVALID_TENANT_IDENTITY",
            "Authenticated user must have a valid non-default tenant_id for tool execution",
            status.HTTP_403_FORBIDDEN,
        )

    if (
        policy.get("deny_in_agent_exec")
        or canonical in HARD_DENIED_TOOLS
        or requested_tool in HARD_DENIED_TOOLS
    ):
        reason = TOOL_DENIED_IN_AGENT_EXEC
        decision = "rejected"
        await _emit(
            plan.session_id,
            "action_proposed",
            {"tool": canonical, "requested_tool": requested_tool},
        )
        await _emit(
            plan.session_id,
            "approval_result",
            {"tool": canonical, "decision": decision, "reason": reason},
        )
        raise _http_error(
            TOOL_DENIED_IN_AGENT_EXEC,
            f"Tool '{requested_tool}' may never be executed by an agent.",
            status.HTTP_403_FORBIDDEN,
        )

    if _is_cad_export_plan(canonical, requested_tool, raw_args):
        caller_role = str(getattr(user, "role", "") or "").lower()
        if caller_role in ("viewer", "anonymous", ""):
            raise _http_error(
                "INSUFFICIENT_PRIVILEGES",
                "CAD/BIM SLD export requires engineer or admin role; role 'viewer' is insufficient.",
                status.HTTP_403_FORBIDDEN,
            )

    if _source_enforcement_required(policy, raw_args):
        kinds_ok = bool(src_dict) and src_dict.get("kind") in ALLOWED_SOURCE_KINDS
        if not kinds_ok:
            reason = UNSOURCED_ENGINEERING_VALUE
            decision = "rejected"
            await _emit(
                plan.session_id,
                "action_proposed",
                {"tool": canonical, "requested_tool": requested_tool},
            )
            await _emit(
                plan.session_id,
                "approval_result",
                {"tool": canonical, "decision": decision, "reason": reason},
            )
            raise _http_error(
                UNSOURCED_ENGINEERING_VALUE,
                "Engineering parameter(s) require a valid source.kind "
                "(user_input | project_data | computed | standard).",
                status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

    return effective_tenant


async def _evaluate_and_augment_plan(
    plan: ToolPlan,
    canonical: str,
    raw_args: Dict[str, Any],
    src_dict: Optional[Dict[str, Any]],
    effective_tenant: str,
    user: Any = None,
) -> tuple[str, str]:
    """Evaluate tool policy and best-effort attach historical RAG context."""
    eval_args: Dict[str, Any] = dict(raw_args)
    if src_dict is not None:
        eval_args.setdefault("source", src_dict)
    from api.session_ownership import is_auto_approve_shared

    # SECURITY (audit 2026-12 HIGH): the auto-approval flag is bound to
    # (tenant, owner, session). Reads pass the authenticated caller context;
    # a bare session_id read fails closed. F-544594c897: the read consults
    # the shared store so the flag honours cross-replica state.
    caller_tenant = str(getattr(user, "tenant_id", "") or "") or effective_tenant
    caller_user = str(getattr(user, "user_id", "") or "")

    decision_result = evaluate_tool_policy(
        tool_name=canonical,
        args=eval_args,
        auto_approve_enabled=await is_auto_approve_shared(
            plan.session_id or "", tenant_id=caller_tenant, user_id=caller_user
        ),
    )

    try:
        from api.rag_retriever_redis import (
            get_distributed_rag_retriever as get_rag_retriever,
        )

        rag = get_rag_retriever()
        historical = await rag.retrieve(
            query=str((plan.args or {}).get("goal", "")),
            system_context=(plan.args or {}).get("system"),
            agent_handle=canonical,
            tenant_id=effective_tenant,
        )
        if historical:
            raw_args["_rag_context"] = [h.to_dict() for h in historical]
    except Exception as e:
        logger.debug("RAG retrieval skipped: %s", e)

    return decision_result["decision"], decision_result["reason"]


def _persist_plan_idempotently(
    plan: ToolPlan,
    save_fn: Any,
    effective_tenant: str,
    user_id: str,
) -> tuple[Dict[str, Any], bool]:
    """Save the plan record, enforcing idempotency deduplication when requested."""
    if not plan.idempotency_key:
        return save_fn(), False

    from engine.resilience import IdempotencyConflictError

    factory_ran = False

    def _tracked_factory() -> Dict[str, Any]:
        nonlocal factory_ran
        factory_ran = True
        return save_fn()

    try:
        response_payload = dict(
            _PLAN_IDEMPOTENCY_STORE.get_or_record(
                f"{effective_tenant}:{user_id}:{plan.idempotency_key}",
                {
                    "plan": plan.model_dump(exclude={"idempotency_key"}),
                    "user_id": user_id,
                },
                _tracked_factory,
            )
        )
    except IdempotencyConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": IDEMPOTENCY_KEY_CONFLICT,
                "message": str(exc),
            },
        ) from exc

    if not factory_ran:
        response_payload["deduplicated"] = True
        return response_payload, True
    return response_payload, False


def _resolve_plan_ui_hint(canonical: str) -> Optional[Dict[str, str]]:
    """Map canonical tool name to an optional workspace panel ui_hint."""
    canon_lower = canonical.lower()
    if "scada" in canon_lower:
        return {"open": "scada"}
    if "gis" in canon_lower:
        return {"open": "gis"}
    if any(
        k in canon_lower
        for k in ("grid", "load_flow", "power_flow", "short_circuit", "circuit", "fault")
    ):
        return {"open": "grid"}
    if any(k in canon_lower for k in ("cad", "dxf", "sld")):
        return {"open": "cad"}
    return None


async def _attach_plan_historical_context(
    response_payload: Dict[str, Any],
    raw_args: Dict[str, Any],
    canonical: str,
    effective_tenant: str,
) -> None:
    """Attach historical RAG results to the response when token_governance is enabled."""
    try:
        from api.feature_flags import is_feature_enabled
        from api.rag_retriever_redis import (
            get_distributed_rag_retriever as get_rag_retriever,
        )

        if is_feature_enabled("token_governance"):
            rag = get_rag_retriever()
            rag_results = await rag.retrieve(
                query=str(raw_args),
                system_context=raw_args,
                agent_handle=canonical,
                tenant_id=effective_tenant,
            )
            if rag_results:
                response_payload["historical_context"] = [r.to_dict() for r in rag_results]
    except Exception as exc:
        logger.debug("RAG retrieval skipped or failed: %s", exc)


@router.post("/plan", summary="Vet an agent tool plan")
async def submit_plan(
    plan: ToolPlan,
    user: CurrentUser = Depends(get_current_user_from_header),  # noqa: B008
) -> Dict[str, Any]:
    """Vet a :class:`ToolPlan` against the Tool Policy Engine.

    Returns ``{plan_id, decision, reason}`` where decision is
    ``auto_approved`` | ``pending`` | ``rejected``.
    """
    now = _utc_ts()
    _prune_registries(now)

    # F-04d41cb0ff: session ownership is verified (or first-claimed) BEFORE
    # any gate, decision, or stream publish — fail closed on conflict.
    await _verify_plan_session_ownership(plan.session_id, user)

    requested_tool = plan.tool
    canonical = _canonical_tool(requested_tool)
    policy = _resolve_policy(canonical)
    raw_args = _sanitize_plan_args(plan.args)

    # F-92fdca0a48 (trust-boundary): provenance must never be self-attested
    # inside the tool arguments — the same untrusted party that invents the
    # value could embed a 'source' envelope to launder it past the policy
    # gate (evaluate_tool_policy reads args['source']). Strip any
    # caller-supplied envelope; the ONLY accepted provenance channel is the
    # validated top-level ToolPlan.source, which the backend augments with
    # server-observed context below.
    raw_args.pop("source", None)
    src_dict: Optional[Dict[str, Any]] = (
        {
            "kind": plan.source.kind,
            "ref": plan.source.ref,
            # F-92fdca0a48: server-observed provenance context — records who
            # declared the kind and under which authenticated scope. Kinds
            # that imply server-verifiable backing (project_data) are stored
            # with this attestation subject so downstream executors can
            # verify claims against server-side data instead of trusting the
            # caller-declared value blindly.
            "attested_by": "caller",
            "subject_user_id": str(getattr(user, "user_id", "") or ""),
            "subject_tenant_id": str(getattr(user, "tenant_id", "") or ""),
        }
        if plan.source
        else None
    )

    effective_tenant = await _enforce_submit_plan_gates(
        plan, canonical, requested_tool, policy, raw_args, src_dict, user
    )
    decision, reason = await _evaluate_and_augment_plan(
        plan, canonical, raw_args, src_dict, effective_tenant, user
    )

    def _save_and_build_response() -> Dict[str, Any]:
        plan_id = f"plan_{uuid.uuid4().hex}"
        plan_record = PlanRecord(
            plan_id=plan_id,
            tool=canonical,
            requested_tool=requested_tool,
            args=raw_args,
            source=src_dict,
            session_id=plan.session_id,
            # Security Gate: tenant identity always comes from the authenticated
            # caller, never from the request body (no arbitrary tenant stamping).
            tenant_id=user.tenant_id or None,
            project_id=getattr(plan, "project_id", None) or raw_args.get("project_id"),
            user_id=user.user_id,
            decision=decision,
            reason=reason,
            created_at=now,
            expires_at=now + PLAN_TTL_SECONDS,
        )
        _STATE_STORE.save_plan(plan_record)
        return {
            "plan_id": plan_id,
            "decision": decision,
            "reason": reason,
        }

    response_payload, was_deduplicated = _persist_plan_idempotently(
        plan, _save_and_build_response, effective_tenant, user.user_id
    )
    if was_deduplicated:
        return response_payload

    plan_id = response_payload["plan_id"]
    ui_hint = _resolve_plan_ui_hint(canonical)

    await _emit(
        plan.session_id,
        "action_proposed",
        {
            "tool": canonical,
            "requested_tool": requested_tool,
            "plan_id": plan_id,
            "ui_hint": ui_hint,
        },
    )

    if decision != "auto_approved":
        await _emit(
            plan.session_id,
            "approval_result",
            {"tool": canonical, "decision": decision, "reason": reason, "plan_id": plan_id},
        )

    await _attach_plan_historical_context(response_payload, raw_args, canonical, effective_tenant)
    return response_payload


# ─── /execute ──────────────────────────────────────────────────────────────


async def _resolve_idempotency(key: str, plan_id: str) -> Optional[Dict[str, Any]]:
    """Return a replayable payload, or reserve *key* for a fresh execution."""
    return await _STATE_STORE.resolve_idempotency(key, plan_id)


def _finish_idempotent(key: str, payload: Dict[str, Any]) -> None:
    """Store idempotent response and notify any waiters."""
    _STATE_STORE.finish_idempotency(key, payload)


# ─── Approval Gateway binding (Security Gate — P4a) ────────────────────────


async def _find_gateway_binding(
    db: AsyncSession,
    plan_rec: PlanRecord,
    caller_tenant_id: Optional[str],
) -> tuple[Optional[str], str]:
    """Prove that THIS plan was approved through the Approval Gateway.

    Returns ``(approved_action_id, args_hash)`` for the first live match, or
    ``(None, "")`` when no binding proof exists.

    A ``pending``-decision plan is only executable when an APPROVED
    :class:`api.approvals.PendingAction` exists whose identity binds it to
    this exact plan:

    * ``tool``       — same tool (canonical name or the exact alias sent)
    * ``args_hash``  — SHA-256 over canonical JSON of identical arguments
    * ``session_id`` — same session (fail-closed when the plan has none)
    * ``tenant``     — same tenant as the executing caller (tenant-scoped)
    * TTL            — approval still inside its 300 s window; an expired
                       approval can never authorise execution

    This prevents substitution: approving action A never enables executing a
    different plan B (different args → different args_hash), reusing another
    session's approval, or consuming a cross-tenant approval.
    """
    if not plan_rec.session_id:
        # Fail-closed: gateway rows always carry a session; a sessionless
        # plan cannot be provably bound to one.
        return None, ""

    from sqlalchemy import func, select  # noqa: PLC0415

    from api.approvals import PendingAction, compute_args_hash  # noqa: PLC0415

    args_hash = compute_args_hash(plan_rec.args)
    candidate_tools = {plan_rec.tool}
    if plan_rec.requested_tool:
        candidate_tools.add(plan_rec.requested_tool)

    result = await db.execute(
        select(PendingAction.id, PendingAction.expires_at).where(
            PendingAction.status == "approved",
            PendingAction.tool.in_(sorted(candidate_tools)),
            PendingAction.args_hash == args_hash,
            PendingAction.session_id == plan_rec.session_id,
            func.coalesce(PendingAction.tenant_id, "") == _norm_tenant(caller_tenant_id),
        )
    )
    rows = result.all()
    now = _utc_ts()
    for action_id, expires_at in rows:
        if expires_at is None:
            # Defensive: cannot happen through the gateway path (NOT NULL).
            continue
        if getattr(expires_at, "tzinfo", None) is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at.timestamp() > now:
            return str(action_id), args_hash
    return None, ""


@router.post("/execute", summary="Execute a vetted agent tool plan")
async def execute_plan(
    body: ExecuteRequest,
    idempotency_key: str = Header(default="", alias="Idempotency-Key"),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
    user: CurrentUser = Depends(get_current_user_from_header),  # noqa: B008
) -> Dict[str, Any]:
    """Execute a previously vetted plan exactly once per Idempotency-Key."""
    if not idempotency_key:
        raise _http_error(
            MISSING_IDEMPOTENCY_KEY,
            "The Idempotency-Key header is required for /agent-exec/execute.",
            status.HTTP_400_BAD_REQUEST,
        )

    plan_rec = get_plan(body.plan_id)
    if plan_rec is None:
        # Distinguish "never existed" (404) from "expired" (410).
        if body.plan_id in _PLANS:
            raise _http_error(
                PLAN_EXPIRED,
                "Plan has expired (TTL 300 s). Submit a new /plan.",
                status.HTTP_410_GONE,
            )
        raise _http_error(
            PLAN_NOT_FOUND,
            f"Plan '{body.plan_id}' not found.",
            status.HTTP_404_NOT_FOUND,
        )

    # ── Belt-and-braces: hard-denied tools never execute, even if a plan
    #    record somehow reached this point (e.g. policy table edited later).
    if plan_rec.tool in HARD_DENIED_TOOLS or plan_rec.requested_tool in HARD_DENIED_TOOLS:
        raise _http_error(
            TOOL_DENIED_IN_AGENT_EXEC,
            f"Tool '{plan_rec.requested_tool}' may never be executed by an agent.",
            status.HTTP_403_FORBIDDEN,
        )

    # ── Tenant gate (Security Gate): the executing caller must belong to the
    #    same tenant scope the plan was created under.
    if _norm_tenant(plan_rec.tenant_id) != _norm_tenant(user.tenant_id):
        await _emit(
            plan_rec.session_id,
            "approval_result",
            {
                "tool": plan_rec.tool,
                "decision": plan_rec.decision,
                "reason": CROSS_TENANT_DENIED,
                "plan_id": plan_rec.plan_id,
                "execution_blocked": True,
            },
        )
        raise _http_error(
            CROSS_TENANT_DENIED,
            "The executing user belongs to a different tenant than the plan.",
            status.HTTP_403_FORBIDDEN,
        )

    # ── User binding gate (Gate T-A1 / F-17.1): fail-closed if executing user != plan owner
    if plan_rec.user_id and plan_rec.user_id != user.user_id:
        await _emit(
            plan_rec.session_id,
            "approval_result",
            {
                "tool": plan_rec.tool,
                "decision": plan_rec.decision,
                "reason": PLAN_USER_MISMATCH,
                "plan_id": plan_rec.plan_id,
                "execution_blocked": True,
            },
        )
        raise _http_error(
            PLAN_USER_MISMATCH,
            "The executing user does not match the plan owner.",
            status.HTTP_403_FORBIDDEN,
        )

    scoped_key = f"{_norm_tenant(user.tenant_id)}:{idempotency_key}"
    replay = await _resolve_idempotency(scoped_key, body.plan_id)
    if replay is not None:
        return replay

    # ── Decision gate: auto-approved plans execute directly; pending plans
    #    become executable ONLY when the Approval Gateway proves that THIS
    #    exact plan identity (tool + args_hash + session + tenant) was
    #    approved and is still inside its TTL.
    consumed_approval_id: Optional[str] = None
    if plan_rec.decision != "auto_approved":
        bound_action_id, bound_args_hash = await _find_gateway_binding(
            db, plan_rec, user.tenant_id
        )
        if not bound_action_id:
            await _emit(
                plan_rec.session_id,
                "approval_result",
                {
                    "tool": plan_rec.tool,
                    "decision": plan_rec.decision,
                    "reason": plan_rec.reason,
                    "plan_id": plan_rec.plan_id,
                    "execution_blocked": True,
                },
            )
            raise _http_error(
                APPROVAL_REQUIRED,
                f"Plan decision is '{plan_rec.decision}'; execution requires an "
                "approved plan (Approval Gateway).",
                status.HTTP_409_CONFLICT,
            )

        # F-40aa7e6a90 (approval-replay): the proven approval must be CONSUMED
        # before execution — atomic approved → executing transition with a
        # rowcount guard, then finalized completed/failed after the run. One
        # approval can therefore authorise exactly one execution.
        from api.approvals import transition_pending_action_to_executing  # noqa: PLC0415

        consume_ok, consume_err, _record = await transition_pending_action_to_executing(
            bound_action_id, bound_args_hash, db=db
        )
        if not consume_ok:
            await _emit(
                plan_rec.session_id,
                "approval_result",
                {
                    "tool": plan_rec.tool,
                    "decision": plan_rec.decision,
                    "reason": consume_err or "APPROVAL_ALREADY_CONSUMED",
                    "plan_id": plan_rec.plan_id,
                    "execution_blocked": True,
                },
            )
            raise _http_error(
                APPROVAL_REQUIRED,
                "Approval replay conflict: the matched approval was already consumed "
                "by another execution.",
                status.HTTP_409_CONFLICT,
            )
        consumed_approval_id = bound_action_id

        # Auditable proof-of-binding event on the session stream.
        await _emit(
            plan_rec.session_id,
            "approval_result",
            {
                "tool": plan_rec.tool,
                "decision": "approved",
                "reason": "gateway_approved_plan_bound_to_execution",
                "plan_id": plan_rec.plan_id,
                "execution_blocked": False,
            },
        )

    executor = _EXECUTORS.get(plan_rec.tool)
    if executor is None:
        raise _http_error(
            NO_EXECUTOR_REGISTERED,
            f"No executor registered for tool '{plan_rec.tool}'.",
            status.HTTP_501_NOT_IMPLEMENTED,
        )

    execution_id = f"exec_{uuid.uuid4().hex}"
    started = _utc_ts()
    exec_rec = ExecutionRecord(
        execution_id=execution_id,
        plan_id=plan_rec.plan_id,
        tool=plan_rec.tool,
        status="running",
        started_at=started,
    )
    _STATE_STORE.save_execution(exec_rec)

    await _emit(
        plan_rec.session_id,
        "job_progress",
        {
            "execution_id": execution_id,
            "plan_id": plan_rec.plan_id,
            "phase": "parsing",
            "pct": 5,
            "tool": plan_rec.tool,
        },
    )

    ctx = {
        "user_id": user.user_id,
        "tenant_id": plan_rec.tenant_id or user.tenant_id,
        "role": getattr(user, "role", None),
        "user_role": getattr(user, "role", None),
        "project_id": plan_rec.project_id,
        "session_id": plan_rec.session_id,
        "execution_id": execution_id,
        "plan_id": plan_rec.plan_id,
    }

    try:
        result = await executor(plan_rec.args, ctx)
        exec_rec.status = EXECUTION_STATUS_COMPLETED
        exec_rec.result = result
        _STATE_STORE.save_execution(exec_rec)
    except Exception as exc:  # noqa: BLE001 — surface as failed execution
        logger.exception("agent-exec tool '%s' failed", plan_rec.tool)
        exec_rec.status = EXECUTION_STATUS_FAILED
        _STATE_STORE.save_execution(exec_rec)
        # F-40aa7e6a90: finalize the consumed approval along the documented
        # lifecycle (executing → failed) after the run.
        if consumed_approval_id:
            try:
                from api.approvals import transition_pending_action_final  # noqa: PLC0415

                await transition_pending_action_final(
                    consumed_approval_id, EXECUTION_STATUS_FAILED
                )
            except Exception:  # noqa: BLE001
                logger.debug("approval finalization failed", exc_info=True)
        payload = {
            "success": False,
            "data": {
                "execution_id": execution_id,
                "status": EXECUTION_STATUS_FAILED,
                "error_code": "EXECUTION_FAILED",
                "tool": plan_rec.tool,
            },
        }
        _finish_idempotent(scoped_key, payload)
        await _emit(
            plan_rec.session_id,
            "job_progress",
            {
                "execution_id": execution_id,
                "phase": "failed",
                "pct": 100,
                "tool": plan_rec.tool,
                "error": str(exc),
            },
        )
        return payload

    await _emit(
        plan_rec.session_id,
        "job_progress",
        {
            "execution_id": execution_id,
            "phase": "validating",
            "pct": 85,
            "tool": plan_rec.tool,
        },
    )
    result_id = f"res_{uuid.uuid4().hex}"
    payload = {
        "success": True,
        "data": {
            "execution_id": execution_id,
            "status": EXECUTION_STATUS_COMPLETED,
            "result_id": result_id,
            "tool": plan_rec.tool,
            "result": result,
        },
    }
    exec_rec.finished_at = _utc_ts()
    _STATE_STORE.save_execution(exec_rec)
    _finish_idempotent(scoped_key, payload)
    # F-40aa7e6a90: finalize the consumed approval (executing → completed).
    if consumed_approval_id:
        try:
            from api.approvals import transition_pending_action_final  # noqa: PLC0415

            await transition_pending_action_final(
                consumed_approval_id, EXECUTION_STATUS_COMPLETED
            )
        except Exception:  # noqa: BLE001
            logger.debug("approval finalization failed", exc_info=True)
    await _emit(
        plan_rec.session_id,
        "job_progress",
        {"execution_id": execution_id, "phase": "completed", "pct": 100},
    )
    await _emit(
        plan_rec.session_id,
        "result_ready",
        {
            "execution_id": execution_id,
            "result_id": result_id,
            "tool": plan_rec.tool,
            "plan_id": plan_rec.plan_id,
        },
    )
    return payload


# ─── Built-in study executor (run_python advisory + canonical orchestrator) ──


async def _run_python_executor(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Execute advisory computational assistance via Python.

    ``run_python`` is strictly advisory-only for intermediate AI assistance
    (unit conversions, power loss estimates, scratchpad math). It CANNOT be used
    for authoritative engineering study execution (Load Flow, Short Circuit,
    Arc Flash, Relay Coordination). All authoritative studies must pass through
    the canonical ExecutionOrchestrator gateway.
    """
    system_data = args.get("system")
    if not isinstance(system_data, dict):
        raise ValueError(
            "system model is required and must be a dict (base_mva, buses, lines) — "
            "refusing to run on a fabricated network"
        )

    # Fix 11: Validate system data belongs to caller's tenant
    caller_tenant = ctx.get("tenant_id")
    sys_tenant = system_data.get("tenant_id")
    if sys_tenant and caller_tenant and str(sys_tenant) != str(caller_tenant):
        raise ValueError(
            f"Cross-tenant system data access denied: system belongs to tenant '{sys_tenant}'"
        )

    # Reject authoritative engineering studies attempting to bypass canonical gateway
    if args.get("capability_id") or args.get("study_type"):
        st = args.get("capability_id") or args.get("study_type")
        raise ValueError(
            f"Reference engineering study '{st}' cannot be executed via advisory run_python. "
            "Authoritative studies must route through the canonical ExecutionOrchestrator gateway "
            "with a formal ExecutionRequest."
        )

    code = str(args.get("code") or "")
    if code:
        import re
        for eng in ("engine", "load_flow", "fault_analysis", "relays", "coordination", "PowerSystemEngine"):
            if re.search(r"\b" + eng + r"\b", code):
                raise ValueError(
                    f"Canonical calculation engine '{eng}' cannot be imported or executed via advisory run_python. "
                    "Authoritative studies must route through the canonical ExecutionOrchestrator gateway."
                )

    goal = str(args.get("goal") or "").strip()
    goal_lower = goal.lower()
    is_authoritative = bool(args.get("authoritative", False))
    authoritative_keywords = (
        "load flow",
        "loadflow",
        "short circuit",
        "shortcircuit",
        "fault analysis",
        "arc flash",
        "arcflash",
        "protection coordination",
        "relay coordination",
        "transient stability",
        "motor starting",
        "harmonic analysis",
        "dxf",
        "cad",
        "autocad",
        "sld",
        "single line diagram",
        "single-line diagram",
        "cad export",
        "dxf export",
        "لوحة أوتوكاد",
        "مخطط أحادي الخط",
        "ارسم مخطط",
    )
    if is_authoritative or any(kw in goal_lower for kw in authoritative_keywords):
        raise ValueError(
            f"Authoritative engineering study '{goal}' cannot be executed via advisory run_python. "
            "Authoritative studies must route through the canonical ExecutionOrchestrator gateway "
            "with a formal ExecutionRequest."
        )

    parameters = dict(args.get("parameters") or {})
    if ctx.get("session_id"):
        parameters.setdefault("session_id", ctx["session_id"])

    # Advisory computations (e.g. preliminary network topology summary, loss estimation, unit math)
    buses = system_data.get("buses", [])
    lines = system_data.get("lines", [])
    base_mva = float(system_data.get("base_mva", 100.0) or 100.0)
    total_load = sum(float(b.get("load_mw", 0.0) or 0.0) for b in buses if isinstance(b, dict))
    total_gen = sum(float(b.get("gen_mw", 0.0) or 0.0) for b in buses if isinstance(b, dict))

    return {
        "status": "completed",
        "advisory": True,
        "advisory_only": True,
        "authoritative": False,
        "execution_mode": "advisory_computation",
        "goal": goal or f"advisory computation ({ctx.get('execution_id')})",
        "system_summary": {
            "bus_count": len(buses),
            "line_count": len(lines),
            "base_mva": base_mva,
            "total_load_mw": total_load,
            "total_gen_mw": total_gen,
            "estimated_loss_mw": max(0.0, total_gen - total_load) if total_gen > 0 else 0.0,
        },
        "parameters": parameters,
        "message": (
            "Advisory computation completed successfully. This result is for intermediate AI guidance "
            "and does NOT constitute an authoritative engineering study result. All authoritative results "
            "must pass through the canonical ExecutionOrchestrator."
        ),
    }


async def _canonical_orchestrator_executor(
    args: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """Execute authoritative engineering study through the canonical ExecutionOrchestrator."""
    capability_id = str(args.get("capability_id") or args.get("study_type") or "LOAD_FLOW")
    cap_upper = capability_id.upper()
    params = args.get("parameters") or {}
    requested_action = str(params.get("action") or args.get("action") or "").strip().lower()

    if cap_upper in ("CAD_SLD_DXF_EXPORT", "CAD_EXPORT", "SLD_DXF_EXPORT", "CAD_BIM_EXPORT") and (
        not requested_action or requested_action in ("generate_sld", "dxf_export")
    ):
        return await _cad_bim_export_executor(args, ctx)

    if cap_upper in ("BIM_REVIT_EXPORT", "AUTOCAD_DRAWING", "REVIT_SYNC", "REVIT_DRAWING", "CAD_DRAFTING") or (
        cap_upper in ("CAD_SLD_DXF_EXPORT", "CAD_EXPORT", "SLD_DXF_EXPORT", "CAD_BIM_EXPORT")
        and requested_action
    ):
        return await _cad_bim_capability_executor(cap_upper, args, ctx)

    from services.execution_orchestrator import get_execution_orchestrator
    from services.execution_request import ExecutionRequest

    system_data = args.get("system")
    if not isinstance(system_data, dict):
        raise ValueError(
            "system model is required and must be a dict (base_mva, buses, lines) — "
            "refusing to run on a fabricated network"
        )

    caller_tenant = ctx.get("tenant_id")
    if not caller_tenant or str(caller_tenant).strip() in ("", "default"):
        raise ValueError("Authoritative canonical execution requires a valid, authenticated tenant_id")
    user_id = ctx.get("user_id") or "agent_service"
    if not user_id or str(user_id).strip() in ("", "anonymous"):
        raise ValueError("Authoritative canonical execution requires a valid, authenticated user_id")

    sys_tenant = system_data.get("tenant_id")
    if sys_tenant and str(sys_tenant) != str(caller_tenant):
        raise ValueError(
            f"Cross-tenant system data access denied: system belongs to tenant '{sys_tenant}'"
        )

    goal = str(args.get("goal") or f"canonical execution run ({ctx.get('execution_id')})")
    parameters = dict(args.get("parameters") or {})
    if ctx.get("session_id"):
        parameters.setdefault("session_id", ctx["session_id"])

    req = ExecutionRequest(
        user_id=user_id,
        tenant_id=caller_tenant,
        user_role=ctx.get("role") or ctx.get("user_role") or ("service_principal" if user_id.startswith("service_principal:") else ""),
        capability_id=capability_id,
        input={
            "system": system_data,
            "parameters": parameters,
            "goal": goal,
        },
        system_snapshot=system_data if isinstance(system_data, dict) else None,
        metadata={"goal": goal, "session_id": ctx.get("session_id")},
    )
    orchestrator = get_execution_orchestrator()
    result = await orchestrator.execute(req)
    return {
        "status": "completed" if result.success else "failed",
        "authoritative": True,
        "advisory": False,
        "execution_mode": "canonical_orchestrator",
        "request_id": req.request_id,
        "capability_id": capability_id,
        "success": result.success,
        "validation_status": getattr(result, "validation_status", "unknown"),
        "errors": getattr(result, "errors", []),
        "result": result.to_dict() if hasattr(result, "to_dict") else result,
    }


async def _cad_bim_export_executor(
    args: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """Execute authoritative Single-Line Diagram DXF export with Title Block."""
    import uuid

    from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator
    from cad_bim.autocad.server_preview_renderer import ServerPreviewRenderer
    from cad_bim.autocad.sld_translator import SldTranslator
    from cad_bim.storage_service import CadStorageService, storage_service

    caller_tenant = ctx.get("tenant_id") or "default_tenant"
    user_id = ctx.get("user_id") or "agent_service"
    user_role = str(ctx.get("role") or ctx.get("user_role") or "").strip().lower()
    if user_role in ("viewer", "anonymous"):
        raise PermissionError(
            "CAD/BIM SLD export requires engineer or admin role; role 'viewer' is insufficient."
        )
    # SECURITY (audit 2026-12 HIGH): study_run_id reaches file keys — reject
    # traversal payloads at this boundary as well (chokepoint enforced in
    # CadStorageService.save_artifact).
    study_run_id = str(args.get("study_run_id") or args.get("study_id") or f"study_cad_{uuid.uuid4().hex[:8]}")
    try:
        study_run_id = CadStorageService.sanitize_study_run_id(study_run_id)
    except ValueError as exc:
        raise PermissionError(f"Invalid study_run_id: {exc}") from exc
    project_name = str(args.get("project_name") or "AhmedETAP Substation")
    client_name = str(args.get("client_name") or "Industrial Utility")
    study_data = args.get("study_data") or args.get("system") or {}

    # Translate study model to SLD
    sld_req = SldTranslator.translate_study_to_sld(
        study_run_id=study_run_id,
        study_data=study_data if isinstance(study_data, dict) else {},
        project_name=project_name,
        client_name=client_name,
        designed_by=user_id,
    )
    gen = DxfCloudGenerator(dxf_version=str(args.get("dxf_version") or "R2018"))
    dxf_bytes, dxf_meta = gen.generate_sld_dxf_with_metadata(sld_req)
    preview_png_bytes = ServerPreviewRenderer.render_dxf_to_png(dxf_bytes)

    import json as _json

    dxf_filename = f"sld_{study_run_id}.dxf"
    png_filename = f"preview_{study_run_id}.png"
    recon_filename = f"reconciliation_{study_run_id}.json"

    dxf_key, dxf_url = await storage_service.save_artifact(
        caller_tenant, study_run_id, dxf_filename, dxf_bytes, "application/dxf"
    )
    png_key, png_url = await storage_service.save_artifact(
        caller_tenant, study_run_id, png_filename, preview_png_bytes, "image/png"
    )
    recon_key, recon_url = await storage_service.save_artifact(
        caller_tenant,
        study_run_id,
        recon_filename,
        _json.dumps(dxf_meta["reconciliation"], indent=2).encode("utf-8"),
        "application/json",
    )

    is_study_bound = bool(args.get("study_run_id") or args.get("study_id"))
    stamp_status = (
        "INCOMPLETE_DATA_GAPS"
        if sld_req.data_gaps
        else ("PRELIMINARY_ASSUMPTIONS" if sld_req.assumptions else "AUTHORITATIVE_CAD_BIM")
    )
    return {
        "status": "completed",
        "authoritative": not bool(sld_req.data_gaps),
        "advisory": False,
        "execution_mode": "canonical_orchestrator",
        "capability_id": "CAD_SLD_DXF_EXPORT",
        "success": True,
        "card_type": "cad_artifact_card",
        "study_run_id": study_run_id,
        "is_study_bound": is_study_bound,
        "dxf_url": dxf_url,
        "preview_url": png_url,
        "reconciliation_url": recon_url,
        "dxf_key": dxf_key,
        "preview_key": png_key,
        "reconciliation_key": recon_key,
        "title_block": sld_req.title_block.model_dump(),
        "entity_count": dxf_meta["entity_count"],
        "feeder_id_rendered": dxf_meta["feeder_id_rendered"],
        "reconciliation": dxf_meta["reconciliation"],
        "is_empty_study": sld_req.is_empty_study,
        "data_gaps": sld_req.data_gaps,
        "assumptions": sld_req.assumptions,
        "verification_stamp": {
            "standard": "IEC 60617 / ANSI Y32.2",
            "status": stamp_status,
            "label": dxf_meta["verification_stamp"],
            "durable_storage": "DB_BLOB",
            "dxf_version": gen.dxf_version,
        },
        "summary": (
            f"Single-Line Diagram DXF generated for study {study_run_id} "
            f"[{dxf_meta['verification_stamp']}]."
        ),
    }


_DEFAULT_ACTION_BY_CAPABILITY: Dict[str, str] = {
    "BIM_REVIT_EXPORT": "sync_bim",
    "REVIT_SYNC": "sync_revit_model",
    "REVIT_DRAWING": "create_conduit_layout",
    "AUTOCAD_DRAWING": "draw_sld_detailed",
    "CAD_DRAFTING": "generate_sld",
}


async def _cad_bim_capability_executor(
    capability_id: str,
    args: Dict[str, Any],
    ctx: Dict[str, Any],
) -> Dict[str, Any]:
    """Execute Stage 8 CAD/BIM drafting, panel/cable schedule, or Revit sync via CadDraftingAgent."""
    import uuid

    from agents.models import AgentStatus, EngineeringTask, StudyType
    from cad_bim.agents.cad_drafting_agent import CadDraftingAgent

    user_role = str(ctx.get("role") or ctx.get("user_role") or "").strip().lower()
    if user_role in ("viewer", "anonymous"):
        raise PermissionError(
            "CAD/BIM capabilities require engineer or admin role; role 'viewer' is insufficient."
        )

    params = dict(args.get("parameters") or {})
    action = str(
        params.get("action")
        or args.get("action")
        or _DEFAULT_ACTION_BY_CAPABILITY.get(capability_id.upper(), "generate_sld")
    )
    study_run_id = str(
        params.get("study_run_id")
        or args.get("study_run_id")
        or args.get("study_id")
        or f"study_cad_{uuid.uuid4().hex[:8]}"
    )
    # SECURITY (audit 2026-12 HIGH): study_run_id flows into CadDraftingAgent
    # artifact file keys — reject traversal payloads at the boundary.
    try:
        from cad_bim.storage_service import CadStorageService as _CadStorage

        study_run_id = _CadStorage.sanitize_study_run_id(study_run_id)
    except ValueError as exc:
        raise PermissionError(f"Invalid study_run_id: {exc}") from exc
    study_data = params.get("study_data") or args.get("study_data") or args.get("system") or {}

    task_params: Dict[str, Any] = {
        **params,
        "action": action,
        "study_run_id": study_run_id,
        "project_name": str(params.get("project_name") or args.get("project_name") or "AhmedETAP Substation"),
        "client_name": str(params.get("client_name") or args.get("client_name") or "Industrial Utility"),
        "study_data": study_data if isinstance(study_data, dict) else {},
        "user_id": str(ctx.get("user_id") or "agent_service"),
        "tenant_id": str(ctx.get("tenant_id") or "default_tenant"),
    }

    agent = CadDraftingAgent()
    res = await agent.execute(
        EngineeringTask(
            task_id=f"cad_task_{uuid.uuid4().hex[:8]}",
            description=str(args.get("goal") or f"Execute {capability_id} ({action})"),
            study_types=[StudyType.LOAD_FLOW],
            parameters=task_params,
        )
    )
    success = res.status == AgentStatus.COMPLETED
    return {
        "status": "completed" if success else "failed",
        "authoritative": success and not bool(res.data.get("data_gaps")),
        "advisory": False,
        "execution_mode": "canonical_orchestrator",
        "capability_id": capability_id.upper(),
        "action": action,
        "success": success,
        "study_run_id": study_run_id,
        "data": res.data,
        "validation_errors": res.validation_errors,
    }


register_executor("run_python", _run_python_executor)
register_executor("canonical_orchestrator", _canonical_orchestrator_executor)
register_executor("execution_orchestrator", _canonical_orchestrator_executor)
register_executor("cad_bim_export", _cad_bim_export_executor)
register_executor("cad_sld_dxf_export", _cad_bim_export_executor)
register_executor(
    "cad_drafting",
    lambda args, ctx: _cad_bim_capability_executor(
        str(args.get("capability_id") or "CAD_DRAFTING"), args, ctx
    ),
)
