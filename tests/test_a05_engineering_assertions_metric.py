"""Tests for A-05: Prometheus engineering_assertions_failed_total metric and SSE done payload."""

from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock, patch

import pytest

from api.chat_stream import ChatMessageIn, ProviderConfig, _chat_event_stream
from copilot.ai.engineering_assertions import validate_fallback_output
from core.metrics import ENGINEERING_ASSERTIONS_FAILED_TOTAL


def _extract_done_event(events: list[str]) -> dict:
    for ev in events:
        if ev.startswith("event: done"):
            for line in ev.splitlines():
                if line.startswith("data:"):
                    return json.loads(line.split(":", 1)[1].strip())
    raise AssertionError("No done event found")


def test_validate_fallback_output_increments_prometheus_metric_on_failure():
    before = ENGINEERING_ASSERTIONS_FAILED_TOTAL.labels(study_type="load_flow")._value.get()

    is_safe, summary = validate_fallback_output(
        "load_flow",
        {"bus_voltages": {"Bus1": 4.0}, "nominal_voltage_kv": 13.8},
        strict_mode=False,
    )
    after = ENGINEERING_ASSERTIONS_FAILED_TOTAL.labels(study_type="load_flow")._value.get()

    assert is_safe is False
    assert summary["failed"] >= 1
    assert after == before + 1


@pytest.mark.asyncio
async def test_chat_stream_emits_assertion_failure_and_increments_metric():
    before = ENGINEERING_ASSERTIONS_FAILED_TOTAL.labels(study_type="load_flow")._value.get()
    messages = [ChatMessageIn(role="user", content="Run load flow")]
    cfg = ProviderConfig(
        id="openai",
        model="gpt-4o",
        api_key="sk-a05-metric-test-1234",
        base_url="https://api.openai.com/v1",
    )

    bad_answer = json.dumps(
        {
            "title": "Load Flow",
            "summary": "Collapsed bus voltage",
            "status": "complete",
            "study_type": "load_flow",
            "findings": [],
            "parameters": {"bus_voltages": {"Bus1": 0.35}},
            "standards_referenced": ["IEEE 3002.2"],
            "recommendations": [],
            "confidence": 0.9,
        }
    )

    async def fake_adapter(client, provider_cfg, body):
        yield bad_answer

    with patch.dict(os.environ, {"FEATURE_FLAG_CHAT_STRUCTURED": "1"}):
        with patch.dict("api.chat_stream._UPSTREAM_ADAPTERS", {"openai": fake_adapter}):
            with patch("api.chat_stream._build_http_client") as mock_client:
                mock_client.return_value.__aenter__ = AsyncMock()
                mock_client.return_value.__aexit__ = AsyncMock(return_value=False)
                events = [ev async for ev in _chat_event_stream("sess-a05-bad", messages, cfg)]

    done = _extract_done_event(events)
    after = ENGINEERING_ASSERTIONS_FAILED_TOTAL.labels(study_type="load_flow")._value.get()
    assert done["structured"] is True
    assert done["assertion_passed"] is False
    assert isinstance(done["assertion_summary"], dict)
    assert done["assertion_summary"]["failed"] >= 1
    assert after == before + 1


@pytest.mark.asyncio
async def test_chat_stream_emits_assertion_passed_when_parameters_valid():
    before = ENGINEERING_ASSERTIONS_FAILED_TOTAL.labels(study_type="load_flow")._value.get()
    messages = [ChatMessageIn(role="user", content="Check valid bus voltage")]
    cfg = ProviderConfig(
        id="openai",
        model="gpt-4o",
        api_key="sk-a05-pass-test-1234",
        base_url="https://api.openai.com/v1",
    )

    ok_answer = json.dumps(
        {
            "title": "Load Flow",
            "summary": "Normal nominal voltage",
            "status": "complete",
            "study_type": "load_flow",
            "findings": [],
            "parameters": {"bus_voltages": {"Bus1": 1.01}},
            "standards_referenced": ["IEEE 3002.2"],
            "recommendations": [],
            "confidence": 0.98,
        }
    )

    async def fake_adapter(client, provider_cfg, body):
        yield ok_answer

    with patch.dict(os.environ, {"FEATURE_FLAG_CHAT_STRUCTURED": "1"}):
        with patch.dict("api.chat_stream._UPSTREAM_ADAPTERS", {"openai": fake_adapter}):
            with patch("api.chat_stream._build_http_client") as mock_client:
                mock_client.return_value.__aenter__ = AsyncMock()
                mock_client.return_value.__aexit__ = AsyncMock(return_value=False)
                events = [ev async for ev in _chat_event_stream("sess-a05-ok", messages, cfg)]

    done = _extract_done_event(events)
    after = ENGINEERING_ASSERTIONS_FAILED_TOTAL.labels(study_type="load_flow")._value.get()
    assert done["structured"] is True
    assert done["assertion_passed"] is True
    assert done["assertion_summary"]["failed"] == 0
    assert after == before


@pytest.mark.asyncio
async def test_chat_stream_empty_parameters_must_not_pass_p1f():
    """P1-F (launch remediation): empty parameters must NOT yield passed —
    an answer without checkable engineering parameters is UNVALIDATED."""
    messages = [ChatMessageIn(role="user", content="Answer without parameters")]
    cfg = ProviderConfig(
        id="openai",
        model="gpt-4o",
        api_key="sk-a05-empty-test-1234",
        base_url="https://api.openai.com/v1",
    )
    empty_answer = json.dumps(
        {
            "title": "Generic answer",
            "summary": "No engineering parameters to validate",
            "status": "complete",
            "study_type": "load_flow",
            "findings": [],
            "parameters": {},
            "standards_referenced": ["IEEE 3002.2"],
            "recommendations": [],
            "confidence": 0.9,
        }
    )

    async def fake_adapter(client, provider_cfg, body):
        yield empty_answer

    with patch.dict(os.environ, {"FEATURE_FLAG_CHAT_STRUCTURED": "1"}):
        with patch.dict("api.chat_stream._UPSTREAM_ADAPTERS", {"openai": fake_adapter}):
            with patch("api.chat_stream._build_http_client") as mock_client:
                mock_client.return_value.__aenter__ = AsyncMock()
                mock_client.return_value.__aexit__ = AsyncMock(return_value=False)
                events = [ev async for ev in _chat_event_stream("sess-a05-empty", messages, cfg)]

    done = _extract_done_event(events)
    assert done["structured"] is True
    assert done["assertion_passed"] is False
    assert done["answer_unvalidated"] is True
    assert done["assertion_summary"]["total_checks"] == 0


@pytest.mark.asyncio
async def test_chat_stream_critical_failure_marks_unvalidated_and_strips_parameters_p1f():
    """P1-F: a numeric answer failing critical assertions in STRICT mode is
    marked UNVALIDATED and its numeric parameter block is stripped."""
    messages = [ChatMessageIn(role="user", content="Check bus voltage with bad values")]
    cfg = ProviderConfig(
        id="openai",
        model="gpt-4o",
        api_key="sk-a05-crit-test-1234",
        base_url="https://api.openai.com/v1",
    )
    bad_answer = json.dumps(
        {
            "title": "Load Flow",
            "summary": "Out-of-physics voltage claim",
            "status": "complete",
            "study_type": "load_flow",
            "findings": [],
            "parameters": {"bus_voltages": {"Bus1": 5.55}},
            "standards_referenced": ["IEEE 3002.2"],
            "recommendations": [],
            "confidence": 0.9,
        }
    )

    async def fake_adapter(client, provider_cfg, body):
        yield bad_answer

    with patch.dict(os.environ, {"FEATURE_FLAG_CHAT_STRUCTURED": "1"}):
        with patch.dict("api.chat_stream._UPSTREAM_ADAPTERS", {"openai": fake_adapter}):
            with patch("api.chat_stream._build_http_client") as mock_client:
                mock_client.return_value.__aenter__ = AsyncMock()
                mock_client.return_value.__aexit__ = AsyncMock(return_value=False)
                events = [ev async for ev in _chat_event_stream("sess-a05-crit", messages, cfg)]

    done = _extract_done_event(events)
    assert done["structured"] is True
    assert done["assertion_passed"] is False
    assert done["assertion_summary"]["has_critical_failures"] is True
    assert done["answer_unvalidated"] is True
    assert done.get("parameters_stripped") is True
