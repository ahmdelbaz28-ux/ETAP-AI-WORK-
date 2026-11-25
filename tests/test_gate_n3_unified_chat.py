"""tests/test_gate_n3_unified_chat.py — Gate N3 Unified Chat Core Verification."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from engine.unified_chat_core import (
    CompositeWorkflowDAG,
    CycleDetectedError,
    DAGStep,
    UniversalSessionContext,
    dispatch_chat_to_orchestrator,
)


def test_dag_kahn_order_and_dual_control_halt():
    steps = [
        DAGStep(step_id="s3", action="etap_draw", depends_on=["s2"], requires_approval=True),
        DAGStep(step_id="s1", action="load_flow", depends_on=[], requires_approval=False),
        DAGStep(step_id="s2", action="short_circuit", depends_on=["s1"], requires_approval=False),
    ]
    dag = CompositeWorkflowDAG(steps)
    ordered = [s.step_id for s in dag.topological_order()]
    assert ordered == ["s1", "s2", "s3"]

    plan = dag.prepare_execution_plan(approved_steps=set())
    assert [p["status"] for p in plan] == ["READY", "READY", "PENDING_APPROVAL"]

    plan_approved = dag.prepare_execution_plan(approved_steps={"s3"})
    assert [p["status"] for p in plan_approved] == ["READY", "READY", "READY"]


def test_dag_rejects_cycle_fail_closed():
    dag = CompositeWorkflowDAG(
        [
            DAGStep(step_id="a", action="x", depends_on=["b"]),
            DAGStep(step_id="b", action="y", depends_on=["a"]),
        ]
    )
    with pytest.raises(CycleDetectedError):
        dag.topological_order()


@pytest.mark.asyncio
async def test_dispatch_chat_to_orchestrator_zero_guessing_and_delegation():
    ctx = UniversalSessionContext(
        session_id="sess-n3",
        tenant_id="t-n3",
        user_id="u-n3",
        project_id="proj-1",
        active_revision="Rev-3",
        expected_revision=3,
    )

    # Zero-guessing when system_data missing
    missing = await dispatch_chat_to_orchestrator(prompt="Run load flow", context=ctx)
    assert missing["orchestrated"] is False
    assert "INSUFFICIENT_DATA" in missing["reason"]

    # Delegates to ChiefEngineeringOrchestrator when explicit inputs provided
    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        new=AsyncMock(return_value={"status": "completed", "converged": True}),
    ):
        res = await dispatch_chat_to_orchestrator(
            prompt="Run load flow",
            context=ctx,
            study_type="load_flow",
            system_data={"buses": [{"id": "B1", "nominal_kv": 13.8}]},
        )
    assert res["orchestrated"] is True
    assert res["active_revision"] == "Rev-3"
    assert res["result"]["converged"] is True
