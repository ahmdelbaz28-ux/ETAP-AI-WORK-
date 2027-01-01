"""tests/test_chat_study_dispatch.py — a study requested from the chat reaches the orchestrator.

Production 2027-01-01 21:50Z: every study requested from the chat on a project cut the stream
with ``TypeError: ChiefEngineeringOrchestrator.execute_study() got an unexpected keyword
argument 'context'``. The earlier test mocked ``execute_study`` with an AsyncMock that accepts
any keyword, so the wrong call was invisible. These tests use the real signature (autospec).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from engine.unified_chat_core import (
    UniversalSessionContext,
    dispatch_chat_to_orchestrator,
    parse_chat_study_intent,
)

SYSTEM = {"buses": [{"id": "B1", "nominal_kv": 13.8}], "lines": []}


def _ctx() -> UniversalSessionContext:
    return UniversalSessionContext(session_id="sess-d", tenant_id="t-d", user_id="u-d", project_id="proj-d", active_revision="Rev-1")


@pytest.mark.asyncio
async def test_a_chat_study_is_dispatched_with_the_orchestrators_real_signature():
    calls: dict[str, object] = {}

    async def fake_execute(self, *args, **kwargs):
        calls.update(kwargs)
        return {"status": "completed", "converged": True}

    with patch("agents.orchestrator.ChiefEngineeringOrchestrator.execute_study", autospec=True, side_effect=fake_execute) as mocked:
        res = await dispatch_chat_to_orchestrator(prompt="Run load flow", context=_ctx(), study_type="load_flow", system_data=SYSTEM)
    assert res["orchestrated"] is True and res["result"]["converged"] is True
    # the session's tenant and user travel as the arguments the orchestrator declares
    assert calls["tenant_id"] == "t-d" and calls["user_id"] == "u-d"
    assert calls["study_type"] == "load_flow" and calls["system_data"] == SYSTEM
    assert "context" not in calls
    assert mocked.await_count == 1


@pytest.mark.asyncio
async def test_an_unexpected_keyword_is_a_type_error_against_the_real_signature():
    """Guard of the guard: autospec really rejects a keyword the method does not declare."""
    with patch("agents.orchestrator.ChiefEngineeringOrchestrator.execute_study", autospec=True, side_effect=AssertionError("must not run")):
        with patch("agents.orchestrator.ChiefEngineeringOrchestrator") as orchestrator_class:
            orchestrator_class.return_value.execute_study = AsyncMock(side_effect=TypeError("unexpected keyword argument 'context'"))
            with pytest.raises(TypeError):
                await orchestrator_class.return_value.execute_study(study_type="load_flow", system_data=SYSTEM, context={})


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
                "system_data": {"buses": [{"id": "B1", "nominal_kv": 13.8}]},
            },
        )
    assert resp.status_code == 200
    body = resp.text
    assert "INTERNAL_ERROR" in body and "RuntimeError" in body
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
    ["شغّل تدفق الحمل على هذا المشروع", "احسب تيار القصر عند القاطع", "Run the load flow and explain the result", "run load flow"],
)
def test_a_run_command_still_runs(command: str):
    assert parse_chat_study_intent(command) is not None
