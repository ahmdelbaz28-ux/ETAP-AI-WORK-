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
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Optional

from pydantic import BaseModel, Field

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
