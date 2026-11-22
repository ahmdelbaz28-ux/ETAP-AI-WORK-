"""tests/test_earth_grid_acceptance.py — Dual Acceptance & Fail-Closed Gate Suite for Earth Grid (PILOT).

Validates:
1. Fail-closed gate: Execution rejected with SpecializedExecutionUnavailableError when flag is OFF.
2. Parameter validation: Rejection when empty parameters provided to native dispatch.
3. System requirement: Rejection when system model is missing.
4. Positive execution: IEEE 80 substation ground grid design, mesh/step voltages, and safety verification
   when flag is enabled, returning IEEE 80 metrics and pilot provenance.
"""

from __future__ import annotations

import pytest

from core.exceptions import SpecializedExecutionUnavailableError
from core_model.specs import BusSpec, LineSpec, SystemSpec
from services.study_executor import StudyExecutor


@pytest.fixture(name="grid_system")
def fixture_grid_system():
    """Create a 2-bus substation test system."""
    spec = SystemSpec(
        base_mva=50.0,
        buses=[
            BusSpec(bus_id=1, voltage_magnitude=1.0, voltage_angle=0.0, bus_type="slack", base_kv=132.0),
            BusSpec(bus_id=2, voltage_magnitude=1.0, voltage_angle=0.0, bus_type="pq", base_kv=132.0),
        ],
        lines=[
            LineSpec(line_id=1, from_bus_id=1, to_bus_id=2, r1=0.02, x1=0.08, bshunt1=0.0),
        ],
        transformers=[],
        generators=[],
        loads=[],
    )
    executor = StudyExecutor(cache=None)
    return executor._build_system_from_spec(spec)


def test_earth_grid_rejected_when_flag_disabled(grid_system, monkeypatch):
    """Fail-Closed Test 1: Flag disabled (default) must raise SpecializedExecutionUnavailableError."""
    monkeypatch.setenv("FEATURE_FLAG_EARTH_GRID", "false")
    executor = StudyExecutor(cache=None)

    params = {
        "analysis_type": "design",
        "rho_soil": 100.0,
        "Ig_max": 5000.0,
        "grid_length_m": 50.0,
        "grid_width_m": 40.0,
    }

    with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
        executor._dispatch("earth_grid", grid_system, params)

    assert exc_info.value.study_type == "earth_grid"
    assert exc_info.value.code == "SPECIALIZED_EXECUTION_UNAVAILABLE"
    assert "disabled" in str(exc_info.value).lower()


def test_earth_grid_rejected_when_empty_parameters(grid_system):
    """Fail-Closed Test 2: Empty parameters must raise SpecializedExecutionUnavailableError."""
    executor = StudyExecutor(cache=None)

    with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
        executor._dispatch("earth_grid", grid_system, {})

    assert exc_info.value.study_type == "earth_grid"
    assert exc_info.value.code == "SPECIALIZED_EXECUTION_UNAVAILABLE"


def test_earth_grid_rejected_when_system_missing(monkeypatch):
    """Fail-Closed Test 3: Missing system model must raise ValueError."""
    monkeypatch.setenv("FEATURE_FLAG_EARTH_GRID", "true")
    executor = StudyExecutor(cache=None)
    params = {
        "analysis_type": "design",
        "rho_soil": 100.0,
    }

    with pytest.raises(ValueError) as exc_info:
        executor._dispatch("earth_grid", None, params)

    assert "requires a 'system'" in str(exc_info.value)


def test_earth_grid_positive_execution_design(grid_system, monkeypatch):
    """Positive Test 1: With flag enabled, executes IEEE 80 ground grid design and safety check."""
    monkeypatch.setenv("FEATURE_FLAG_EARTH_GRID", "true")
    executor = StudyExecutor(cache=None)

    params = {
        "analysis_type": "design",
        "rho_soil": 100.0,
        "Ig_max": 1000.0,
        "grid_length_m": 60.0,
        "grid_width_m": 50.0,
        "n_rods": 8,
        "rod_length_m": 3.0,
        "rho_surface": 2500.0,
        "hs_surface_m": 0.15,
        "fault_duration_s": 0.5,
        "body_weight_kg": 70.0,
    }

    raw = executor._dispatch("earth_grid", grid_system, params)

    assert "grid_design" in raw
    gd = raw["grid_design"]
    assert "mesh_voltage" in gd
    assert "step_voltage" in gd
    assert "touch_voltage" in gd
    assert gd["touch_voltage"]["R_grid_ohm"] > 0.0
    assert raw.get("safety_status") == "SAFETY_LIMITS_CHECK_PASSED"
    assert raw.get("compliance_status") == "SAFETY_LIMITS_CHECK_PASSED"

    provenance = raw.get("provenance", {})
    assert provenance.get("standard") == "IEEE 80"
    assert provenance.get("lifecycle") == "production"
    assert provenance.get("handler") == "agents.earth_grid_agent.EarthGridAgent"


def test_earth_grid_positive_execution_mesh_voltage(grid_system, monkeypatch):
    """Positive Test 2: With flag enabled, executes mesh voltage calculation per IEEE 80."""
    monkeypatch.setenv("FEATURE_FLAG_EARTH_GRID", "true")
    executor = StudyExecutor(cache=None)

    params = {
        "analysis_type": "mesh_voltage",
        "rho_soil": 80.0,
        "Ig_max": 4000.0,
        "grid_length_m": 50.0,
        "grid_width_m": 40.0,
        "n_rods": 4,
        "rod_length_m": 3.0,
    }

    raw = executor._dispatch("earth_grid", grid_system, params)

    assert "mesh_voltage" in raw
    mv = raw["mesh_voltage"]
    assert mv.get("E_mesh_V") > 0.0
    assert mv.get("K_m") > 0.0
    assert raw.get("safety_status") == "NOT_EVALUATED"
    assert raw.get("compliance_status") == "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED"

    provenance = raw.get("provenance", {})
    assert provenance.get("standard") == "IEEE 80"
    assert provenance.get("lifecycle") == "production"


def test_earth_grid_missing_safety_criteria_yields_not_evaluated(grid_system, monkeypatch):
    """Safety Test 1: Missing Touch/Step criteria must NOT produce SAFETY_VERIFIED."""
    monkeypatch.setenv("FEATURE_FLAG_EARTH_GRID", "true")
    executor = StudyExecutor(cache=None)

    # Design without surface layer and body weight criteria
    params = {
        "analysis_type": "design",
        "rho_soil": 100.0,
        "Ig_max": 5000.0,
        "grid_length_m": 50.0,
        "grid_width_m": 40.0,
        "n_rods": 4,
        "rod_length_m": 3.0,
        # rho_surface, hs_surface_m, fault_duration_s, body_weight_kg intentionally omitted
    }

    raw = executor._dispatch("earth_grid", grid_system, params)
    assert raw.get("safety_status") == "NOT_EVALUATED"
    assert raw.get("compliance_status") == "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED"
    assert "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED" in raw.get("compliance_disclaimer", "")
    assert raw.get("grid_design", {}).get("safety", {}).get("all_safe") is False
    assert raw.get("grid_design", {}).get("allowable_limits") is None


def test_earth_grid_safe_mesh_unsafe_step_results_in_safety_failure(grid_system, monkeypatch):
    """Safety Test 2: Safe Mesh voltage with unsafe Step voltage must result in safety failure."""
    from agents.earth_grid_agent import EarthGridAgent

    agent = EarthGridAgent()
    # Explicitly verify with E_mesh safe (<= allowable touch), but E_step exceeding allowable step
    res = agent.verify_safety(
        E_mesh_V=500.0,      # Well below touch allowable (~2000V)
        E_step_V=10000.0,    # Exceeds step allowable (~7000V)
        E_touch_V=450.0,     # Below touch allowable
        rho_s=3000.0,
        rho_b=100.0,
        hs=0.1,
        fault_duration_s=0.5,
        body_weight_kg=70.0,
    )

    assert res["E_mesh_safe"] is True
    assert res["E_step_safe"] is False
    assert res["all_safe"] is False
    assert res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
    assert res["compliance_status"] == "NON_COMPLIANT_SAFETY_VIOLATION"


def test_earth_grid_touch_or_step_exceeding_allowable_results_in_safety_failure(grid_system, monkeypatch):
    """Safety Test 3: Touch or Step exceeding allowable limits must produce safety failure."""
    from agents.earth_grid_agent import EarthGridAgent

    agent = EarthGridAgent()
    # Case A: Perimeter touch exceeds limit
    res_touch_fail = agent.verify_safety(
        E_mesh_V=500.0,
        E_step_V=800.0,
        E_touch_V=8500.0,    # Exceeds touch allowable (~2000V)
        rho_s=3000.0,
        rho_b=100.0,
        hs=0.1,
        fault_duration_s=0.5,
        body_weight_kg=70.0,
    )
    assert res_touch_fail["E_touch_safe"] is False
    assert res_touch_fail["all_safe"] is False
    assert res_touch_fail["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"

    # Case B: Mesh exceeds limit
    res_mesh_fail = agent.verify_safety(
        E_mesh_V=9000.0,     # Exceeds touch allowable (~2000V)
        E_step_V=800.0,
        E_touch_V=500.0,
        rho_s=3000.0,
        rho_b=100.0,
        hs=0.1,
        fault_duration_s=0.5,
        body_weight_kg=70.0,
    )
    assert res_mesh_fail["E_mesh_safe"] is False
    assert res_mesh_fail["all_safe"] is False
    assert res_mesh_fail["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"


def test_earth_grid_cannot_issue_safety_verified_with_undeclared_defaults(grid_system, monkeypatch):
    """Safety Test 4: Cannot issue Safety Verified using undeclared or partial safety values."""
    monkeypatch.setenv("FEATURE_FLAG_EARTH_GRID", "true")
    executor = StudyExecutor(cache=None)

    # Partial safety inputs: provides rho_surface and fault_duration_s, but omits hs_surface_m and body_weight_kg
    params = {
        "analysis_type": "design",
        "rho_soil": 100.0,
        "Ig_max": 5000.0,
        "grid_length_m": 50.0,
        "grid_width_m": 40.0,
        "rho_surface": 3000.0,
        "fault_duration_s": 0.5,
        # hs_surface_m and body_weight_kg missing!
    }

    raw = executor._dispatch("earth_grid", grid_system, params)
    assert raw.get("safety_status") == "NOT_EVALUATED"
    assert raw.get("compliance_status") == "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED"


def test_earth_grid_production_eligibility():
    """Verify that earth_grid meets all deterministic production maturity criteria."""
    from engine.capability_registry import LifecycleStatus, get_capability_registry

    reg = get_capability_registry()
    cap = reg.get("earth_grid")
    assert cap is not None
    assert cap.lifecycle_status == LifecycleStatus.PRODUCTION
    assert cap.production_supported is True
    assert cap.benchmark_status == "VERIFIED_BENCHMARK"
    assert "IEEE 80" in cap.standards_scope
    assert cap.is_production_eligible() is True


def test_earth_grid_scientific_benchmarks():
    """Verify IEEE 80 worked example grounding benchmarks (70x70m Annex B and 50x40m Km/Ks)."""
    from engine.benchmarks.ieee_cases import calculate_ieee_80_earth_grid_benchmark

    res = calculate_ieee_80_earth_grid_benchmark()
    assert res["all_passed"] is True
    assert res["max_error_pct"] <= res["tolerance_limit_pct"]
    assert res["case1_substation_70x70m"]["passed"] is True
    assert res["case2_geometric_factors_50x40m"]["passed"] is True


def test_earth_grid_passing_safety_limits_does_not_imply_third_party_certification(grid_system, monkeypatch):
    """Safety Semantics Test: Passing comparison yields SAFETY_LIMITS_CHECK_PASSED and never implies full third-party certification."""
    from agents.earth_grid_agent import EarthGridAgent

    monkeypatch.setenv("FEATURE_FLAG_EARTH_GRID", "true")
    agent = EarthGridAgent()

    # Pass all safe limits
    res = agent.verify_safety(
        E_mesh_V=400.0,
        E_step_V=500.0,
        E_touch_V=350.0,
        rho_s=3000.0,
        rho_b=100.0,
        hs=0.1,
        fault_duration_s=0.5,
        body_weight_kg=70.0,
    )

    assert res["all_safe"] is True
    assert res["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"
    # Strict semantic check: status must be SAFETY_LIMITS_CHECK_PASSED
    assert res["compliance_status"] == "SAFETY_LIMITS_CHECK_PASSED"
    # Negative assertions: must NEVER claim full standard certification
    assert res["compliance_status"] != "IEEE 80-2013"
    assert res["compliance_status"] != "CERTIFIED"
    assert "CERTIFIED" not in res["compliance_status"]

