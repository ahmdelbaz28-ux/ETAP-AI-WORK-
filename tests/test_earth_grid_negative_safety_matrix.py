"""tests/test_earth_grid_negative_safety_matrix.py — Mandatory Earth Grid Safety & Negative Gate Tests.

Validates:
1. Complete valid input -> PASS (all required operands present, all comparisons pass).
2. Mesh voltage exceeds allowable touch limit -> FAIL (valid=False, validation_result=FAIL).
3. Actual perimeter touch voltage exceeds allowable touch limit -> FAIL.
4. Actual step voltage exceeds allowable step limit -> FAIL.
5. Missing allowable touch limit -> NOT_EVALUATED, never PASS.
6. Missing allowable step limit -> NOT_EVALUATED, never PASS (assert rec['validation_result'] != 'PASS').
7. Missing actual touch voltage -> NOT_EVALUATED, never PASS.
8. Missing actual step voltage -> NOT_EVALUATED, never PASS.
9. Missing multiple measurements -> NOT_EVALUATED, never PASS.
10. Caller claims PASS but numeric values contradict it -> FAIL.
11. Caller claims PASS but required numeric values are absent -> NOT_EVALUATED, never PASS.
12. Non-finite, negative, zero allowable limit, or malformed inputs -> reject safely (valid=False).
13. Equality at an allowable limit -> follow `<=` exactly (PASS).
"""

from __future__ import annotations

import math

import pytest

from scripts.test_all_engineering_capabilities import (
    _build_validation_record,
    _validate_engineering_output_internal,
)


def _canonical_valid_earth_grid_data() -> dict:
    return {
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


def test_1_complete_valid_input_passes():
    """1. Complete valid input: All 5 operands present and all 3 comparisons pass -> PASS."""
    data = _canonical_valid_earth_grid_data()
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is True, f"Expected valid=True, got: {val_res}"
    assert val_res["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"
    assert val_res["compliance"] == "SAFETY_LIMITS_CHECK_PASSED"
    assert val_res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "PASS"
    assert rec["actual_values"]["e_mesh_v"] == 283.56
    assert rec["actual_values"]["e_touch_allowable_v"] == 905.21
    assert rec["actual_values"]["e_touch_perimeter_v"] == 641.30
    assert rec["actual_values"]["e_step_v"] == 93.84
    assert rec["actual_values"]["e_step_allowable_v"] == 2954.73
    assert rec["actual_values"]["actual_comparison_outcomes"]["e_mesh_safe"] is True
    assert rec["actual_values"]["actual_comparison_outcomes"]["e_touch_safe"] is True
    assert rec["actual_values"]["actual_comparison_outcomes"]["e_step_safe"] is True


def test_2_mesh_voltage_above_allowable_touch_fails():
    """2. Mesh voltage above allowable touch limit -> FAIL."""
    data = _canonical_valid_earth_grid_data()
    data["grid_design"]["mesh_voltage"]["E_mesh_V"] = 1200.0  # Exceeds 905.21V
    data["safety_status"] = "UNSAFE_LIMITS_EXCEEDED"

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
    assert "exceeds allowable touch voltage" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"
    assert rec["actual_values"]["e_mesh_v"] == 1200.0
    assert rec["actual_values"]["e_touch_allowable_v"] == 905.21
    assert rec["actual_values"]["actual_comparison_outcomes"]["e_mesh_safe"] is False


def test_3_actual_touch_voltage_above_limit_fails():
    """3. Actual perimeter touch voltage above allowable touch limit -> FAIL."""
    data = _canonical_valid_earth_grid_data()
    data["grid_design"]["touch_voltage"]["E_touch_perimeter_V"] = 1100.0  # Exceeds 905.21V
    data["safety_status"] = "UNSAFE_LIMITS_EXCEEDED"

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
    assert "perimeter touch voltage" in val_res["reason"].lower()
    assert "exceeds" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"
    assert rec["actual_values"]["actual_comparison_outcomes"]["e_touch_safe"] is False


def test_4_actual_step_voltage_above_limit_fails():
    """4. Actual step voltage above allowable step limit -> FAIL."""
    data = _canonical_valid_earth_grid_data()
    data["grid_design"]["step_voltage"]["E_step_V"] = 3500.0  # Exceeds 2954.73V
    data["safety_status"] = "UNSAFE_LIMITS_EXCEEDED"

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
    assert "step voltage" in val_res["reason"].lower()
    assert "exceeds" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"
    assert rec["actual_values"]["actual_comparison_outcomes"]["e_step_safe"] is False


def test_5_missing_allowable_touch_limit_not_evaluated_never_pass():
    """5. Missing allowable touch limit -> NOT_EVALUATED, never PASS."""
    data = _canonical_valid_earth_grid_data()
    del data["grid_design"]["allowable_limits"]["E_touch_allowable_V"]

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert val_res["validation_category"] == "UNVERIFIED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"
    assert rec["validation_result"] in ("FAIL", "UNVERIFIED")


def test_6_missing_allowable_step_limit_not_evaluated_never_pass():
    """6. Missing allowable step limit -> NOT_EVALUATED, never PASS (assert rec['validation_result'] != 'PASS')."""
    data = _canonical_valid_earth_grid_data()
    del data["grid_design"]["allowable_limits"]["E_step_allowable_V"]
    if "E_step_allowable_V" in data["grid_design"]["step_voltage"]:
        del data["grid_design"]["step_voltage"]["E_step_allowable_V"]

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, "Missing allowable step limit must cause valid=False!"
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert val_res["validation_category"] == "UNVERIFIED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS", "Missing allowable step limit MUST NOT return PASS!"
    assert rec["validation_result"] in ("FAIL", "UNVERIFIED")
    assert rec["actual_values"]["e_step_allowable_v"] is None


def test_7_missing_actual_touch_not_evaluated_never_pass():
    """7. Missing actual perimeter touch voltage -> NOT_EVALUATED, never PASS."""
    data = _canonical_valid_earth_grid_data()
    del data["grid_design"]["touch_voltage"]

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"
    assert rec["validation_result"] in ("FAIL", "UNVERIFIED")


def test_8_missing_actual_step_not_evaluated_never_pass():
    """8. Missing actual step voltage -> NOT_EVALUATED, never PASS."""
    data = _canonical_valid_earth_grid_data()
    del data["grid_design"]["step_voltage"]["E_step_V"]

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"
    assert rec["validation_result"] in ("FAIL", "UNVERIFIED")


def test_9_missing_multiple_measurements_not_evaluated_never_pass():
    """9. Missing multiple measurements -> NOT_EVALUATED, never PASS."""
    data = {
        "mesh_voltage": {"E_mesh_V": 400.0},
        # No touch_voltage, no step_voltage, no allowable_limits
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert val_res["validation_category"] == "UNVERIFIED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


def test_10_conflicting_reported_status_and_actual_numerical_comparisons():
    """10. Caller claims PASS but numeric values contradict it -> FAIL."""
    data = _canonical_valid_earth_grid_data()
    data["grid_design"]["mesh_voltage"]["E_mesh_V"] = 1450.0  # Exceeds 905.21V
    data["safety_status"] = "SAFETY_LIMITS_CHECK_PASSED"  # Caller falsely claims PASS

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, "Must NOT trust caller safety_status when numeric comparison fails!"
    assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"
    assert rec["actual_values"]["e_mesh_v"] == 1450.0
    assert rec["actual_values"]["e_touch_allowable_v"] == 905.21
    assert rec["actual_values"]["actual_comparison_outcomes"]["e_mesh_safe"] is False


def test_11_caller_claims_pass_but_required_values_absent():
    """11. Caller claims PASS but required numeric values are absent -> NOT_EVALUATED, never PASS."""
    data = {
        "mesh_voltage": {"E_mesh_V": 283.56},
        "safety_status": "SAFETY_LIMITS_CHECK_PASSED",
        # touch, step, allowable limits missing
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


def test_12_non_finite_negative_or_malformed_inputs_rejected_safely():
    """12. Non-finite, negative, zero allowable limit, and malformed values -> reject safely."""
    # Case A: NaN / Infinite mesh voltage
    data_nan = _canonical_valid_earth_grid_data()
    data_nan["grid_design"]["mesh_voltage"]["E_mesh_V"] = float("nan")
    assert _validate_engineering_output_internal("earth_grid", data_nan)["valid"] is False

    # Case B: Negative mesh voltage
    data_neg = _canonical_valid_earth_grid_data()
    data_neg["grid_design"]["mesh_voltage"]["E_mesh_V"] = -150.0
    assert _validate_engineering_output_internal("earth_grid", data_neg)["valid"] is False

    # Case C: Zero allowable touch limit (must be strictly positive)
    data_zero_lim = _canonical_valid_earth_grid_data()
    data_zero_lim["grid_design"]["allowable_limits"]["E_touch_allowable_V"] = 0.0
    assert _validate_engineering_output_internal("earth_grid", data_zero_lim)["valid"] is False

    # Case D: Non-numeric / malformed allowable touch limit
    data_mal = _canonical_valid_earth_grid_data()
    data_mal["grid_design"]["allowable_limits"]["E_touch_allowable_V"] = "NOT_A_NUMBER"
    assert _validate_engineering_output_internal("earth_grid", data_mal)["valid"] is False

    # Case E: Explicit UNSAFE_LIMITS_EXCEEDED reported while numerical outputs exist
    data_unsafe = _canonical_valid_earth_grid_data()
    data_unsafe["safety_status"] = "UNSAFE_LIMITS_EXCEEDED"
    val_res_unsafe = _validate_engineering_output_internal("earth_grid", data_unsafe)
    assert val_res_unsafe["valid"] is False
    assert val_res_unsafe["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"
    assert _build_validation_record("earth_grid", data_unsafe, val_res_unsafe)["validation_result"] == "FAIL"

    # Case F: Malformed non-dict data
    assert _validate_engineering_output_internal("earth_grid", "invalid string data")["valid"] is False


def test_13_equality_at_allowable_limits_passes():
    """13. Equality at an allowable limit: Follow documented <= comparison exactly (PASS)."""
    data = {
        "grid_design": {
            "mesh_voltage": {"E_mesh_V": 905.21, "L_effective_m": 500.0},
            "touch_voltage": {"E_touch_perimeter_V": 905.21, "R_grid_ohm": 0.85},
            "step_voltage": {"E_step_V": 2954.73, "E_step_allowable_V": 2954.73},
            "allowable_limits": {
                "E_touch_allowable_V": 905.21,
                "E_step_allowable_V": 2954.73,
            },
        },
        "safety_status": "SAFETY_LIMITS_CHECK_PASSED",
    }
    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is True, f"Equality at limits should pass (<=), got: {val_res}"
    assert val_res["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"
    assert val_res["actual_comparison_outcomes"]["e_mesh_safe"] is True
    assert val_res["actual_comparison_outcomes"]["e_touch_safe"] is True
    assert val_res["actual_comparison_outcomes"]["e_step_safe"] is True

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "PASS"


def test_14_conflicting_nested_vs_toplevel_operands_rejected():
    """14. Conflicting nested vs top-level values must fail closed (valid=False)."""
    # Conflict on E_mesh_V
    data_mesh_conflict = _canonical_valid_earth_grid_data()
    data_mesh_conflict["E_mesh_V"] = 500.0  # Conflicts with nested 283.56
    val_res = _validate_engineering_output_internal("earth_grid", data_mesh_conflict)
    assert val_res["valid"] is False
    assert "conflicting values detected" in val_res["reason"].lower()
    rec = _build_validation_record("earth_grid", data_mesh_conflict, val_res)
    assert rec["validation_result"] == "FAIL"

    # Conflict on allowable touch
    data_touch_conflict = _canonical_valid_earth_grid_data()
    data_touch_conflict["E_touch_allowable_V"] = 400.0  # Conflicts with nested 905.21
    val_res2 = _validate_engineering_output_internal("earth_grid", data_touch_conflict)
    assert val_res2["valid"] is False
    assert "conflicting values detected" in val_res2["reason"].lower()


@pytest.mark.parametrize(
    ("conflict_desc", "mutator"),
    [
        (
            "mesh_voltage object conflict",
            lambda d: d.update({"mesh_voltage": {"E_mesh_V": 400.0, "mesh_voltage_v": 400.0}}),
        ),
        (
            "touch_voltage object conflict",
            lambda d: d.update({"touch_voltage": {"E_touch_perimeter_V": 400.0, "E_touch_V": 400.0}}),
        ),
        (
            "step_voltage object conflict",
            lambda d: d.update({"step_voltage": {"E_step_V": 400.0, "step_voltage_v": 400.0}}),
        ),
        (
            "allowable_limits object conflict",
            lambda d: d.update({"allowable_limits": {"E_touch_allowable_V": 400.0, "E_step_allowable_V": 1500.0}}),
        ),
    ],
)
def test_14b_conflicting_object_to_object_sources_rejected(conflict_desc: str, mutator):
    """14b. Conflicting object-to-object sources (e.g. data.mesh_voltage vs data.grid_design.mesh_voltage)
    must fail closed (valid=False, safety_status='NOT_EVALUATED') without picking one silently.
    """
    data = _canonical_valid_earth_grid_data()
    mutator(data)

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, f"Expected conflict rejection for {conflict_desc}"
    assert "conflicting values detected" in val_res["reason"].lower()
    assert val_res["safety_status"] == "NOT_EVALUATED"
    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


def test_15_zero_valued_actual_measurements_rejected():
    """15. Zero-valued actual measurements must be rejected under fault injection."""
    for field, path in [
        ("E_mesh_V", ["grid_design", "mesh_voltage", "E_mesh_V"]),
        ("E_touch_perimeter_V", ["grid_design", "touch_voltage", "E_touch_perimeter_V"]),
        ("E_step_V", ["grid_design", "step_voltage", "E_step_V"]),
    ]:
        data = _canonical_valid_earth_grid_data()
        target = data
        for p in path[:-1]:
            target = target[p]
        target[path[-1]] = 0.0

        val_res = _validate_engineering_output_internal("earth_grid", data)
        assert val_res["valid"] is False, f"Zero {field} must not produce valid=True"
        assert val_res["safety_status"] == "NOT_EVALUATED"
        rec = _build_validation_record("earth_grid", data, val_res)
        assert rec["validation_result"] != "PASS"


def test_16_zero_valued_allowable_limits_rejected():
    """16. Zero allowable limits must be rejected as physically invalid."""
    data_zero_touch = _canonical_valid_earth_grid_data()
    data_zero_touch["grid_design"]["allowable_limits"]["E_touch_allowable_V"] = 0.0
    val_res = _validate_engineering_output_internal("earth_grid", data_zero_touch)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"

    data_zero_step = _canonical_valid_earth_grid_data()
    data_zero_step["grid_design"]["allowable_limits"]["E_step_allowable_V"] = 0.0
    val_res_step = _validate_engineering_output_internal("earth_grid", data_zero_step)
    assert val_res_step["valid"] is False
    assert val_res_step["safety_status"] == "NOT_EVALUATED"


def test_17_forged_comparison_booleans_ignored_and_rejected():
    """17. Caller-supplied comparison booleans must be ignored; limits must be re-evaluated."""
    data = _canonical_valid_earth_grid_data()
    # Unsafe mesh voltage
    data["grid_design"]["mesh_voltage"]["E_mesh_V"] = 1500.0  # Violates 905.21
    # Caller attempts to forge comparison outcomes
    data["actual_comparison_outcomes"] = {
        "e_mesh_safe": True,
        "e_touch_safe": True,
        "e_step_safe": True,
    }
    data["safety_status"] = "SAFETY_LIMITS_CHECK_PASSED"

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["actual_comparison_outcomes"]["e_mesh_safe"] is False
    assert val_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] == "FAIL"


def test_18_authoritative_evaluator_consistency():
    """18. Ensure _validate_engineering_output_internal and _build_validation_record never disagree."""
    cases = [
        (_canonical_valid_earth_grid_data(), True, "PASS"),
        ({"grid_design": {}}, False, "FAIL"),
        ("not a dict", False, "FAIL"),
    ]
    for input_data, expected_valid, expected_result in cases:
        val_res = _validate_engineering_output_internal("earth_grid", input_data)
        assert val_res["valid"] is expected_valid
        rec = _build_validation_record("earth_grid", input_data, val_res)
        assert rec["validation_result"] == expected_result


@pytest.mark.parametrize("bool_val", [True, False])
@pytest.mark.parametrize(
    ("operand_name", "locator"),
    [
        ("E_mesh_V", lambda d, v: d["grid_design"]["mesh_voltage"].__setitem__("E_mesh_V", v)),
        ("E_touch_allowable_V", lambda d, v: d["grid_design"]["allowable_limits"].__setitem__("E_touch_allowable_V", v)),
        ("E_touch_perimeter_V", lambda d, v: d["grid_design"]["touch_voltage"].__setitem__("E_touch_perimeter_V", v)),
        ("E_step_V", lambda d, v: d["grid_design"]["step_voltage"].__setitem__("E_step_V", v)),
        ("E_step_allowable_V", lambda d, v: d["grid_design"]["allowable_limits"].__setitem__("E_step_allowable_V", v)),
    ],
)
def test_19_boolean_values_in_five_operands_rejected(bool_val: bool, operand_name: str, locator):
    """19. Reject Python Boolean values (True/False) as engineering numerical operands across all 5 operands."""
    data = _canonical_valid_earth_grid_data()
    locator(data, bool_val)

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, f"Boolean {bool_val} for {operand_name} must produce valid=False"
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert "boolean" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS", f"Boolean {bool_val} for {operand_name} must NEVER produce PASS"


@pytest.mark.parametrize(
    ("operand_name", "nested_locator", "toplevel_key"),
    [
        ("E_mesh_V", lambda d, v: d["grid_design"]["mesh_voltage"].__setitem__("E_mesh_V", v), "E_mesh_V"),
        ("E_touch_allowable_V", lambda d, v: d["grid_design"]["allowable_limits"].__setitem__("E_touch_allowable_V", v), "E_touch_allowable_V"),
        ("E_touch_perimeter_V", lambda d, v: d["grid_design"]["touch_voltage"].__setitem__("E_touch_perimeter_V", v), "E_touch_perimeter_V"),
        ("E_step_V", lambda d, v: d["grid_design"]["step_voltage"].__setitem__("E_step_V", v), "E_step_V"),
        ("E_step_allowable_V", lambda d, v: d["grid_design"]["allowable_limits"].__setitem__("E_step_allowable_V", v), "E_step_allowable_V"),
    ],
)
def test_20_finite_toplevel_conflicting_with_nested_nan(operand_name: str, nested_locator, toplevel_key: str):
    """20. A finite top-level operand conflicting with nested NaN must be rejected (never silently ignored)."""
    data = _canonical_valid_earth_grid_data()
    nested_locator(data, float("nan"))
    data[toplevel_key] = 500.0  # finite candidate at top-level

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, f"Nested NaN for {operand_name} must not be ignored in favor of top-level finite"
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert "non-finite" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


@pytest.mark.parametrize(
    ("operand_name", "nested_val", "nested_locator", "toplevel_key"),
    [
        ("E_mesh_V", 283.56, lambda d, v: d["grid_design"]["mesh_voltage"].__setitem__("E_mesh_V", v), "E_mesh_V"),
        ("E_touch_allowable_V", 905.21, lambda d, v: d["grid_design"]["allowable_limits"].__setitem__("E_touch_allowable_V", v), "E_touch_allowable_V"),
        ("E_touch_perimeter_V", 641.30, lambda d, v: d["grid_design"]["touch_voltage"].__setitem__("E_touch_perimeter_V", v), "E_touch_perimeter_V"),
        ("E_step_V", 93.84, lambda d, v: d["grid_design"]["step_voltage"].__setitem__("E_step_V", v), "E_step_V"),
        ("E_step_allowable_V", 2954.73, lambda d, v: d["grid_design"]["allowable_limits"].__setitem__("E_step_allowable_V", v), "E_step_allowable_V"),
    ],
)
def test_21_finite_nested_conflicting_with_toplevel_nan(operand_name: str, nested_val: float, nested_locator, toplevel_key: str):
    """21. A finite nested operand conflicting with top-level NaN must be rejected (never silently ignored)."""
    data = _canonical_valid_earth_grid_data()
    nested_locator(data, nested_val)
    data[toplevel_key] = float("nan")

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, f"Top-level NaN for {operand_name} must not be ignored"
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert "non-finite" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


@pytest.mark.parametrize(
    ("bad_val", "desc"),
    [
        (float("inf"), "positive infinity"),
        (float("-inf"), "negative infinity"),
        ("not_a_number", "string malformed value"),
        ({"invalid": "structure"}, "nested dict as value"),
    ],
)
def test_22_infinity_and_malformed_values_in_duplicate_sources(bad_val, desc: str):
    """22. Infinity and malformed values in duplicate sources must fail closed."""
    # Test top-level bad value with valid nested value
    data = _canonical_valid_earth_grid_data()
    data["E_mesh_V"] = bad_val

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, f"Top-level {desc} must fail closed"
    assert val_res["safety_status"] == "NOT_EVALUATED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"

    # Test nested bad value with valid top-level value
    data2 = _canonical_valid_earth_grid_data()
    data2["grid_design"]["mesh_voltage"]["E_mesh_V"] = bad_val
    data2["E_mesh_V"] = 283.56

    val_res2 = _validate_engineering_output_internal("earth_grid", data2)
    assert val_res2["valid"] is False, f"Nested {desc} must fail closed even with valid top-level"
    assert val_res2["safety_status"] == "NOT_EVALUATED"

    rec2 = _build_validation_record("earth_grid", data2, val_res2)
    assert rec2["validation_result"] != "PASS"


@pytest.mark.parametrize(
    ("alias_setup", "alias_desc"),
    [
        (
            lambda d: d.update({"mesh_voltage_v": 300.0}),
            "data.mesh_voltage_v vs nested E_mesh_V (283.56)",
        ),
        (
            lambda d: d["grid_design"]["mesh_voltage"].update({"mesh_voltage_v": 450.0}),
            "grid_design.mesh_voltage.mesh_voltage_v vs E_mesh_V",
        ),
        (
            lambda d: d.update({"E_touch_V": 700.0}),
            "data.E_touch_V vs nested E_touch_perimeter_V (641.30)",
        ),
        (
            lambda d: d["grid_design"]["touch_voltage"].update({"E_touch_V": 750.0}),
            "grid_design.touch_voltage.E_touch_V vs E_touch_perimeter_V",
        ),
        (
            lambda d: d.update({"step_voltage_v": 150.0}),
            "data.step_voltage_v vs nested E_step_V (93.84)",
        ),
        (
            lambda d: d["grid_design"]["step_voltage"].update({"step_voltage_v": 200.0}),
            "grid_design.step_voltage.step_voltage_v vs E_step_V",
        ),
        (
            lambda d: d.update({"allowable_touch_voltage_v": 800.0}),
            "data.allowable_touch_voltage_v vs nested E_touch_allowable_V (905.21)",
        ),
    ],
)
def test_23_conflicts_across_all_supported_aliases(alias_setup, alias_desc: str):
    """23. Conflicts across all supported nested/top-level aliases must be detected and rejected."""
    data = _canonical_valid_earth_grid_data()
    alias_setup(data)

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, f"Conflict in {alias_desc} must produce valid=False"
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert "conflicting values detected" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


@pytest.mark.parametrize(
    "field_name,bool_val",
    [
        ("L_effective_m", True),
        ("L_effective_m", False),
        ("L_total_conductor_m", True),
        ("L_total_conductor_m", False),
    ],
)
def test_24_grounding_conductor_length_boolean_rejected(field_name: str, bool_val: bool):
    """24. Boolean values in grounding conductor length must be rejected fail-closed."""
    data = _canonical_valid_earth_grid_data()
    data["grid_design"]["mesh_voltage"][field_name] = bool_val

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert "boolean value forbidden" in val_res["reason"].lower() or "invalid boolean" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


@pytest.mark.parametrize(
    "field_name,bad_val",
    [
        ("L_effective_m", 0.0),
        ("L_effective_m", -10.0),
        ("L_total_conductor_m", 0.0),
        ("L_total_conductor_m", -50.0),
    ],
)
def test_25_grounding_conductor_length_zero_or_negative_rejected(field_name: str, bad_val: float):
    """25. Zero or negative grounding conductor lengths must be rejected fail-closed."""
    data = _canonical_valid_earth_grid_data()
    data["grid_design"]["mesh_voltage"][field_name] = bad_val

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False
    assert val_res["safety_status"] == "NOT_EVALUATED"
    assert "invalid grounding conductor length" in val_res["reason"].lower() or "non-positive" in val_res["reason"].lower()

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


@pytest.mark.parametrize(
    "field_name,nonfinite_val,desc",
    [
        ("L_effective_m", float("nan"), "NaN in L_effective_m"),
        ("L_effective_m", float("inf"), "Inf in L_effective_m"),
        ("L_effective_m", "bad_length_str", "string in L_effective_m"),
        ("L_total_conductor_m", float("nan"), "NaN in L_total_conductor_m"),
        ("L_total_conductor_m", float("inf"), "Inf in L_total_conductor_m"),
        ("L_total_conductor_m", "bad_length_str", "string in L_total_conductor_m"),
    ],
)
def test_26_grounding_conductor_length_nan_inf_malformed_rejected(field_name: str, nonfinite_val, desc: str):
    """26. Non-finite or malformed grounding conductor length must be rejected fail-closed."""
    data = _canonical_valid_earth_grid_data()
    data["grid_design"]["mesh_voltage"][field_name] = nonfinite_val

    val_res = _validate_engineering_output_internal("earth_grid", data)
    assert val_res["valid"] is False, f"Expected rejection for {desc}"
    assert val_res["safety_status"] == "NOT_EVALUATED"

    rec = _build_validation_record("earth_grid", data, val_res)
    assert rec["validation_result"] != "PASS"


def test_27_grounding_conductor_length_conflicting_duplicate_sources_rejected():
    """27. Conflicting duplicate sources for conductor length cannot be silently ignored."""
    # Test L_effective_m conflict between nested and top-level
    data1 = _canonical_valid_earth_grid_data()
    data1["grid_design"]["mesh_voltage"]["L_effective_m"] = 500.0
    data1["L_effective_m"] = 300.0  # conflicting duplicate

    val_res1 = _validate_engineering_output_internal("earth_grid", data1)
    assert val_res1["valid"] is False
    assert val_res1["safety_status"] == "NOT_EVALUATED"
    assert "conflicting values detected" in val_res1["reason"].lower()

    rec1 = _build_validation_record("earth_grid", data1, val_res1)
    assert rec1["validation_result"] != "PASS"

    # Test L_total_conductor_m conflict between nested and top-level
    data2 = _canonical_valid_earth_grid_data()
    data2["grid_design"]["mesh_voltage"]["L_total_conductor_m"] = 450.0
    data2["L_total_conductor_m"] = 200.0  # conflicting duplicate

    val_res2 = _validate_engineering_output_internal("earth_grid", data2)
    assert val_res2["valid"] is False
    assert val_res2["safety_status"] == "NOT_EVALUATED"
    assert "conflicting values detected" in val_res2["reason"].lower()

    rec2 = _build_validation_record("earth_grid", data2, val_res2)
    assert rec2["validation_result"] != "PASS"


