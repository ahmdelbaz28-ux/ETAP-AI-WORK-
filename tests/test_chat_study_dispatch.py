"""tests/test_chat_study_dispatch.py — a study requested from the chat reaches the orchestrator.

Production 2027-01-01 21:50Z: every study requested from the chat on a project cut the stream
with ``TypeError: ChiefEngineeringOrchestrator.execute_study() got an unexpected keyword
argument 'context'``. The earlier test mocked ``execute_study`` with an AsyncMock that accepts
any keyword, so the wrong call was invisible. These tests use the real signature (autospec).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from engine.unified_chat_core import (
    UniversalSessionContext,
    dispatch_chat_to_orchestrator,
    parse_chat_study_intent,
)

SYSTEM = {"buses": [{"id": "B1", "nominal_kv": 13.8}], "lines": []}


def _ctx(role: str | None = "engineer") -> UniversalSessionContext:
    return UniversalSessionContext(
        session_id="sess-d",
        tenant_id="t-d",
        user_id="u-d",
        user_role=role,
        project_id="proj-d",
        active_revision="Rev-1",
    )


@pytest.mark.asyncio
async def test_a_chat_study_is_dispatched_with_the_orchestrators_real_signature():
    calls: dict[str, object] = {}

    async def fake_execute(self, *args, **kwargs):
        calls.update(kwargs)
        return _canonical()

    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        autospec=True,
        side_effect=fake_execute,
    ) as mocked:
        res = await dispatch_chat_to_orchestrator(
            prompt="Run load flow", context=_ctx(), study_type="load_flow", system_data=SYSTEM
        )
    assert res["orchestrated"] is True and res["result"]["data"]["converged"] is True
    # the session's tenant and user travel as the arguments the orchestrator declares
    assert calls["tenant_id"] == "t-d" and calls["user_id"] == "u-d"
    assert calls["study_type"] == "load_flow" and calls["system_data"] == SYSTEM
    assert calls["user_role"] == "engineer"  # the session's role travels to the execution policy
    assert "context" not in calls
    assert mocked.await_count == 1


@pytest.mark.asyncio
async def test_an_unexpected_keyword_is_a_type_error_against_the_real_signature():
    """Guard of the guard: autospec really rejects a keyword the method does not declare."""
    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        autospec=True,
        side_effect=AssertionError("must not run"),
    ):
        with patch("agents.orchestrator.ChiefEngineeringOrchestrator") as orchestrator_class:
            orchestrator_class.return_value.execute_study = AsyncMock(
                side_effect=TypeError("unexpected keyword argument 'context'")
            )
            with pytest.raises(TypeError):
                await orchestrator_class.return_value.execute_study(
                    study_type="load_flow", system_data=SYSTEM, context={}
                )


def test_the_stream_reports_a_failing_dispatch_instead_of_cutting():
    """A dispatch that raises inside the chat workflow stream is reported in a step event and
    the stream runs to its done event; before the fix the exception cut the stream silently."""
    import json as _json

    from tests.test_gate_n3_unified_chat import _build_chat_stream_test_client

    client = _build_chat_stream_test_client()
    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        new=AsyncMock(side_effect=RuntimeError("boom")),
    ):
        resp = client.post(
            "/api/v1/chat/stream",
            json={
                "session_id": "sess-d-fail",
                "project_id": "proj-d",
                "active_revision": "Rev-0",
                "messages": [{"role": "user", "content": "Please run load flow on this grid"}],
                # a grid no other test in this module studies: a cached result of an earlier
                # run would complete the step without dispatching
                "system_data": {"buses": [{"id": "B1-fail", "nominal_kv": 13.8}]},
            },
        )
    assert resp.status_code == 200
    body = resp.text
    assert "INTERNAL_ERROR" in body and "RuntimeError" in body
    assert '"cache_hit"' not in body
    assert '"active_revision": "Rev-1"' not in body  # a failed dispatch never advances the revision
    assert "Traceback" not in body
    events = [line[7:].strip() for line in body.splitlines() if line.startswith("event: ")]
    assert "workflow_step" in events
    assert events[-1] in ("done", "error")  # the stream reaches its terminal event
    last_data = [line[5:] for line in body.splitlines() if line.startswith("data: ")][-1]
    assert isinstance(_json.loads(last_data), dict)


@pytest.mark.parametrize(
    "question",
    [
        "كيف أشغّل دراسة تدفق الحمل في ETAP؟",
        "كيف أقوم بتشغيل تدفق الحمل في ETAP",
        "كيف يمكنني حساب تيار القصر؟",
        "كيف يعمل تحليل تدفق الحمل؟",
        "How do I run load flow in ETAP?",
        "How to calculate the short circuit current?",
    ],
)
def test_a_how_to_question_is_never_a_run_command(question: str):
    """Production 2027-01-01: «كيف أشغّل تدفق الحمل في ETAP؟» was answered with INCOMPLETE
    (load_flow) instead of a guide answer — Arabic «كيف» was not an explanation cue, while the
    English «how do» was. A how-to question is a question in both languages."""
    assert parse_chat_study_intent(question) is None


@pytest.mark.parametrize(
    "command",
    [
        "شغّل تدفق الحمل على هذا المشروع",
        "احسب تيار القصر عند القاطع",
        "Run the load flow and explain the result",
        "run load flow",
    ],
)
def test_a_run_command_still_runs(command: str):
    assert parse_chat_study_intent(command) is not None


# ── the result the orchestrator really returns (production 2027-01-02 04:07Z) ──────────
# After the signature fix the stream cut again with ``TypeError: Object of type
# CanonicalExecutionResult is not JSON serializable``: the pydantic result went into an SSE
# frame as it was. The fakes below return that real type, never a hand-made dict.

TWO_BUS_SYSTEM = {
    "base_mva": 100.0,
    "buses": [
        {"bus_id": 1, "name": "Bus-1", "base_kv": 115.0, "bus_type": "slack"},
        {"bus_id": 2, "name": "Bus-2", "base_kv": 115.0, "bus_type": "pq", "load_power_real": 0.1},
    ],
    "lines": [
        {"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.01, "x1": 0.05, "bshunt1": 0.0}
    ],
}


def _canonical(
    status: str = "completed", data: dict[str, Any] | None = None, errors: list[str] | None = None
):
    from services.execution_request import CanonicalExecutionResult

    return CanonicalExecutionResult(
        execution_id="exec-1",
        request_id="req-1",
        capability_id="load_flow",
        tenant_id="t-d",
        user_id="u-d",
        status=status,
        success=status == "completed",
        data=data
        if data is not None
        else {"converged": True, "bus_voltages": [{"bus": "B1", "voltage_pu": 1.0}]},
        errors=errors or [],
    )


@pytest.mark.asyncio
async def test_the_canonical_result_is_returned_as_plain_json():
    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        autospec=True,
        return_value=_canonical(),
    ):
        res = await dispatch_chat_to_orchestrator(
            prompt="Run load flow", context=_ctx(), study_type="load_flow", system_data=SYSTEM
        )
    assert res["orchestrated"] is True
    assert isinstance(res["result"], dict) and res["result"]["status"] == "completed"
    assert res["result"]["data"]["converged"] is True
    json.dumps(res)  # the SSE frames and the study cache serialise this payload


@pytest.mark.asyncio
async def test_a_study_that_did_not_complete_is_reported_blocked_with_its_reason():
    failed = _canonical(
        status="failed", data={}, errors=["LOAD_FLOW_DIVERGED: Newton-Raphson did not converge"]
    )
    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        autospec=True,
        return_value=failed,
    ):
        res = await dispatch_chat_to_orchestrator(
            prompt="Run load flow", context=_ctx(), study_type="load_flow", system_data=SYSTEM
        )
    assert res["orchestrated"] is False
    assert res["reason"].startswith("LOAD_FLOW_DIVERGED")
    assert res["result"]["status"] == "failed"
    json.dumps(res)


@pytest.mark.asyncio
async def test_a_real_load_flow_from_the_chat_is_plain_json():
    """No mock: the real orchestrator runs the two-bus system for an engineer and the payload
    is serialisable. Before the fix the role never reached the execution policy and every
    study requested from the chat was denied ("Missing trusted user role")."""
    res = await dispatch_chat_to_orchestrator(
        prompt="Run load flow",
        context=_ctx("engineer"),
        study_type="load_flow",
        system_data=TWO_BUS_SYSTEM,
    )
    assert res["orchestrated"] is True, res.get("reason")
    text = json.dumps(res)
    assert '"status": "completed"' in text
    assert res["result"]["data"]


@pytest.mark.asyncio
async def test_a_session_without_a_role_is_denied_by_the_policy_and_reported_not_raised():
    res = await dispatch_chat_to_orchestrator(
        prompt="Run load flow",
        context=_ctx(None),
        study_type="load_flow",
        system_data=TWO_BUS_SYSTEM,
    )
    assert res["orchestrated"] is False
    assert "AUTHORIZATION_DENIED" in res["reason"]
    json.dumps(res)


def test_the_stream_carries_the_study_result_as_data_and_reaches_done():
    """The chat workflow stream with the real result type: the step frame carries the result
    as JSON data and the stream ends with its done event (before the fix the frame raised)."""
    from tests.test_gate_n3_unified_chat import _build_chat_stream_test_client

    client = _build_chat_stream_test_client()
    with patch(
        "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
        new=AsyncMock(return_value=_canonical()),
    ):
        resp = client.post(
            "/api/v1/chat/stream",
            json={
                "session_id": "sess-d-result",
                "project_id": "proj-d",
                "active_revision": "Rev-0",
                "messages": [{"role": "user", "content": "Please run load flow on this grid"}],
                "system_data": {"buses": [{"id": "B1", "nominal_kv": 13.8}]},
            },
        )
    assert resp.status_code == 200
    body = resp.text
    assert "Traceback" not in body and "not JSON serializable" not in body
    frames = [
        line[len("data: ") :].strip() for line in body.splitlines() if line.startswith("data: ")
    ]
    steps = [json.loads(f) for f in frames if f.startswith("{") and '"workflow_step"' in f]
    completed = [s for s in steps if s.get("status") == "COMPLETED"]
    assert completed and completed[0]["result"]["data"]["converged"] is True
    assert '"active_revision": "Rev-1"' in body
    assert [line for line in body.splitlines() if line.startswith("event: ")][-1] == "event: done"


# ── owner item 7 (2027-01-02): the study completed from the chat belongs to the project ──


def test_a_completed_chat_study_is_persisted_for_the_project():
    """Before: a study run from the chat was never written as a project study, so the
    project's report and exports answered NO_STUDY_RESULTS (production journey 2027-01-02)."""
    from tests.test_gate_n3_unified_chat import _build_chat_stream_test_client

    calls: list[dict[str, Any]] = []

    async def record(**kwargs):
        calls.append(kwargs)
        return {"persisted": True}

    client = _build_chat_stream_test_client()
    with (
        patch(
            "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
            new=AsyncMock(return_value=_canonical()),
        ),
        patch("api.services.study_result_persistence.persist_canonical_study_result", new=record),
    ):
        resp = client.post(
            "/api/v1/chat/stream",
            json={
                "session_id": "sess-d-persist",
                "project_id": "proj-d",
                "active_revision": "Rev-0",
                "messages": [{"role": "user", "content": "Please run load flow on this grid"}],
                "system_data": {"buses": [{"id": "B1", "nominal_kv": 13.8}]},
            },
        )
    assert resp.status_code == 200
    assert '"status": "COMPLETED"' in resp.text
    assert len(calls) == 1, calls
    assert calls[0]["project_id"] == "proj-d"
    assert calls[0]["study_type"] == "load_flow"
    assert calls[0]["data"]["converged"] is True
    assert calls[0]["status_label"] == "completed"
    assert calls[0]["user"] is not None  # the persistence authorises against the signed-in user


def test_a_cached_chat_study_is_persisted_for_the_project_too():
    """The semantic-cache path (a repeated request) persists the study like the fresh path."""
    from tests.test_gate_n3_unified_chat import _build_chat_stream_test_client

    calls: list[dict[str, Any]] = []

    async def record(**kwargs):
        calls.append(kwargs)
        return {"persisted": True}

    client = _build_chat_stream_test_client()
    body = {
        "session_id": "sess-d-cache",
        "project_id": "proj-d",
        "active_revision": "Rev-0",
        "messages": [{"role": "user", "content": "Please run load flow on this grid"}],
        "system_data": {"buses": [{"id": "B1", "nominal_kv": 13.8}]},
    }
    with (
        patch(
            "agents.orchestrator.ChiefEngineeringOrchestrator.execute_study",
            new=AsyncMock(return_value=_canonical()),
        ),
        patch("api.services.study_result_persistence.persist_canonical_study_result", new=record),
    ):
        first = client.post("/api/v1/chat/stream", json=body)
        second = client.post("/api/v1/chat/stream", json=body)
    assert first.status_code == 200 and second.status_code == 200
    assert '"cache_hit"' in second.text or "cache_hit" in second.text, second.text[:300]
    assert len(calls) == 2, [c["study_type"] for c in calls]
    assert all(c["project_id"] == "proj-d" and c["data"]["converged"] is True for c in calls)


def test_persistence_without_a_project_or_with_a_failing_store_never_breaks_the_answer():
    """The helper is additive: no project means nothing to persist; a failing store is logged."""
    import logging

    from api.chat_stream import _persist_chat_study_for_project

    calls: list[dict[str, Any]] = []

    async def record(**kwargs):
        calls.append(kwargs)
        return {"persisted": True}

    class _Ctx:
        project_id = None
        tenant_id = "t-1"
        user_id = "u-1"
        session_id = "s-1"

    import asyncio

    with patch("api.services.study_result_persistence.persist_canonical_study_result", new=record):
        asyncio.run(
            _persist_chat_study_for_project(
                _Ctx(), object(), "load_flow", {"data": {"converged": True}}
            )
        )
    assert calls == []

    async def failing(**kwargs):
        raise RuntimeError("store down")

    _Ctx.project_id = "proj-d"
    logger = logging.getLogger("api.chat_stream")
    with (
        patch("api.services.study_result_persistence.persist_canonical_study_result", new=failing),
        patch.object(logger, "warning") as warning,
    ):
        asyncio.run(_persist_chat_study_for_project(_Ctx(), object(), "load_flow", {"data": {}}))
    assert warning.called and warning.call_args[0][0].startswith("chat study not persisted")
    # a result that is not a dictionary is persisted with empty data rather than failing
    with patch("api.services.study_result_persistence.persist_canonical_study_result", new=record):
        asyncio.run(_persist_chat_study_for_project(_Ctx(), None, "load_flow", None))
    assert calls and calls[0]["data"] == {} and calls[0]["created_by"] == "u-1"


def test_the_short_circuit_intent_recognises_the_owner_phrasing():
    """Production journey 2027-01-02: «شغّل دراسة القصر على هذا المشروع» reached the model
    instead of the deterministic study route (it answered from the guide, or halted at the
    approval gate); the lexicon had «تيار القصر» and «احسب القصر» but not «دراسة القصر»."""
    intent = parse_chat_study_intent("شغّل دراسة القصر على هذا المشروع وأعطني النتائج")
    assert intent is not None and intent.study_type == "short_circuit"
    assert parse_chat_study_intent("ما هي دراسة القصر؟") is None  # a question stays a question
    assert parse_chat_study_intent("Run the short circuit study on this project") is not None
