"""tests/test_gate_n3_unified_chat.py — Gate N3 Unified Chat Core Verification."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from engine.unified_chat_core import (
    CompositeWorkflowDAG,
    CycleDetectedError,
    DAGStep,
    UniversalSessionContext,
    dispatch_chat_to_orchestrator,
)
from services.execution_request import CanonicalExecutionResult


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

    # Delegates to ChiefEngineeringOrchestrator when explicit inputs provided. The fake
    # returns the type the orchestrator really returns (CanonicalExecutionResult): a
    # hand-made dict hid the production "not JSON serializable" stream cut (2027-01-02).
    from services.execution_request import CanonicalExecutionResult

    canonical = CanonicalExecutionResult(
        execution_id="exec-n3",
        request_id="req-n3",
        capability_id="load_flow",
        tenant_id="t-n3",
        user_id="u-n3",
        data={"converged": True},
    )
    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        new=AsyncMock(return_value=canonical),
    ):
        res = await dispatch_chat_to_orchestrator(
            prompt="Run load flow",
            context=ctx,
            study_type="load_flow",
            system_data={"buses": [{"id": "B1", "nominal_kv": 13.8}]},
        )
    assert res["orchestrated"] is True
    assert res["active_revision"] == "Rev-3"
    assert isinstance(res["result"], dict) and res["result"]["data"]["converged"] is True
    json.dumps(res)


def _build_chat_stream_test_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.chat_stream import router as chat_router
    from api.dependencies import CurrentUser, get_current_user_from_header

    app = FastAPI()
    app.include_router(chat_router)
    app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
        user_id="eng-n3",
        username="eng-n3",
        email="eng-n3@etap.local",
        tenant_id="tenant-n3",
        role="engineer",
    )
    return TestClient(app)


def _canonical_result() -> CanonicalExecutionResult:
    """The type execute_study really returns (never a hand-made dict: see the dispatch test)."""
    from services.execution_request import CanonicalExecutionResult

    return CanonicalExecutionResult(
        execution_id="exec-n3",
        request_id="req-n3",
        capability_id="load_flow",
        tenant_id="t-n3",
        user_id="u-n3",
        data={"converged": True},
    )


def test_chat_stream_intercepts_study_intent_dispatches_and_streams_revision():
    client = _build_chat_stream_test_client()
    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        new=AsyncMock(return_value=_canonical_result()),
    ):
        resp = client.post(
            "/api/v1/chat/stream",
            json={
                "session_id": "sess-n3-live",
                "project_id": "proj-n3-live",
                "active_revision": "Rev-0",
                "messages": [{"role": "user", "content": "Please run load flow on this grid"}],
                "system_data": {"buses": [{"id": "B1", "nominal_kv": 13.8}]},
            },
        )
    assert resp.status_code == 200
    body = resp.text
    assert "event: workflow_step" in body
    assert "event: revision_update" in body
    assert '"active_revision": "Rev-1"' in body

    # Verify persistent AgentRunStore restores the completed run & revision after refresh
    restore = client.get(
        "/api/v1/chat/runs/current",
        params={"session_id": "sess-n3-live", "project_id": "proj-n3-live"},
    )
    assert restore.status_code == 200
    run_data = restore.json()["data"]
    assert run_data is not None
    assert run_data["active_revision"] == "Rev-1"
    assert run_data["status"] == "COMPLETED"
    assert run_data["steps"][0]["status"] == "COMPLETED"


def test_chat_stream_zero_guessing_returns_disambiguation_when_data_missing():
    client = _build_chat_stream_test_client()
    resp = client.post(
        "/api/v1/chat/stream",
        json={
            "session_id": "sess-n3-missing",
            "messages": [{"role": "user", "content": "احسب تيار القصر للشبكة"}],
        },
    )
    assert resp.status_code == 200
    body = resp.text
    assert "event: disambiguation" in body
    assert '"format": "Format B"' in body
    assert '"status": "INCOMPLETE"' in body


def test_chat_stream_dual_control_persists_pending_approval_across_refresh():
    client = _build_chat_stream_test_client()
    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        new=AsyncMock(return_value={"status": "completed", "converged": True}),
    ):
        resp = client.post(
            "/api/v1/chat/stream",
            json={
                "session_id": "sess-n3-dc",
                "project_id": "proj-n3-dc",
                "active_revision": "Rev-2",
                "messages": [{"role": "user", "content": "Please draw in etap after check"}],
                "system_data": {"buses": [{"id": "B1", "nominal_kv": 13.8}]},
            },
        )
    assert resp.status_code == 200
    assert "PENDING_APPROVAL" in resp.text

    restore = client.get(
        "/api/v1/chat/runs/current",
        params={"session_id": "sess-n3-dc", "project_id": "proj-n3-dc"},
    )
    assert restore.status_code == 200
    run_data = restore.json()["data"]
    assert run_data["status"] == "PENDING_APPROVAL"
    pending_steps = [s for s in run_data["steps"] if s["status"] == "PENDING_APPROVAL"]
    assert len(pending_steps) == 1
    assert pending_steps[0].get("pending_action_id")
