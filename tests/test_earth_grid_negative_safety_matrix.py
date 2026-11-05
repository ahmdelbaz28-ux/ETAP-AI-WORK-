"""tests/test_earth_grid_negative_safety_matrix.py — Mandatory Earth Grid Safety & Negative Gate Tests.

Validates:
1. Mesh voltage below allowable touch limit -> PASS only if all required comparisons pass.
2. Mesh voltage above allowable touch limit -> FAIL (valid=False, validation_result=FAIL).
3. Actual touch voltage above limit -> FAIL.
4. Actual step voltage above limit -> FAIL.
5. Missing allowable touch limit -> NOT_EVALUATED, never PASS.
6. Missing required actual values -> UNVERIFIED, never PASS.
7. Explicit UNSAFE_LIMITS_EXCEEDED -> FAIL, never valid=True.
8. Non-finite, negative, or malformed inputs -> reject safely.
"""

from __future__ import annotations

import math

import pytest

from scripts.test_all_engineering_capabilities import (
    _build_validation_record,
    _validate_engineering_output_internal,
)


def test_1_mesh_voltage_below_allowable_touch_passes():
    """1. Mesh voltage below allowable touch limit -> PASS only if all required comparisons pass."""
    data = {
        "grid_design": {
            "mesh_voltage": {"E_mesh_V": 283.56, "L_effective_m": 500.0},
            "touch_voltage": {"E_touch_perimeter_V": 641.30, "R_grid_ohm": 0.85},
            "step_voltage": {"E_step_V": 93.84, "E_step_allowable_V": 2954.73},
            "allowable_limits": {
                "E_touch_allowable_V": 905.21,
                "E_step_allowable_V": 2954.73,
            },
        },
        "safety_status": "SAFETY_LIMITS_CHECK_PASSED",
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is True, f"Expected valid=True, got: {val_res}"
    assert val_res["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"
    assert val_res["compliance"] == "SAFETY_LIMITS_CHECK_PASSED"
    assert val_res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "PASS"
    assert rec["actual_values"]["e_mesh_v"] == 283.56
    assert rec["actual_values"]["e_touch_allowable_v"] == 905.21
    assert rec["actual_values"]["actual_comparison_outcomes"]["e_mesh_safe"] is True


def test_2_mesh_voltage_above_allowable_touch_fails():
    """2. Mesh voltage above allowable touch limit -> FAIL."""
    data = {
        "grid_design": {
            "mesh_voltage": {"E_mesh_V": 1200.0, "L_effective_m": 500.0},
            "touch_voltage": {"E_touch_perimeter_V": 600.0},
            "step_voltage": {"E_step_V": 100.0, "E_step_allowable_V": 2954.73},
            "allowable_limits": {
                "E_touch_allowable_V": 905.21,
                "E_step_allowable_V": 2954.73,
            },
        },
        "safety_status": "UNSAFE_LIMITS_EXCEEDED",
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert "exceeds allowable touch voltage" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"
    # Actual values and comparison failure must be preserved in evidence record
    assert rec["actual_values"] is not None
    assert rec["actual_values"]["e_mesh_v"] == 1200.0
    assert rec["actual_values"]["e_touch_allowable_v"] == 905.21


def test_3_actual_touch_voltage_above_limit_fails():
    """3. Actual touch voltage above limit -> FAIL."""
    data = {
        "grid_design": {
            "mesh_voltage": {"E_mesh_V": 400.0, "L_effective_m": 500.0},
            "touch_voltage": {"E_touch_perimeter_V": 1100.0},  # Exceeds 905.21V
            "step_voltage": {"E_step_V": 100.0, "E_step_allowable_V": 2954.73},
            "allowable_limits": {
                "E_touch_allowable_V": 905.21,
                "E_step_allowable_V": 2954.73,
            },
        },
        "safety_status": "UNSAFE_LIMITS_EXCEEDED",
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert "touch voltage" in val_res["reason"].lower()
    assert "exceeds" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"


def test_4_actual_step_voltage_above_limit_fails():
    """4. Actual step voltage above limit -> FAIL."""
    data = {
        "grid_design": {
            "mesh_voltage": {"E_mesh_V": 400.0, "L_effective_m": 500.0},
            "touch_voltage": {"E_touch_perimeter_V": 500.0},
            "step_voltage": {"E_step_V": 3500.0},  # Exceeds 2954.73V
            "allowable_limits": {
                "E_touch_allowable_V": 905.21,
                "E_step_allowable_V": 2954.73,
            },
        },
        "safety_status": "UNSAFE_LIMITS_EXCEEDED",
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert "step voltage" in val_res["reason"].lower()
    assert "exceeds" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"


def test_5_missing_allowable_touch_limit_not_evaluated_never_pass():
    """5. Missing allowable touch limit -> NOT_EVALUATED, never PASS."""
    # Data only contains mesh voltage calculation, allowable limits missing
    data = {
        "mesh_voltage": {
            "E_mesh_V": 1164.01,
            "L_effective_m": 250.0,
        },
        # No allowable_limits provided
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert val_res["validation_category"] == "UNVERIFIED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"
    assert rec["validation_result"] in ("FAIL", "UNVERIFIED")


def test_6_missing_allowable_step_limit_handled_safely():
    """6. Missing allowable step limit when step voltage evaluated -> NOT_EVALUATED or UNVERIFIED."""
    data = {
        "grid_design": {
            "mesh_voltage": {"E_mesh_V": 283.56},
            "step_voltage": {"E_step_V": 93.84},  # Step voltage present, but allowable step limit missing
            "allowable_limits": {
                "E_touch_allowable_V": 905.21,
                # E_step_allowable_V missing
            },
        },
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    rec = _build_validation_record("earth_grid", data, val_res)
    # The record must explicitly preserve that step allowable was missing
    assert rec["actual_values"]["e_step_allowable_v"] is None


def test_7_missing_required_actual_values_unverified_never_pass():
    """7. Missing actual touch or step result -> UNVERIFIED, never PASS."""
    # mesh_voltage dict is empty
    data = {
        "mesh_voltage": {},
        "allowable_limits": {"E_touch_allowable_V": 905.21},
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


def test_8_explicit_unsafe_limits_exceeded_while_numerical_outputs_exist():
    """8. Explicit UNSAFE_LIMITS_EXCEEDED while numerical outputs exist -> FAIL, never valid=True."""
    # Even if mesh voltage seems low, caller or solver flagged UNSAFE_LIMITS_EXCEEDED
    data = {
        "mesh_voltage": {"E_mesh_V": 400.0},
        "allowable_limits": {"E_touch_allowable_V": 905.21},
        "safety_status": "UNSAFE_LIMITS_EXCEEDED",
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"


def test_9_non_finite_negative_or_malformed_inputs_rejected_safely():
    """9. Non-finite, negative, or malformed inputs -> reject safely."""
    # Case A: NaN / Infinite mesh voltage
    data_nan = {
        "mesh_voltage": {"E_mesh_V": float("nan")},
        "allowable_limits": {"E_touch_allowable_V": 905.21},
    }
    assert _validate_engineering_output_internal("earth_grid", data_nan)["valid"] is False

    # Case B: Negative mesh voltage
    data_neg = {
        "mesh_voltage": {"E_mesh_V": -150.0},
        "allowable_limits": {"E_touch_allowable_V": 905.21},
    }
    assert _validate_engineering_output_internal("earth_grid", data_neg)["valid"] is False

    # Case C: Non-numeric / malformed allowable touch limit
    data_mal = {
        "mesh_voltage": {"E_mesh_V": 400.0},
        "allowable_limits": {"E_touch_allowable_V": "NOT_A_NUMBER"},
    }
    assert _validate_engineering_output_internal("earth_grid", data_mal)["valid"] is False

    # Case D: Malformed non-dict data
    assert _validate_engineering_output_internal("earth_grid", "invalid string data")["valid"] is False


def test_10_conflicting_reported_status_and_actual_numerical_comparisons():
    """10. Conflicting reported status and actual numerical comparisons:
    If caller reports SAFETY_LIMITS_CHECK_PASSED but numerical comparison violates limit (E_mesh > E_touch_allowable),
    the validator MUST reject caller claim and return FAIL.
    """
    data = {
        "grid_design": {
            "mesh_voltage": {"E_mesh_V": 1450.0},
            "allowable_limits": {"E_touch_allowable_V": 905.21},
        },
        # Conflicting malicious/buggy upstream status:
        "safety_status": "SAFETY_LIMITS_CHECK_PASSED",
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, "Must NOT trust caller safety_status when numeric comparison fails!"
    assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"
    assert rec["actual_values"]["e_mesh_v"] == 1450.0
    assert rec["actual_values"]["e_touch_allowable_v"] == 905.21
    assert rec["actual_values"]["actual_comparison_outcomes"]["e_mesh_safe"] is False

