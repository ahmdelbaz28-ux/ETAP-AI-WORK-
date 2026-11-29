"""Tests for Stage 3 C-02 dead-code connections and DEAD_CODE_REGISTER governance."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent


# ── 1. core/bootstrap.py -> precheck_deployment_environment, set_app_info, aclose_all ──


def test_bootstrap_wires_precheck_deployment_environment(monkeypatch):
    """_validate_environment() must execute precheck_deployment_environment (HF fail-closed)."""
    from core.bootstrap import _validate_environment

    monkeypatch.setenv("SPACE_ID", "ahmdelbaz28/AhmedETAP-Platform")
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)

    with pytest.raises(RuntimeError):
        _validate_environment()


@pytest.mark.asyncio
async def test_bootstrap_lifespan_wires_app_info_and_aclose_all(monkeypatch):
    """lifespan() must populate app_info metric on startup and await integrations.aclose_all on shutdown."""
    monkeypatch.setenv("ENGINEERING_SERVICE_CACHE_DISABLED", "true")
    monkeypatch.delenv("SPACE_ID", raising=False)
    monkeypatch.delenv("HF_SPACE_ID", raising=False)

    aclose_mock = AsyncMock(return_value=None)
    monkeypatch.setattr("integrations.aclose_all", aclose_mock)

    from core.bootstrap import lifespan
    from core.metrics import generate_metrics

    dummy_app = MagicMock()
    async with lifespan(dummy_app):
        metrics_text = generate_metrics().decode("utf-8", errors="ignore")
        assert "app_info" in metrics_text
        assert "ahmedetap-engineering-service" in metrics_text

    aclose_mock.assert_awaited_once()


# ── 2. api/health.py -> health_check_all & get_untraced_llm_call_count ────────


def test_health_platform_info_wires_integration_diagnostics(monkeypatch):
    """GET /api/v1/info reveals integration diagnostics ONLY to authenticated callers."""
    from fastapi import FastAPI

    from api.health import router as health_router

    app = FastAPI()
    app.include_router(health_router)

    @app.middleware("http")
    async def _trace_mw(request, call_next):
        request.state.trace_id = "test-c02-trace"
        return await call_next(request)

    monkeypatch.setattr("api.shared_handlers.rate_limiter.is_allowed", lambda _k: True)
    monkeypatch.setattr(
        "integrations.health_check_all",
        lambda: {"overall": "healthy", "integrations": {}, "version": "2.4.1"},
    )
    monkeypatch.setattr("integrations.langfuse_llm.get_untraced_llm_call_count", lambda: 7)

    with TestClient(app) as client:
        unauth = client.get("/api/v1/info")
        assert unauth.status_code == 200
        unauth_data = unauth.json()
        assert "integrations_status" not in unauth_data
        assert "untraced_llm_calls" not in unauth_data

        auth = client.get("/api/v1/info", headers={"Authorization": "Bearer dummy-c02-token"})
        assert auth.status_code == 200
        auth_data = auth.json()
        assert auth_data["integrations_status"] == "healthy"
        assert auth_data["untraced_llm_calls"] == 7


# ── 3. api/semantic_cache.py -> set_cache_entries ─────────────────────────────


@pytest.mark.asyncio
async def test_semantic_cache_wires_set_cache_entries():
    """SemanticCache.store() and .clear() must update the Prometheus skill_cache_entries gauge."""
    from prometheus_client import REGISTRY

    from api.semantic_cache import SemanticCache

    cache = SemanticCache(storage_path=None, ttl_seconds=60)
    cache.clear()
    val_after_clear = REGISTRY.get_sample_value("skill_cache_entries")
    assert val_after_clear == 0.0

    await cache.store(
        system_data={"buses": [{"id": 1, "base_kv": 11.0}]},
        parameters={"study_type": "load_flow"},
        agent_handle="load_flow_agent",
        result={"converged": True},
    )
    val_after_store = REGISTRY.get_sample_value("skill_cache_entries")
    assert val_after_store == 1.0

    cache.clear()
    assert REGISTRY.get_sample_value("skill_cache_entries") == 0.0


# ── 4. api/chat_stream.py -> record_validation_failure ────────────────────────


@pytest.mark.asyncio
async def test_chat_stream_wires_record_validation_failure(monkeypatch):
    """When chat_structured is enabled and response fails EngineerAnswer, record_validation_failure fires."""
    from prometheus_client import REGISTRY

    from api.chat_stream import ChatMessageIn, ProviderConfig, _chat_event_stream

    before = REGISTRY.get_sample_value(
        "skill_validation_failures_total", {"reason": "chat_structured_schema"}
    ) or 0.0

    monkeypatch.setattr(
        "api.feature_flags.is_strict_feature_enabled",
        lambda name: name == "chat_structured",
    )

    async def _fake_adapter(_client, _cfg, _body):
        yield "not valid json for EngineerAnswer"

    cfg = ProviderConfig(
        id="openai",
        api_key="sk-test-c02-dummy",
        base_url="http://localhost:1234",
        model="gpt-4o",
        api_type="openai",
    )

    with patch.dict("api.chat_stream._UPSTREAM_ADAPTERS", {"openai": _fake_adapter}):
        events = []
        async for chunk in _chat_event_stream(
            "s-c02",
            [ChatMessageIn(role="user", content="Analyze bus 1")],
            cfg,
        ):
            events.append(chunk)

    after = REGISTRY.get_sample_value(
        "skill_validation_failures_total", {"reason": "chat_structured_schema"}
    ) or 0.0
    assert after == before + 1.0

    done_lines = [e for e in events if "event: done" in e]
    assert len(done_lines) == 1
    data_line = next(line for line in done_lines[0].splitlines() if line.startswith("data: "))
    payload = json.loads(data_line[len("data: "):])
    assert payload["structured"] is False


# ── 5. api/export.py -> build_iec60909_benchmark_system ───────────────────────


@pytest.mark.asyncio
async def test_export_wires_build_iec60909_benchmark_system():
    """_get_project_studies('iec-60909', ...) must solve and return the 4-bus IEC 60909 benchmark."""
    from api.export import _get_project_studies

    studies = await _get_project_studies("iec-60909", db=None)  # type: ignore[arg-type]
    assert len(studies) >= 1
    results = studies[0].results
    assert sorted(results["bus_voltages"].keys()) == ["Bus 1", "Bus 2", "Bus 3", "Bus 4"]
    assert results["bus_voltages"]["Bus 1"]["nominal_kv"] == pytest.approx(110.0)
    assert results["bus_voltages"]["Bus 4"]["nominal_kv"] == pytest.approx(0.4)
    assert results["fault_currents"]["Bus 2"]["ik_ss"] is not None
    assert results["fault_currents"]["Bus 2"]["ik_ss"] > 0


# ── 6. agents/cable_sizing_agent.py -> awg_to_mm2 & mm2_to_nearest_awg ────────


@pytest.mark.asyncio
async def test_cable_sizing_wires_awg_unit_converters():
    """CableSizingAgent connects awg_to_mm2 (input) and mm2_to_nearest_awg (recommendation) fail-closed."""
    from agents.cable_sizing_agent import CableSizingAgent
    from agents.models import AgentStatus, EngineeringTask, StudyType

    agent = CableSizingAgent()

    # 1) Explicit AWG size resolves cleanly via core.units.awg_to_mm2 without guessing
    task_valid = EngineeringTask(
        task_id="c02-cable-awg",
        description="Cable sizing AWG conversion verification",
        study_types=[StudyType.LOAD_FLOW],
        parameters={
            "analysis_type": "short_circuit",
            "awg_size": "4/0 AWG",
            "fault_current_kA": 10.0,
            "conductor_material": "Cu",
            "insulation": "XLPE",
        },
    )
    res_ok = await agent.execute(task_valid)
    assert res_ok.status == AgentStatus.COMPLETED
    assert res_ok.data["short_circuit"]["cross_section_mm2"] == pytest.approx(107.2)
    assert res_ok.data["short_circuit"]["adequate"] is True

    # 2) Recommendation output exposes nearest AWG equivalent via core.units.mm2_to_nearest_awg
    rec = agent.recommend_cable(load_current_A=120.0, cable_length_m=60.0, system_voltage_V=400.0)
    assert "recommended_awg_equivalent" in rec
    assert isinstance(rec["recommended_awg_equivalent"], str) and rec["recommended_awg_equivalent"]

    # 3) Unrecognized AWG size must still fail closed (INSUFFICIENT_ENGINEERING_INPUT)
    task_bad = EngineeringTask(
        task_id="c02-cable-bad-awg",
        description="Cable sizing invalid AWG fail-closed verification",
        study_types=[StudyType.LOAD_FLOW],
        parameters={
            "analysis_type": "ampacity",
            "awg_size": "NOT-AN-AWG",
        },
    )
    res_bad = await agent.execute(task_bad)
    assert res_bad.status == AgentStatus.FAILED
    assert res_bad.data["error_code"] == "INSUFFICIENT_ENGINEERING_INPUT"


# ── 7. DEAD_CODE_REGISTER & # REGISTERED-IDLE annotations governance ─────────


def test_dead_code_register_completeness_and_zero_deletions():
    """DEAD_CODE_REGISTER.md must exist, record all 137 candidates, and mark idle helpers."""
    reg_path = REPO_ROOT / "docs" / "DEAD_CODE_REGISTER.md"
    assert reg_path.exists()
    content = reg_path.read_text(encoding="utf-8")
    assert "**12**" in content
    assert "**137**" in content
    assert "| **Deleted (`Rule G3`)** | **0** |" in content

    for rel in [
        "core/retry.py",
        "core/tracing.py",
        "api/pe_stamp.py",
        "services/email_service.py",
        "fault_analysis/ieee1584_database.py",
    ]:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "# REGISTERED-IDLE:" in text, f"Missing # REGISTERED-IDLE: annotation in {rel}"


def test_study_executor_wires_create_span_and_canonical_attributes(monkeypatch):
    """C-02 v2.0: StudyExecutor.execute_native wraps execution in OTel span + canonical attrs."""
    from services.execution_request import ExecutionRequest
    from services.study_executor import StudyExecutor

    recorded: dict[str, object] = {}

    class _DummySpan:
        def end(self) -> None:
            recorded["ended"] = True

    dummy_span = _DummySpan()

    def _fake_create_span(name: str, attributes=None, **_kwargs):
        recorded["span_name"] = name
        recorded["init_attrs"] = dict(attributes or {})
        return dummy_span

    def _fake_record_attrs(span, **kwargs):
        recorded["span_obj"] = span
        recorded["canonical_attrs"] = kwargs

    monkeypatch.setattr("services.study_executor.create_span", _fake_create_span)
    monkeypatch.setattr("services.study_executor.record_canonical_execution_attributes", _fake_record_attrs)

    executor = StudyExecutor()
    monkeypatch.setattr(
        executor,
        "_dispatch",
        lambda *_a, **_kw: {"converged": True, "bus_voltages": {"B1": {"v_pu": 1.0}}},
    )
    req = ExecutionRequest(
        capability_id="load_flow",
        tenant_id="tenant-c02",
        user_id="user-c02",
        parameters={},
    )
    res = executor.execute_native(req)
    assert res.success is True
    assert recorded["span_name"] == "study.execute_native"
    assert recorded["ended"] is True
    assert recorded["span_obj"] is dummy_span
    assert recorded["canonical_attrs"]["capability_id"] == "load_flow"
    assert recorded["canonical_attrs"]["status"] == "completed"
