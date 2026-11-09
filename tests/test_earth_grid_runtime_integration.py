"""tests/test_earth_grid_runtime_integration.py — Integration test proving EarthGridAgent runtime execution.

Validates:
1. Actual customer execution path via EarthGridAgent calculates all 5 IEEE 80 numerical operands:
   - E_mesh_V (Mesh voltage)
   - E_touch_perimeter_V (Perimeter touch voltage)
   - E_step_V (Step voltage)
   - E_touch_allowable_V (Allowable touch voltage limit)
   - E_step_allowable_V (Allowable step voltage limit)
2. All three independent comparisons are strictly computed:
   - E_mesh <= E_touch_allowable
   - E_touch_perimeter <= E_touch_allowable
   - E_step <= E_step_allowable
3. StudyExecutor -> Canonical Execution Orchestrator -> EarthGridAgent returns the exact same
   numerical operands and safety evaluation as the central validation harness.
4. When safety inputs are absent, runtime reports NOT_EVALUATED with visible disclaimer,
   never falsely claiming compliance.
5. High-fault/unsafe designs correctly report UNSAFE_LIMITS_EXCEEDED across both agent and validator.
6. Forged caller-provided safety booleans are completely ignored and re-evaluated from raw numbers.
"""

from __future__ import annotations

import math

import pytest

from agents.earth_grid_agent import EarthGridAgent
from agents.models import AgentStatus, EngineeringTask, StudyType
from scripts.test_all_engineering_capabilities import (
    CANONICAL_IEEE_9BUS_SYSTEM,
    _build_validation_record,
    _evaluate_earth_grid_safety,
    _validate_engineering_output_internal,
)
from services.execution_orchestrator import ExecutionOrchestrator
from services.execution_request import ExecutionRequest
from services.study_executor import StudyExecutor


def _safe_earth_grid_params() -> dict:
    return {
        "analysis_type": "full",
        "rho_soil": 100.0,
        "Ig_max": 1000.0,
        "grid_length_m": 60.0,
        "grid_width_m": 50.0,
        "n_rods": 16,
        "rod_length_m": 3.0,
        "rho_surface": 2500.0,
        "hs_surface_m": 0.15,
        "fault_duration_s": 0.5,
        "body_weight_kg": 70.0,
        "depth_m": 0.5,
    }


@pytest.mark.asyncio
async def test_earth_grid_agent_direct_execution_safe_design():
    """1. Direct EarthGridAgent execution produces verified numerical operands and safety PASS."""
    agent = EarthGridAgent()
    params = _safe_earth_grid_params()
    task = EngineeringTask(
        task_id="test_eg_safe_01",
        description="IEEE 80 substation ground grid design",
        study_types=[StudyType.SHORT_CIRCUIT],
        parameters=params,
    )

    result = await agent.execute(task)
    assert result.status == AgentStatus.COMPLETED
    data = result.data

    # Operands present in result.data
    gd = data["grid_design"]
    e_mesh = gd["mesh_voltage"]["E_mesh_V"]
    e_touch_perim = gd["touch_voltage"]["E_touch_perimeter_V"]
    e_step = gd["step_voltage"]["E_step_V"]
    e_touch_allow = gd["allowable_limits"]["E_touch_allowable_V"]
    e_step_allow = gd["allowable_limits"]["E_step_allowable_V"]

    # Invariants: strictly positive and finite
    for op, name in [
        (e_mesh, "E_mesh_V"),
        (e_touch_perim, "E_touch_perimeter_V"),
        (e_step, "E_step_V"),
        (e_touch_allow, "E_touch_allowable_V"),
        (e_step_allow, "E_step_allowable_V"),
    ]:
        assert isinstance(op, (int, float)), f"{name} must be numeric"
        assert math.isfinite(op), f"{name} must be finite"
        assert op > 0, f"{name} must be > 0"

    # Three independent comparisons verified
    assert e_mesh <= e_touch_allow
    assert e_touch_perim <= e_touch_allow
    assert e_step <= e_step_allow
    assert data["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"

    # Cross-check against authoritative validator
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is True
    assert val_res["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"
    assert val_res["compliance"] == "SAFETY_LIMITS_CHECK_PASSED"

    # Validated operands match (within rounding tolerance)
    actual = val_res["actual_values"]
    assert abs(actual["e_mesh_v"] - e_mesh) < 0.01
    assert abs(actual["e_touch_perimeter_v"] - e_touch_perim) < 0.01
    assert abs(actual["e_step_v"] - e_step) < 0.01
    assert abs(actual["e_touch_allowable_v"] - e_touch_allow) < 0.01
    assert abs(actual["e_step_allowable_v"] - e_step_allow) < 0.01


@pytest.mark.asyncio
async def test_study_executor_dispatch_to_earth_grid_agent():
    """2. StudyExecutor native dispatch routes to EarthGridAgent and yields consistent operands."""
    from unittest.mock import patch
    executor = StudyExecutor()
    params = _safe_earth_grid_params()

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        dispatched_data = executor._dispatch("earth_grid", system=CANONICAL_IEEE_9BUS_SYSTEM, parameters=params)
        assert "grid_design" in dispatched_data
        assert dispatched_data["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"

        # Operands match between dispatched data and validation harness
        val_res = _validate_engineering_output_internal("earth_grid", dispatched_data)
        assert val_res["valid"] is True
        assert val_res["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"

        rec = _build_validation_record("earth_grid", dispatched_data, val_res)
        assert rec["validation_result"] == "PASS"


@pytest.mark.asyncio
async def test_execution_orchestrator_canonical_pipeline_earth_grid():
    """3. Full canonical execution pipeline ExecutionOrchestrator -> EarthGridAgent."""
    from unittest.mock import patch
    orchestrator = ExecutionOrchestrator()
    params = _safe_earth_grid_params()

    req = ExecutionRequest(
        capability_id="earth_grid",
        input={"system": CANONICAL_IEEE_9BUS_SYSTEM, "parameters": params},
        tenant_id="tenant_eng_test",
        user_id="user_eng_tester",
        parameters=params,
        user_role="engineer",
    )

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        canonical_res = await orchestrator.execute(req)
        assert canonical_res.success is True
        assert canonical_res.status == "completed"

        data = canonical_res.data
        val_res = _validate_engineering_output_internal("earth_grid", data)
        assert val_res["valid"] is True
        assert val_res["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"


@pytest.mark.asyncio
async def test_earth_grid_unsafe_design_fails_closed():
    """4. Unsafe parameters (excessive fault current) exceed limits -> UNSAFE_LIMITS_EXCEEDED."""
    agent = EarthGridAgent()
    params = _safe_earth_grid_params()
    params["Ig_max"] = 50000.0  # Massive fault current makes touch/mesh exceed allowable limit

    task = EngineeringTask(
        task_id="test_eg_unsafe_01",
        description="Unsafe ground grid test",
        study_types=[StudyType.SHORT_CIRCUIT],
        parameters=params,
    )

    result = await agent.execute(task)
    assert result.status == AgentStatus.COMPLETED
    data = result.data

    assert data["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
    assert data["compliance_status"] == "NON_COMPLIANT_SAFETY_VIOLATION"

    # Evaluator must confirm FAIL
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"


@pytest.mark.asyncio
async def test_earth_grid_missing_safety_inputs_reports_not_evaluated():
    """5. When safety parameters (rho_surface, fault_duration_s) are absent,
    reports NOT_EVALUATED with visible disclaimer — never claims compliance.
    """
    agent = EarthGridAgent()
    params = {
        "analysis_type": "full",
        "rho_soil": 100.0,
        "Ig_max": 2500.0,
        "grid_length_m": 60.0,
        "grid_width_m": 50.0,
        # Intentionally omit surface resistivity and fault duration
    }

    task = EngineeringTask(
        task_id="test_eg_no_safety_inputs",
        description="Ground grid without safety inputs",
        study_types=[StudyType.SHORT_CIRCUIT],
        parameters=params,
    )

    result = await agent.execute(task)
    assert result.status == AgentStatus.COMPLETED
    data = result.data

    assert data["safety_status"] == "NOT_EVALUATED"
    assert data["compliance_status"] == "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED"
    assert "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED" in data["compliance_disclaimer"]

    # Evaluator fails closed on incomplete safety operands
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"
    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


def test_evaluator_ignores_caller_supplied_safety_booleans():
    """6. Evaluator never trusts caller-provided safety booleans or SAFETY_LIMITS_CHECK_PASSED status."""
    forged_data = {
        "grid_design": {
            "mesh_voltage": {"E_mesh_V": 2500.0},  # Violates allowable 905.21V
            "touch_voltage": {"E_touch_perimeter_V": 641.30},
            "step_voltage": {"E_step_V": 93.84},
            "allowable_limits": {
                "E_touch_allowable_V": 905.21,
                "E_step_allowable_V": 2954.73,
            },
        },
        # Forged claims:
        "safety_status": "SAFETY_LIMITS_CHECK_PASSED",
        "all_safe": True,
        "actual_comparison_outcomes": {
            "e_mesh_safe": True,
            "e_touch_safe": True,
            "e_step_safe": True,
        },
    }

    val_res = _evaluate_earth_grid_safety(forged_data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
    assert val_res["actual_comparison_outcomes"]["e_mesh_safe"] is False


# ---------------------------------------------------------------------------
# Authenticated API-level integration tests via POST /api/v1/studies/run
# ---------------------------------------------------------------------------


def _get_authenticated_client():
    from unittest.mock import patch

    from starlette.testclient import TestClient

    from api.dependencies import CurrentUser, get_optional_current_user_from_header
    from api.routes import app

    user = CurrentUser(
        user_id="usr_eg_canonical_01",
        username="eg_lead_engineer",
        email="eg_lead@ahmedetap.test",
        role="engineer",
        tenant_id="tenant_eg_prod_01",
    )
    app.dependency_overrides[get_optional_current_user_from_header] = lambda: user
    return TestClient(app)


def test_authenticated_api_study_run_earth_grid_safe_execution():
    """7. Authenticated POST /api/v1/studies/run reaches ExecutionOrchestrator -> EarthGridAgent.
    Preserves all 5 numerical operands and independently verifies all 3 safety comparisons.
    """
    from unittest.mock import patch
    client = _get_authenticated_client()
    params = _safe_earth_grid_params()

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        resp = client.post(
            "/api/v1/studies/run",
            json={
                "study_type": "earth_grid",
                "system": CANONICAL_IEEE_9BUS_SYSTEM,
                "project_id": "proj_eg_api_test",
                "parameters": params,
            },
            headers={"Authorization": "Bearer test_token"},
        )
        assert resp.status_code == 200, f"Expected 200, got: {resp.status_code} - {resp.text}"
        res = resp.json()

        assert res.get("success") is True
        assert res.get("status") in ("completed", "success")
        data = res.get("data")
        assert isinstance(data, dict)

        # 1. Preserves all five numerical operands
        gd = data["grid_design"]
        e_mesh = gd["mesh_voltage"]["E_mesh_V"]
        e_touch_perim = gd["touch_voltage"]["E_touch_perimeter_V"]
        e_step = gd["step_voltage"]["E_step_V"]
        e_touch_allow = gd["allowable_limits"]["E_touch_allowable_V"]
        e_step_allow = gd["allowable_limits"]["E_step_allowable_V"]

        for val, name in [
            (e_mesh, "E_mesh_V"),
            (e_touch_perim, "E_touch_perimeter_V"),
            (e_step, "E_step_V"),
            (e_touch_allow, "E_touch_allowable_V"),
            (e_step_allow, "E_step_allowable_V"),
        ]:
            assert isinstance(val, (int, float)), f"{name} must be numeric"
            assert not isinstance(val, bool), f"{name} must not be boolean"
            assert math.isfinite(val), f"{name} must be finite"
            assert val > 0, f"{name} must be > 0"

        # 2. Independently verifies all three safety comparisons
        assert e_mesh <= e_touch_allow
        assert e_touch_perim <= e_touch_allow
        assert e_step <= e_step_allow

        outcomes = data.get("actual_comparison_outcomes")
        assert outcomes is not None
        assert outcomes["e_mesh_safe"] is True
        assert outcomes["e_touch_safe"] is True
        assert outcomes["e_step_safe"] is True
        assert data["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"

        # 3. Authoritative validator confirms PASS without synthetic success
        val_res = _validate_engineering_output_internal("earth_grid", data)
        assert val_res["valid"] is True
        assert val_res["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"


def test_authenticated_api_study_run_earth_grid_unsafe_rejected():
    """8. Authenticated POST /api/v1/studies/run with unsafe parameters evaluates FAIL."""
    from unittest.mock import patch
    client = _get_authenticated_client()
    params = _safe_earth_grid_params()
    params["Ig_max"] = 50000.0  # Massive fault current makes touch/mesh exceed allowable limit

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        resp = client.post(
            "/api/v1/studies/run",
            json={
                "study_type": "earth_grid",
                "system": CANONICAL_IEEE_9BUS_SYSTEM,
                "project_id": "proj_eg_api_test",
                "parameters": params,
            },
            headers={"Authorization": "Bearer test_token"},
        )
        assert resp.status_code == 200
        res = resp.json()
        data = res.get("data")
        assert data["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
        assert data["compliance_status"] == "NON_COMPLIANT_SAFETY_VIOLATION"
        assert data["actual_comparison_outcomes"]["e_mesh_safe"] is False

        # Independent validation must fail closed
        val_res = _validate_engineering_output_internal("earth_grid", data)
        assert val_res["valid"] is False
        assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"


def test_authenticated_api_study_run_earth_grid_missing_safety_inputs_reports_not_evaluated():
    """9. Authenticated POST /api/v1/studies/run missing mandatory safety inputs returns NOT_EVALUATED."""
    from unittest.mock import patch
    client = _get_authenticated_client()
    params = {
        "analysis_type": "full",
        "rho_soil": 100.0,
        "Ig_max": 2500.0,
        "grid_length_m": 60.0,
        "grid_width_m": 50.0,
        # Omit surface layer resistivity and fault duration
    }

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        resp = client.post(
            "/api/v1/studies/run",
            json={
                "study_type": "earth_grid",
                "system": CANONICAL_IEEE_9BUS_SYSTEM,
                "project_id": "proj_eg_api_test",
                "parameters": params,
            },
            headers={"Authorization": "Bearer test_token"},
        )
        assert resp.status_code == 200
        res = resp.json()
        data = res.get("data")
        assert data["safety_status"] == "NOT_EVALUATED"
        assert "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED" in data.get("compliance_status", "")

        val_res = _validate_engineering_output_internal("earth_grid", data)
        assert val_res["valid"] is False
        assert val_res["safety_status"] == "NOT_EVALUATED"


def test_authenticated_api_study_run_earth_grid_forged_booleans_ignored():
    """10. Authenticated POST /api/v1/studies/run completely ignores caller-supplied safety booleans."""
    from unittest.mock import patch
    client = _get_authenticated_client()
    params = _safe_earth_grid_params()
    params["Ig_max"] = 50000.0  # Physically unsafe
    # Caller attempts to forge safety flags in request
    params["safety_status"] = "SAFETY_LIMITS_CHECK_PASSED"
    params["all_safe"] = True
    params["actual_comparison_outcomes"] = {
        "e_mesh_safe": True,
        "e_touch_safe": True,
        "e_step_safe": True,
    }

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        resp = client.post(
            "/api/v1/studies/run",
            json={
                "study_type": "earth_grid",
                "system": CANONICAL_IEEE_9BUS_SYSTEM,
                "project_id": "proj_eg_api_test",
                "parameters": params,
            },
            headers={"Authorization": "Bearer test_token"},
        )
        assert resp.status_code == 200
        res = resp.json()
        data = res.get("data")
        # Forged booleans must NOT be trusted
        assert data["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
        assert data["actual_comparison_outcomes"]["e_mesh_safe"] is False


def test_authenticated_api_study_run_earth_grid_rejects_boolean_parameters():
    """11. Authenticated POST /api/v1/studies/run rejects Python boolean values as numerical operands."""
    from unittest.mock import patch
    client = _get_authenticated_client()
    params = _safe_earth_grid_params()
    params["Ig_max"] = True  # Boolean injection instead of float

    with patch("api.feature_flags.is_strict_feature_enabled", return_value=True):
        resp = client.post(
            "/api/v1/studies/run",
            json={
                "study_type": "earth_grid",
                "system": CANONICAL_IEEE_9BUS_SYSTEM,
                "project_id": "proj_eg_api_test",
                "parameters": params,
            },
            headers={"Authorization": "Bearer test_token"},
        )
        # Should fail closed with 400/422 or error in result
        if resp.status_code == 200:
            res = resp.json()
            assert res.get("success") is False or "Invalid boolean parameter" in str(res)
        else:
            assert resp.status_code in (400, 422)

