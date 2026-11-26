"""engine/unified_chat_core.py — Gate N3: Unified Chat Core & DAG Orchestration.

Provides:
- ``UniversalSessionContext``: Session + Project + Revision (OCC) context shared
  between ChatWorkspace, voice/text streams, and engineering orchestrators.
- ``CompositeWorkflowDAG``: Kahn-sorted multi-step DAG execution plan with
  mandatory Dual-Control Gate halts before any physical engineering mutation.
- ``dispatch_chat_to_orchestrator``: Routes chat/voice ETAP study requests to
  ``ChiefEngineeringOrchestrator`` without guessing parameters.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Optional

from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, String, desc, select
from sqlalchemy.orm import Mapped, mapped_column

from api.database import Base

logger = logging.getLogger("engine.unified_chat_core")


class UniversalSessionContext(BaseModel):
    """Live project & revision context for ChatWorkspace and backend orchestration."""

    session_id: str = Field(default="default")
    tenant_id: str = Field(default="default_tenant")
    user_id: str = Field(default="anonymous")
    project_id: Optional[str] = None
    active_revision: str = Field(default="Rev-0")
    expected_revision: int = Field(default=0, ge=0)


class CycleDetectedError(ValueError):
    """Raised when a CompositeWorkflowDAG contains a dependency cycle."""


@dataclass
class DAGStep:
    step_id: str
    action: str
    depends_on: list[str] = field(default_factory=list)
    requires_approval: bool = False
    parameters: dict[str, Any] = field(default_factory=dict)
    status: str = "PENDING"  # PENDING | PENDING_APPROVAL | COMPLETED | BLOCKED


class CompositeWorkflowDAG:
    """Multi-step agent DAG plan using Kahn topological ordering and Dual-Control halts."""

    def __init__(self, steps: list[DAGStep]) -> None:
        self._steps: dict[str, DAGStep] = {s.step_id: s for s in steps}

    def topological_order(self) -> list[DAGStep]:
        """Return steps in topological order via Kahn's algorithm; fail-closed on cycles."""
        in_degree: dict[str, int] = {sid: 0 for sid in self._steps}
        dependents: dict[str, list[str]] = {sid: [] for sid in self._steps}

        for sid, step in self._steps.items():
            for dep in step.depends_on:
                if dep not in self._steps:
                    raise ValueError(f"Unknown dependency '{dep}' referenced by step '{sid}'")
                in_degree[sid] += 1
                dependents[dep].append(sid)

        queue: deque[str] = deque(sid for sid, deg in in_degree.items() if deg == 0)
        ordered: list[DAGStep] = []

        while queue:
            curr = queue.popleft()
            ordered.append(self._steps[curr])
            for nxt in dependents[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        if len(ordered) != len(self._steps):
            raise CycleDetectedError("CompositeWorkflowDAG contains a dependency cycle")
        return ordered

    def prepare_execution_plan(self, *, approved_steps: set[str] | None = None) -> list[dict[str, Any]]:
        """Evaluate DAG steps, halting at mandatory Dual-Control Gates when unapproved."""
        approved = approved_steps or set()
        plan: list[dict[str, Any]] = []
        halted = False

        for step in self.topological_order():
            if halted:
                step.status = "BLOCKED"
            elif step.requires_approval and step.step_id not in approved:
                step.status = "PENDING_APPROVAL"
                halted = True
            else:
                step.status = "READY"
            plan.append(
                {
                    "step_id": step.step_id,
                    "action": step.action,
                    "requires_approval": step.requires_approval,
                    "status": step.status,
                }
            )
        return plan


async def dispatch_chat_to_orchestrator(
    *,
    prompt: str,
    context: UniversalSessionContext,
    study_type: Optional[str] = None,
    system_data: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Bridge chat/voice intent to ChiefEngineeringOrchestrator without guessing parameters."""
    from agents.orchestrator import ChiefEngineeringOrchestrator

    if not study_type or system_data is None:
        return {
            "orchestrated": False,
            "reason": "INSUFFICIENT_DATA: study_type and explicit system_data required (zero-guessing).",
            "active_revision": context.active_revision,
        }

    orchestrator = ChiefEngineeringOrchestrator()
    result = await orchestrator.execute_study(
        study_type=study_type,
        system_data=system_data,
        context={
            "session_id": context.session_id,
            "tenant_id": context.tenant_id,
            "project_id": context.project_id,
            "active_revision": context.active_revision,
        },
    )
    return {
        "orchestrated": True,
        "active_revision": context.active_revision,
        "result": result,
    }


@dataclass(frozen=True)
class ChatStudyIntent:
    """Parsed explicit engineering study or mutation intent from chat input."""

    study_type: str
    requires_approval: bool = False
    matched_phrase: str = ""


_STUDY_INTENT_RULES: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    (
        "etap_draw",
        ("draw in etap", "etap draw", "ارسم في etap", "تعديل المخطط", "update etap"),
        True,
    ),
    (
        "load_flow",
        ("run load flow", "load flow", "شغل تدفق الحمل", "احسب تدفق الحمل", "تدفق الحمل", "سريان الحمل"),
        False,
    ),
    (
        "short_circuit",
        ("run short circuit", "short circuit", "احسب تيار القصر", "تيار القصر", "شغل القصر"),
        False,
    ),
    (
        "arc_flash",
        ("run arc flash", "arc flash", "القوس الكهربائي", "ومضة القوس"),
        False,
    ),
    (
        "protection_coordination",
        ("protection coordination", "relay coordination", "تنسيق الحماية", "تتابع الحماية"),
        False,
    ),
    (
        "motor_starting",
        ("motor starting", "بدء المحرك", "تشغيل المحرك"),
        False,
    ),
    (
        "harmonic_analysis",
        ("harmonic analysis", "تحليل التوافقيات"),
        False,
    ),
    (
        "transient_stability",
        ("transient stability", "الاستقرار العابر"),
        False,
    ),
    (
        "cad_drafting",
        (
            "generate sld",
            "export sld",
            "draw sld",
            "autocad",
            "panel schedule",
            "cable schedule",
            "conduit layout",
            "revit sync",
            "sync revit",
            "مخطط احادي",
            "لوحة توزيع",
            "مزامنة ريفيت",
        ),
        False,
    ),
)


def parse_chat_study_intent(prompt: str) -> Optional[ChatStudyIntent]:
    """Deterministically detect an explicit ETAP study/mutation intent from chat text."""
    normalized = (prompt or "").strip().lower()
    if not normalized:
        return None
    for study_type, phrases, requires_approval in _STUDY_INTENT_RULES:
        for phrase in phrases:
            if phrase in normalized:
                return ChatStudyIntent(
                    study_type=study_type,
                    requires_approval=requires_approval,
                    matched_phrase=phrase,
                )
    return None


class DisambiguationRequest(BaseModel):
    """Format B zero-guessing clarification payload when network data is incomplete."""

    format: str = "Format B"
    status: str = "INCOMPLETE"
    study_type: str
    missing_fields: list[str]
    questions: list[str]
    message: str


def validate_study_inputs_zero_guessing(
    study_type: str,
    system_data: Optional[dict[str, Any]],
) -> Optional[DisambiguationRequest]:
    """Fail-closed check ensuring required system_data exists before orchestration."""
    missing: list[str] = []
    questions: list[str] = []
    if not isinstance(system_data, dict) or not system_data:
        missing.append("system_data")
        questions.append(
            "What is the network topology (buses, nominal kV, and branches/transformers) for this project?"
        )
        questions.append(
            "Please select an active project with configured system_config or provide explicit system_data."
        )
    elif not system_data.get("buses"):
        missing.append("system_data.buses")
        questions.append(
            "The project system_data has no buses defined. Which buses and nominal voltages (kV) should be modeled?"
        )

    if not missing:
        return None

    return DisambiguationRequest(
        study_type=study_type,
        missing_fields=missing,
        questions=questions[:3],
        message=(
            f"INCOMPLETE ({study_type}): Missing required network data ({', '.join(missing)}). "
            + " ".join(questions[:2])
        ),
    )


def next_revision_label(current_revision: Optional[str]) -> str:
    """Increment 'Rev-N' -> 'Rev-(N+1)' deterministically."""
    raw = (current_revision or "Rev-0").strip()
    m = re.match(r"^Rev-(\d+)$", raw, flags=re.IGNORECASE)
    if m:
        return f"Rev-{int(m.group(1)) + 1}"
    return "Rev-1"


class AgentRunRecord(Base):
    """Persisted CompositeWorkflowDAG execution state for UI refresh & approval recovery."""

    __tablename__ = "agent_runs"

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    project_id: Mapped[Optional[str]] = mapped_column(String(64), index=True, nullable=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False, default="default_tenant")
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="anonymous")
    active_revision: Mapped[str] = mapped_column(String(64), nullable=False, default="Rev-0")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="READY")
    steps_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "project_id": self.project_id,
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "active_revision": self.active_revision,
            "status": self.status,
            "steps": list(self.steps_json or []),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class AgentRunStore:
    """Async persistence store for CompositeWorkflowDAG runs and Dual-Control links."""

    async def _ensure_tables(self) -> None:
        from api.database import engine

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def save_run(
        self,
        *,
        run_id: Optional[str] = None,
        context: UniversalSessionContext,
        steps: list[dict[str, Any]],
        status: str,
    ) -> dict[str, Any]:
        from api.database import async_session

        await self._ensure_tables()
        rid = run_id or str(uuid.uuid4())
        async with async_session() as db:
            existing = (
                await db.execute(select(AgentRunRecord).where(AgentRunRecord.run_id == rid))
            ).scalar_one_or_none()
            if existing is None:
                rec = AgentRunRecord(
                    run_id=rid,
                    session_id=context.session_id,
                    project_id=context.project_id,
                    tenant_id=context.tenant_id or "default_tenant",
                    user_id=context.user_id,
                    active_revision=context.active_revision,
                    status=status,
                    steps_json=list(steps),
                )
                db.add(rec)
            else:
                existing.active_revision = context.active_revision
                existing.status = status
                existing.steps_json = list(steps)
                existing.updated_at = datetime.now(UTC)
                rec = existing
            await db.commit()
            await db.refresh(rec)
            return rec.to_dict()

    async def get_latest_run(
        self,
        *,
        session_id: Optional[str] = None,
        project_id: Optional[str] = None,
        tenant_id: str = "default_tenant",
    ) -> Optional[dict[str, Any]]:
        from api.database import async_session

        await self._ensure_tables()
        async with async_session() as db:
            stmt = select(AgentRunRecord).where(
                AgentRunRecord.tenant_id == (tenant_id or "default_tenant")
            )
            if project_id:
                stmt = stmt.where(AgentRunRecord.project_id == project_id)
            elif session_id:
                stmt = stmt.where(AgentRunRecord.session_id == session_id)
            stmt = stmt.order_by(desc(AgentRunRecord.updated_at)).limit(1)
            rec = (await db.execute(stmt)).scalar_one_or_none()
            return rec.to_dict() if rec is not None else None

    async def create_pending_approval_for_step(
        self,
        *,
        context: UniversalSessionContext,
        step: DAGStep,
    ) -> str:
        """Create a real PendingAction row in api/approvals.py for a Dual-Control DAG step."""
        import hashlib
        import json as _json
        from datetime import timedelta

        from api.approvals import PendingAction

        await self._ensure_tables()
        from api.database import async_session

        args_payload = {
            "step_id": step.step_id,
            "action": step.action,
            "project_id": context.project_id,
            "parameters": step.parameters,
        }
        canonical = _json.dumps(args_payload, sort_keys=True, separators=(",", ":"))
        args_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        action_id = str(uuid.uuid4())

        async with async_session() as db:
            row = PendingAction(
                id=action_id,
                tenant_id=context.tenant_id,
                session_id=context.session_id,
                tool=step.action,
                args_hash=args_hash,
                risk_class="critical",
                status="pending",
                expires_at=datetime.now(UTC) + timedelta(minutes=15),
                requested_by_user_id=context.user_id,
                requested_by_role="engineer",
                args=args_payload,
            )
            db.add(row)
            await db.commit()
        return action_id

