"""
tests/test_claims_audit_execution_based.py — Unit Tests for Execution-Based Claims Auditor.

Validates that scripts/claims_audit.py strictly enforces empirical execution evidence
and rejects benchmark-file-existence shortcuts, failed validations, SHA mismatches,
missing actual values, missing units, missing per-record SHAs, and incomplete Earth Grid evidence.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from scripts.claims_audit import (
    INVARIANT_BENCHMARKS,
    NUMERICAL_BENCHMARKS,
    audit_claims,
)


def _build_valid_matrix_fixture(
    runtime_sha: str = "4482f8bbbbd8eed9c66e84e4b9aed55e5e1ae923",
    harness_sha: str = "5ed1d61625b54c6c5934faea7ae92bb289e6b1c3",
) -> Dict[str, Any]:
    """Construct an authoritative mock capability matrix with verified records."""
    return {
        "audit_metadata": {
            "candidate_release_sha": runtime_sha,
            "verification_harness_sha": harness_sha,
        },
        "capabilities": [
            {
                "capability_id": "load_flow",
                "validation_record": {
                    "capability_id": "load_flow",
                    "actual_values": {"bus_voltages_count": 9, "bus_voltages": {"1": 1.0, "2": 1.0}},
                    "units": "pu",
                    "solver_state": "converged",
                    "validation_category": "REFERENCE_BENCHMARK_MATCH",
                    "numerical_reference": "IEEE 9-bus WSCC Benchmark Voltages (Anderson & Fouad / IEEE 3002.7)",
                    "expected_tolerance": "<= 2.0%",
                    "measured_deviation": "1.363%",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
            {
                "capability_id": "short_circuit",
                "validation_record": {
                    "capability_id": "short_circuit",
                    "actual_values": {"ik_double_prime_ka": 1.767},
                    "units": "kA",
                    "solver_state": "converged",
                    "validation_category": "REFERENCE_BENCHMARK_MATCH",
                    "numerical_reference": "IEC 60909 Initial Symmetrical Short-Circuit Current (Bus 4 3-phase fault 1.767 kA)",
                    "expected_tolerance": "<= 5.0%",
                    "measured_deviation": "0.12%",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
            {
                "capability_id": "earth_grid",
                "validation_record": {
                    "capability_id": "earth_grid",
                    "actual_values": {
                        "e_mesh_v": 283.56,
                        "e_touch_allowable_v": 905.21,
                        "e_touch_perimeter_v": 641.30,
                        "e_step_v": 93.84,
                        "e_step_allowable_v": 2954.73,
                        "actual_comparison_outcomes": {
                            "e_mesh_safe": True,
                            "e_touch_safe": True,
                            "e_step_safe": True,
                        },
                        "safety_status": "SAFETY_LIMITS_CHECK_PASSED",
                    },
                    "units": "V",
                    "solver_state": "completed",
                    "validation_category": "ENGINEERING_INVARIANTS_PASS",
                    "numerical_reference": "IEEE 80-2013 Annex B Grounding Grid Equations (Safety Limits Check: E_mesh <= E_touch_allowable, E_touch_perimeter <= E_touch_allowable, E_step <= E_step_allowable)",
                    "expected_tolerance": "Mesh/Touch <= Allowable touch voltage; Step <= Allowable step voltage",
                    "measured_deviation": "Mesh 283.56V <= TouchAllow 905.21V (Margin: 621.65V); Step 93.84V <= StepAllow 2954.73V (Margin: 2860.89V)",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
            {
                "capability_id": "harmonic_analysis",
                "validation_record": {
                    "capability_id": "harmonic_analysis",
                    "actual_values": {"max_thd_pct": 2.02, "applicable_limit_pct": 5.0},
                    "units": "%",
                    "solver_state": "completed",
                    "validation_category": "ENGINEERING_INVARIANTS_PASS",
                    "numerical_reference": "IEEE 519-2022 Table 1 Voltage THD Limit (<= 5.0% for V <= 69 kV)",
                    "expected_tolerance": "<= 5.0%",
                    "measured_deviation": "2.02% THD (<= 5.0% limit)",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
            {
                "capability_id": "motor_starting",
                "validation_record": {
                    "capability_id": "motor_starting",
                    "actual_values": {"voltage_dip_pct": 14.8},
                    "units": "%",
                    "solver_state": "completed",
                    "validation_category": "ENGINEERING_INVARIANTS_PASS",
                    "numerical_reference": "IEEE 399 Dynamic Motor Starting Simulation Envelope (0 < dip <= 25.0%)",
                    "expected_tolerance": "0.0 < dip <= 25.0%",
                    "measured_deviation": "14.8% dip",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
            {
                "capability_id": "cable_sizing",
                "validation_record": {
                    "capability_id": "cable_sizing",
                    "actual_values": {"derated_ampacity_a": 278.0, "cross_section_mm2": 70.0},
                    "units": "A",
                    "solver_state": "completed",
                    "validation_category": "ENGINEERING_INVARIANTS_PASS",
                    "numerical_reference": "IEC 60364-5-52 Ampacity Derating (Table B.52.4)",
                    "expected_tolerance": "Exact formula verification",
                    "measured_deviation": "0.00%",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
            {
                "capability_id": "protection_coordination",
                "validation_record": {
                    "capability_id": "protection_coordination",
                    "actual_values": {"relay_points_verified": 4, "minimum_cti_margin_s": 0.35},
                    "units": "s",
                    "solver_state": "completed",
                    "validation_category": "ENGINEERING_INVARIANTS_PASS",
                    "numerical_reference": "IEC 60255-151 / IEEE 242 Coordination Time Interval (CTI >= 0.20s)",
                    "expected_tolerance": "CTI >= 0.20s",
                    "measured_deviation": "Min CTI margin: 0.35s (>= 0.20s required)",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
            {
                "capability_id": "battery_storage",
                "validation_record": {
                    "capability_id": "battery_storage",
                    "actual_values": {"power_capacity_kw": 500.0, "energy_capacity_kwh": 2000.0},
                    "units": "kW, kWh",
                    "solver_state": "completed",
                    "validation_category": "ENGINEERING_INVARIANTS_PASS",
                    "numerical_reference": "IEC 62933-2-1 Battery Storage Sizing and Dispatch Invariants",
                    "expected_tolerance": "Energy conservation & state-of-charge limits",
                    "measured_deviation": "In-bounds operation",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
            {
                "capability_id": "renewable_integration",
                "validation_record": {
                    "capability_id": "renewable_integration",
                    "actual_values": {"ac_capacity_kw": 1000.0, "poi_voltage_pu": 1.01},
                    "units": "kW",
                    "solver_state": "completed",
                    "validation_category": "ENGINEERING_INVARIANTS_PASS",
                    "numerical_reference": "IEEE 1547-2018 Interconnection Voltage Regulation",
                    "expected_tolerance": "0.80 <= V_poi <= 1.20 pu",
                    "measured_deviation": "V_poi=1.01 pu",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
            {
                "capability_id": "arc_flash",
                "validation_record": {
                    "capability_id": "arc_flash",
                    "actual_values": {"incident_energy_cal_per_cm2": 4.2, "arc_flash_boundary_mm": 1200.0},
                    "units": "cal/cm², mm",
                    "solver_state": "completed",
                    "validation_category": "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
                    "numerical_reference": "IEEE 1584-2018 Annex D Parametric Hazard Screening (Educational)",
                    "expected_tolerance": "Parametric screening model",
                    "measured_deviation": "Simplified educational model (screening only; no certified PPE labeling)",
                    "validation_result": "PASS",
                    "runtime_sha": runtime_sha,
                    "harness_sha": harness_sha,
                },
            },
        ],
    }


def test_claims_audit_passes_when_all_execution_records_valid():
    """Verify that claims_audit passes and counts all categories accurately when execution records are valid."""
    matrix = _build_valid_matrix_fixture()
    summary = audit_claims(
        matrix_data=matrix,
        expected_runtime_sha="4482f8bbbbd8eed9c66e84e4b9aed55e5e1ae923",
        expected_harness_sha="5ed1d61625b54c6c5934faea7ae92bb289e6b1c3",
        strict=True,
    )

    assert summary.missing_evidence_count == 0
    assert summary.failed_validations_count == 0
    assert summary.stale_or_mismatched_sha_count == 0
    assert summary.untested_claims_count == 0

    assert summary.numerical_benchmarks_verified_count == 3  # IEEE 3002, IEEE 3002.7, IEC 60909
    assert summary.physical_invariants_verified_count == 8   # IEEE 80, 519, 399, 1547, 1584, IEC 60255, 60364, 62933
    assert summary.textual_references_present_count >= 4    # NFPA 70E, ANSI Z535, IEEE 141, IEEE 242


def test_claims_audit_fails_when_benchmark_file_exists_but_no_execution_record():
    """Requirement 1: Existing benchmark file with no execution record must fail (no file.is_file() shortcut)."""
    matrix = _build_valid_matrix_fixture()
    matrix["capabilities"] = [c for c in matrix["capabilities"] if c["capability_id"] != "load_flow"]

    summary = audit_claims(matrix_data=matrix, strict=True)

    assert summary.missing_evidence_count >= 1
    r_3002 = next(r for r in summary.results if r.standard_name == "IEEE 3002")
    assert r_3002.benchmark_status == "UNVERIFIED"
    assert r_3002.validation_result == "UNVERIFIED"
    assert "No execution record found" in r_3002.rejection_reason


def test_claims_audit_fails_when_capability_record_missing():
    """Requirement 2: Missing capability record in matrix causes UNVERIFIED verdict and nonzero error count."""
    matrix = _build_valid_matrix_fixture()
    matrix["capabilities"] = [c for c in matrix["capabilities"] if c["capability_id"] != "short_circuit"]

    summary = audit_claims(matrix_data=matrix, strict=True)

    assert summary.missing_evidence_count >= 1
    r_60909 = next(r for r in summary.results if r.standard_name == "IEC 60909")
    assert r_60909.benchmark_status == "UNVERIFIED"
    assert r_60909.validation_result == "UNVERIFIED"
    assert "Missing executed capability record" in r_60909.notes


def test_claims_audit_fails_when_record_has_validation_result_fail():
    """Requirement 3: Execution record with validation_result=FAIL must reject the claim."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "earth_grid":
            c["validation_record"]["validation_result"] = "FAIL"
            c["validation_record"]["reason"] = "Mesh voltage 1164V exceeded allowable 840V"

    summary = audit_claims(matrix_data=matrix, strict=True)

    assert summary.failed_validations_count >= 1
    r_ieee80 = next(r for r in summary.results if r.standard_name == "IEEE 80")
    assert r_ieee80.benchmark_status == "FAIL"
    assert r_ieee80.validation_result == "FAIL"
    assert "Validation result was FAIL" in r_ieee80.rejection_reason


def test_claims_audit_fails_when_record_has_validation_result_unverified():
    """Requirement 4: Execution record with validation_result=UNVERIFIED must not pass."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "short_circuit":
            c["validation_record"]["validation_result"] = "UNVERIFIED"

    summary = audit_claims(matrix_data=matrix, strict=True)

    assert summary.failed_validations_count >= 1
    r_60909 = next(r for r in summary.results if r.standard_name == "IEC 60909")
    assert r_60909.benchmark_status == "UNVERIFIED"
    assert r_60909.validation_result == "UNVERIFIED"


def test_claims_audit_fails_when_missing_actual_values():
    """Requirement 5: Missing or empty actual values must classify the standard as UNVERIFIED."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "cable_sizing":
            c["validation_record"]["actual_values"] = {}

    summary = audit_claims(matrix_data=matrix, strict=True)

    assert summary.missing_evidence_count >= 1
    r_cable = next(r for r in summary.results if r.standard_name == "IEC 60364")
    assert r_cable.benchmark_status == "UNVERIFIED"
    assert "Missing or empty actual measured values" in r_cable.rejection_reason


def test_claims_audit_fails_when_missing_units():
    """Requirement 6: Missing or mismatched units must classify the standard as UNVERIFIED."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "motor_starting":
            c["validation_record"]["units"] = None

    summary = audit_claims(matrix_data=matrix, strict=True)

    assert summary.missing_evidence_count >= 1
    r_motor = next(r for r in summary.results if r.standard_name == "IEEE 399")
    assert r_motor.benchmark_status == "UNVERIFIED"
    assert "Units mismatch or missing" in r_motor.rejection_reason


def test_claims_audit_fails_when_tolerance_or_deviation_missing():
    """Requirement 7: Missing numerical tolerance or measured deviation must classify standard as UNVERIFIED."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "short_circuit":
            c["validation_record"]["measured_deviation"] = None
        if c["capability_id"] == "load_flow":
            c["validation_record"]["expected_tolerance"] = None

    summary = audit_claims(matrix_data=matrix, strict=True)

    assert summary.missing_evidence_count >= 2
    r_short = next(r for r in summary.results if r.standard_name == "IEC 60909")
    assert r_short.benchmark_status == "UNVERIFIED"
    assert "measured deviation" in r_short.rejection_reason.lower()

    r_lf = next(r for r in summary.results if r.standard_name == "IEEE 3002")
    assert r_lf.benchmark_status == "UNVERIFIED"
    assert "expected tolerance" in r_lf.rejection_reason.lower()


def test_claims_audit_fails_when_runtime_sha_differs_from_declared_runtime():
    """Requirement 8: Stale or mismatched runtime SHA provenance must be flagged and rejected."""
    matrix = _build_valid_matrix_fixture(runtime_sha="4482f8bbbbd8eed9c66e84e4b9aed55e5e1ae923")

    summary = audit_claims(
        matrix_data=matrix,
        expected_runtime_sha="8f2c2ad6757929ab49cf44fd6d18f352a061fe90",
        expected_harness_sha="5ed1d61625b54c6c5934faea7ae92bb289e6b1c3",
        strict=True,
    )

    assert summary.stale_or_mismatched_sha_count > 0
    r_3002 = next(r for r in summary.results if r.standard_name == "IEEE 3002")
    assert r_3002.benchmark_status == "UNVERIFIED"
    assert "Runtime SHA mismatch" in r_3002.rejection_reason


def test_claims_audit_fails_when_harness_sha_differs_from_declared_harness():
    """Requirement 9: Stale or mismatched test harness SHA provenance must be rejected."""
    matrix = _build_valid_matrix_fixture(
        runtime_sha="4482f8bbbbd8eed9c66e84e4b9aed55e5e1ae923",
        harness_sha="5ed1d61625b54c6c5934faea7ae92bb289e6b1c3",
    )

    summary = audit_claims(
        matrix_data=matrix,
        expected_runtime_sha="4482f8bbbbd8eed9c66e84e4b9aed55e5e1ae923",
        expected_harness_sha="ffffffffffffffffffffffffffffffffffffffff",
        strict=True,
    )

    assert summary.stale_or_mismatched_sha_count > 0
    r_60909 = next(r for r in summary.results if r.standard_name == "IEC 60909")
    assert r_60909.benchmark_status == "UNVERIFIED"
    assert "Harness SHA mismatch" in r_60909.rejection_reason


def test_claims_audit_textual_reference_only_never_grants_numerical_or_engineering_pass():
    """Requirement 10: Guidance standards must NEVER be granted NUMERICAL_BENCHMARK_MATCH or ENGINEERING_INVARIANTS_PASS."""
    matrix = _build_valid_matrix_fixture()
    summary = audit_claims(matrix_data=matrix, strict=True)

    guidance_names = ["NFPA 70E", "ANSI Z535", "IEEE 141", "IEEE 242", "IEC 61850"]
    for gname in guidance_names:
        matches = [r for r in summary.results if r.standard_name == gname]
        if matches:
            r = matches[0]
            assert r.benchmark_status == "TEST_REFERENCE_PRESENT"
            assert r.validation_result == "UNVERIFIED"
            assert r.audit_verdict == "TEST_REFERENCE_PRESENT"
            assert r.benchmark_status not in ("NUMERICAL_BENCHMARK_MATCH", "ENGINEERING_INVARIANTS_PASS")


def test_claims_audit_fails_when_record_omits_runtime_sha():
    """Task 2: Record missing runtime_sha must cause strict audit failure (no fallback to matrix metadata)."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "load_flow":
            c["validation_record"]["runtime_sha"] = None

    summary = audit_claims(matrix_data=matrix, strict=True)
    assert summary.stale_or_mismatched_sha_count >= 1
    r = next(r for r in summary.results if r.standard_name == "IEEE 3002")
    assert r.benchmark_status == "UNVERIFIED"
    assert "Missing runtime_sha" in r.rejection_reason


def test_claims_audit_fails_when_record_omits_harness_sha():
    """Task 2: Record missing harness_sha must cause strict audit failure (no fallback to matrix metadata)."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "earth_grid":
            c["validation_record"]["harness_sha"] = None

    summary = audit_claims(matrix_data=matrix, strict=True)
    assert summary.stale_or_mismatched_sha_count >= 1
    r = next(r for r in summary.results if r.standard_name == "IEEE 80")
    assert r.benchmark_status == "UNVERIFIED"
    assert "Missing harness_sha" in r.rejection_reason


def test_claims_audit_fails_when_metadata_has_sha_but_record_omits_it():
    """Task 2: Valid metadata SHAs must NOT fall back onto records omitting their own SHAs."""
    matrix = _build_valid_matrix_fixture(
        runtime_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        harness_sha="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    )
    # Ensure audit_metadata has valid SHAs
    assert matrix["audit_metadata"]["candidate_release_sha"] == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    # But strip SHA from one execution record
    for c in matrix["capabilities"]:
        if c["capability_id"] == "motor_starting":
            c["validation_record"]["runtime_sha"] = None

    summary = audit_claims(
        matrix_data=matrix,
        expected_runtime_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        expected_harness_sha="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        strict=True,
    )
    assert summary.stale_or_mismatched_sha_count >= 1
    r = next(r for r in summary.results if r.standard_name == "IEEE 399")
    assert r.benchmark_status == "UNVERIFIED"
    assert "Missing runtime_sha in execution record" in r.rejection_reason


def test_claims_audit_fails_when_earth_grid_touch_perimeter_missing():
    """Task 2: Earth Grid record missing actual perimeter touch voltage must be rejected."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "earth_grid":
            del c["validation_record"]["actual_values"]["e_touch_perimeter_v"]

    summary = audit_claims(matrix_data=matrix, strict=True)
    assert summary.missing_evidence_count >= 1
    r = next(r for r in summary.results if r.standard_name == "IEEE 80")
    assert r.benchmark_status == "UNVERIFIED"
    assert "e_touch_perimeter_v" in r.rejection_reason


def test_claims_audit_fails_when_earth_grid_step_voltage_missing():
    """Task 2: Earth Grid record missing actual step voltage must be rejected."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "earth_grid":
            del c["validation_record"]["actual_values"]["e_step_v"]

    summary = audit_claims(matrix_data=matrix, strict=True)
    assert summary.missing_evidence_count >= 1
    r = next(r for r in summary.results if r.standard_name == "IEEE 80")
    assert r.benchmark_status == "UNVERIFIED"
    assert "e_step_v" in r.rejection_reason


def test_claims_audit_fails_when_earth_grid_allowable_step_missing():
    """Task 2: Earth Grid record missing allowable step voltage must be rejected."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "earth_grid":
            del c["validation_record"]["actual_values"]["e_step_allowable_v"]

    summary = audit_claims(matrix_data=matrix, strict=True)
    assert summary.missing_evidence_count >= 1
    r = next(r for r in summary.results if r.standard_name == "IEEE 80")
    assert r.benchmark_status == "UNVERIFIED"
    assert "e_step_allowable_v" in r.rejection_reason


def test_claims_audit_fails_when_earth_grid_comparisons_missing_or_false():
    """Task 2: Earth Grid record with missing or failed comparison outcomes must be rejected."""
    # Case A: comparison outcomes dict missing
    matrix_a = _build_valid_matrix_fixture()
    for c in matrix_a["capabilities"]:
        if c["capability_id"] == "earth_grid":
            del c["validation_record"]["actual_values"]["actual_comparison_outcomes"]

    summary_a = audit_claims(matrix_data=matrix_a, strict=True)
    assert summary_a.missing_evidence_count >= 1
    r_a = next(r for r in summary_a.results if r.standard_name == "IEEE 80")
    assert r_a.benchmark_status == "UNVERIFIED"

    # Case B: one comparison outcome is False
    matrix_b = _build_valid_matrix_fixture()
    for c in matrix_b["capabilities"]:
        if c["capability_id"] == "earth_grid":
            c["validation_record"]["actual_values"]["actual_comparison_outcomes"]["e_mesh_safe"] = False

    summary_b = audit_claims(matrix_data=matrix_b, strict=True)
    assert summary_b.missing_evidence_count >= 1
    r_b = next(r for r in summary_b.results if r.standard_name == "IEEE 80")
    assert r_b.benchmark_status == "UNVERIFIED"


def test_claims_audit_fails_when_caller_claims_pass_with_incomplete_earth_grid_data():
    """Task 2: Caller-supplied validation_result='PASS' is rejected if safety operands are incomplete."""
    matrix = _build_valid_matrix_fixture()
    for c in matrix["capabilities"]:
        if c["capability_id"] == "earth_grid":
            # Caller says PASS, but stripped step voltage
            c["validation_record"]["validation_result"] = "PASS"
            c["validation_record"]["actual_values"] = {
                "e_mesh_v": 283.56,
                "e_touch_allowable_v": 905.21,
            }

    summary = audit_claims(matrix_data=matrix, strict=True)
    assert summary.missing_evidence_count >= 1
    r = next(r for r in summary.results if r.standard_name == "IEEE 80")
    assert r.benchmark_status == "UNVERIFIED"
    assert "Missing required Earth Grid fields" in r.rejection_reason
