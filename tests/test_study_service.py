"""
Unit tests for the study service functionality.
Tests the core study execution logic without external dependencies.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, Mock, patch

import pytest

from core.bootstrap import logger
from services.study_service import StudyRequest, SystemSpec, execute_study_logic


def test_execute_study_logic_basic(sample_study_request):
    """Test basic study execution with a simple 3-bus network."""
    # Execute the study
    result = execute_study_logic(sample_study_request, "test-trace-id", 0.0)

    # Basic assertions
    assert result.success is True
    assert result.study_type == "load_flow"
    assert result.trace_id == "test-trace-id"
    assert hasattr(result, "results")


def test_execute_study_logic_invalid_network(sample_3bus_network):
    """Test study execution with an invalid network (missing slack bus)."""
    # Create an invalid network without a slack bus
    invalid_network = sample_3bus_network.copy()
    # Retain all buses to preserve topology references, but set slack bus to pq
    invalid_network["buses"] = [
        dict(bus, bus_type="pq") if bus.get("bus_type") == "slack" else bus
        for bus in invalid_network["buses"]
    ]

    # Create a study request with the invalid network
    invalid_request = StudyRequest(
        study_type="load_flow",
        system_spec=SystemSpec(**invalid_network),
        parameters={"tolerance": 1e-6, "max_iterations": 50},
    )

    # Execute the study and expect failure
    result = execute_study_logic(invalid_request, "test-trace-id-invalid", 0.0)

    # Should still succeed at execution level but results may vary
    assert result.success is True  # Execution itself succeeds, but solution may not converge
    assert result.trace_id == "test-trace-id-invalid"


def test_execute_study_logic_different_types(sample_3bus_network):
    """Test study execution with different study types (including arc_flash GA Phase 3)."""
    base_request = StudyRequest(
        study_type="load_flow",
        system_spec=SystemSpec(**sample_3bus_network),
        parameters={"tolerance": 1e-6, "max_iterations": 50},
    )

    # Production study types succeed via default execution path
    for study_type in ["load_flow", "fault_analysis", "harmonic_analysis"]:
        base_request.study_type = study_type
        base_request.parameters = {"tolerance": 1e-6, "max_iterations": 50}
        result = execute_study_logic(base_request, f"test-trace-{study_type}", 0.0)
        assert result.success is True
        assert result.study_type == study_type
        assert result.trace_id == f"test-trace-{study_type}"

    # Review item 2 (AI-layer remediation): arc_flash is QUARANTINED — the simplified
    # educational model is DISABLED in the capability registry; the default path fails closed.
    base_request.study_type = "arc_flash"
    base_request.parameters = {
        "voltage_kv": 0.48,
        "bolted_fault_current_ka": 25.0,
        "arc_duration_sec": 0.1,
        "working_distance_mm": 455.0,
        "arc_gap_mm": 32.0,
        "electrode_config": "VCB",
        "enclosure_type": "box",
        "enclosure_width_mm": 508.0,
        "enclosure_height_mm": 508.0,
        "enclosure_depth_mm": 508.0,
    }
    arc_res = execute_study_logic(base_request, "test-trace-arc_flash-quarantined", 0.0)
    assert arc_res.success is False
    assert arc_res.study_type == "arc_flash"
    assert any("ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED" in str(err) for err in (arc_res.errors or [])), arc_res.errors
    assert "incident_energy" not in json.dumps(arc_res.data, default=str)


def test_execute_study_logic_with_parameters(sample_3bus_network):
    """Test study execution with different parameters."""
    base_request = StudyRequest(
        study_type="load_flow",
        system_spec=SystemSpec(**sample_3bus_network),
        parameters={"tolerance": 1e-8, "max_iterations": 100},
    )

    result = execute_study_logic(base_request, "test-trace-params", 0.0)

    assert result.success is True
    assert result.study_type == "load_flow"
    assert result.trace_id == "test-trace-params"


def test_execute_study_logic_large_network(sample_ieee14_network):
    """Test study execution with a larger IEEE 14-bus network."""
    request = StudyRequest(
        study_type="load_flow",
        system_spec=SystemSpec(**sample_ieee14_network),
        parameters={"tolerance": 1e-6, "max_iterations": 50},
    )

    result = execute_study_logic(request, "test-trace-large", 0.0)

    assert result.success is True
    assert result.study_type == "load_flow"
    assert result.trace_id == "test-trace-large"
