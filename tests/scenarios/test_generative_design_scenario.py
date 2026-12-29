"""Scenario tests for Generative Design Agent (End-to-End & Cross-Agent Validation)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.design_agent import DesignAgent
from agents.models import AgentStatus, EngineeringTask, StudyType


@pytest.mark.asyncio
async def test_generative_design_happy_path_132_33kv(monkeypatch: pytest.MonkeyPatch):
    """Happy path: complete 132/33 kV 40 MVA N-1 4-feeder inputs yield verified topology."""
    monkeypatch.setenv("FEATURE_FLAG_GENERATIVE_DESIGN", "true")
    agent = DesignAgent()
    task = EngineeringTask(
        task_id="gd-happy-001",
        description="Design 132/33 kV 40 MVA N-1 distribution substation with 4 feeders",
        study_types=[StudyType.GENERATIVE_DESIGN],
        parameters={
            "primary_voltage_kv": 132.0,
            "secondary_voltage_kv": 33.0,
            "total_load_mva": 40.0,
            "growth_margin_pct": 20.0,
            "diversity_factor": 0.85,
            "redundancy": "N-1",
            "num_feeders": 4,
            "pcc_fault_mva": 2500.0,
        },
    )

    result = await agent.execute(task)
    assert result.status == AgentStatus.COMPLETED
    assert result.validation_status is True
    assert not result.validation_errors

    summary = result.data["summary"]
    assert summary["status"] == "success"
    assert summary["transformer_count"] == 2
    assert summary["transformer_mva_each"] >= 40.0
    assert summary["num_feeders"] == 4
    assert summary["overall_valid"] is True

    topology = result.data["topology"]
    assert "Double-bus" in topology["bus_configuration"]
    assert len(topology["transformers"]) == 2
    assert topology["switchgear"]["num_feeders"] == 4
    assert topology["switchgear"]["short_circuit_breaking_ka"] >= 16.0
    assert topology["protection_scheme"]["transformer_differential_87t"] is True

    validations = result.data["validations"]
    assert validations["overall_valid"] is True
    assert validations["short_circuit"]["validation_status"] is True
    assert validations["short_circuit"]["secondary_bus_fault_ka"] > 0.0
    # Review item 2: the simplified arc flash model is quarantined — the cross-check reports the
    # block instead of a value and is listed under blocked_checks (never counted as passed).
    assert validations["arc_flash"]["status"] == "blocked"
    assert validations["arc_flash"]["validation_status"] is False
    assert validations["arc_flash"]["incident_energy_cal_cm2"] is None
    assert validations["blocked_checks"] == ["arc_flash"]
    assert validations["cable_sizing"]["validation_status"] is True
    assert validations["protection_coordination"]["validation_status"] is True


@pytest.mark.asyncio
async def test_generative_design_missing_parameters_returns_failed_with_missing_fields(
    monkeypatch: pytest.MonkeyPatch,
):
    """Missing mandatory inputs fail closed with explicit missing_fields and zero guessing."""
    monkeypatch.setenv("FEATURE_FLAG_GENERATIVE_DESIGN", "true")
    agent = DesignAgent()
    task = EngineeringTask(
        task_id="gd-missing-001",
        description="Incomplete substation design request",
        study_types=[StudyType.GENERATIVE_DESIGN],
        parameters={"primary_voltage_kv": 132.0},
    )

    result = await agent.execute(task)
    assert result.status == AgentStatus.FAILED
    assert result.validation_status is False
    assert "missing_fields" in result.data
    assert set(result.data["missing_fields"]) == {"secondary_voltage_kv", "total_load_mva"}
    assert "Missing required design parameters" in result.validation_errors[0]


@pytest.mark.asyncio
async def test_generative_design_feature_flag_off_fails_closed(monkeypatch: pytest.MonkeyPatch):
    """When generative_design feature flag is OFF, agent fails closed with reason='flag_disabled'."""
    monkeypatch.setenv("FEATURE_FLAG_GENERATIVE_DESIGN", "false")
    agent = DesignAgent()
    task = EngineeringTask(
        task_id="gd-flag-off-001",
        description="Blocked substation design request",
        study_types=[StudyType.GENERATIVE_DESIGN],
        parameters={
            "primary_voltage_kv": 132.0,
            "secondary_voltage_kv": 33.0,
            "total_load_mva": 40.0,
        },
    )

    result = await agent.execute(task)
    assert result.status == AgentStatus.FAILED
    assert result.data["summary"]["reason"] == "flag_disabled"
    assert "Feature flag 'generative_design' is disabled" in result.validation_errors[0]


@pytest.mark.asyncio
async def test_generative_design_cross_agent_orchestrator_delegation(
    monkeypatch: pytest.MonkeyPatch,
):
    """ShortCircuit, CableSizing and ProtectionCoordination are invoked; ArcFlash is quarantined (not invoked)."""
    monkeypatch.setenv("FEATURE_FLAG_GENERATIVE_DESIGN", "true")

    from agents.arc_flash_agent import ArcFlashAgent
    from agents.cable_sizing_agent import CableSizingAgent
    from agents.registry import ProtectionCoordinationAgent, ShortCircuitAgent

    sc_real = ShortCircuitAgent()
    af_real = ArcFlashAgent()
    cs_real = CableSizingAgent()
    pc_real = ProtectionCoordinationAgent()

    sc_spy = AsyncMock(side_effect=sc_real.execute)
    af_spy = AsyncMock(side_effect=af_real.execute)
    cs_spy = AsyncMock(side_effect=cs_real.execute)
    pc_spy = AsyncMock(side_effect=pc_real.execute)

    sc_real.execute = sc_spy
    af_real.execute = af_spy
    cs_real.execute = cs_spy
    pc_real.execute = pc_spy

    mock_orch = MagicMock()
    mock_orch.agents = {
        "short_circuit": sc_real,
        "arc_flash": af_real,
        "cable_sizing": cs_real,
        "protection_coordination": pc_real,
    }

    agent = DesignAgent(orchestrator=mock_orch)
    task = EngineeringTask(
        task_id="gd-cross-001",
        description="Cross-agent verified 33/11 kV substation",
        study_types=[StudyType.GENERATIVE_DESIGN],
        parameters={
            "primary_voltage_kv": 33.0,
            "secondary_voltage_kv": 11.0,
            "total_load_mva": 20.0,
            "num_feeders": 4,
            "redundancy": "N-1",
        },
    )

    result = await agent.execute(task)
    assert result.status == AgentStatus.COMPLETED
    assert sc_spy.await_count == 1
    assert af_spy.await_count == 0  # review item 2: the simplified arc flash agent is never executed
    assert result.data["validations"]["arc_flash"]["status"] == "blocked"
    assert cs_spy.await_count == 1
    assert pc_spy.await_count == 1
    assert result.data["validations"]["cable_sizing"]["recommended_cross_section_mm2"] is not None
    assert result.data["validations"]["earth_grid"]["status"] == "skipped_missing_site_inputs"


@pytest.mark.asyncio
async def test_generative_design_optional_earth_grid_validation(monkeypatch: pytest.MonkeyPatch):
    """When explicit site soil & grid geometry are provided, EarthGridAgent runs IEEE 80 checks."""
    monkeypatch.setenv("FEATURE_FLAG_GENERATIVE_DESIGN", "true")
    agent = DesignAgent()
    task = EngineeringTask(
        task_id="gd-eg-001",
        description="Substation design with explicit IEEE 80 soil parameters",
        study_types=[StudyType.GENERATIVE_DESIGN],
        parameters={
            "primary_voltage_kv": 132.0,
            "secondary_voltage_kv": 33.0,
            "total_load_mva": 40.0,
            "num_feeders": 4,
            "soil_resistivity_ohm_m": 80.0,
            "grid_length_m": 50.0,
            "grid_width_m": 40.0,
            "fault_duration_s": 0.5,
        },
    )

    result = await agent.execute(task)
    assert result.status == AgentStatus.COMPLETED
    eg_val = result.data["validations"]["earth_grid"]
    assert eg_val["status"] == "completed"
    assert "details" in eg_val
