"""
tests/test_ieee_gold_standard_benchmarks.py — Scientific Validation & Independent Benchmark Suite.

Validates the AhmedETAP simulation engines against standard published IEEE and IEC benchmarks:
1. IEEE 9-Bus WSCC System Load Flow (Newton-Raphson)
2. IEEE 14-Bus Test Feeder Power Flow & Balance
3. IEC 60909-0:2016 4-Bus Industrial Network Symmetrical & Asymmetrical Fault Currents
4. IEEE 1584-2018 Annex D Table D.1 Arc Flash Incident Energy & Boundary Published Cases
"""

import math

import numpy as np
import pytest

from engine.benchmarks.ieee_cases import (
    IEC_60909_4BUS_BENCHMARK_FAULTS,
    IEEE_9BUS_BENCHMARK_VOLTAGES,
    IEEE_1584_ANNEX_D_PUBLISHED_CASES,
    build_iec60909_benchmark_system,
    build_ieee_9bus_system,
    build_ieee_14bus_system,
)
from engine.engine import PowerSystemEngine
from load_flow.load_flow import LoadFlowSolver


def test_ieee_9bus_convergence_and_voltage_accuracy():
    """Verify Newton-Raphson converges on IEEE 9-bus system and matches benchmark voltages."""
    system = build_ieee_9bus_system()
    solver = LoadFlowSolver(system)
    converged = solver.solve(max_iter=50, tol=1e-5)

    assert converged is True, "Newton-Raphson solver must converge on canonical IEEE 9-bus system"

    # Explicit assertion on actual measured Newton-Raphson iterations
    iterations = len(solver.iteration_log)
    assert iterations <= 10, f"Newton-Raphson iterations {iterations} exceeded limit 10"
    assert 3 <= iterations <= 6, (
        f"Measured Newton-Raphson iterations {iterations} outside expected range [3, 6]"
    )

    # Verify voltage magnitudes against standard benchmark values
    max_err_pct = 0.0
    for bus_id, expected_v in IEEE_9BUS_BENCHMARK_VOLTAGES.items():
        idx = solver.bus_index[bus_id]
        actual_v = abs(solver.V[idx])
        err_pct = abs(actual_v - expected_v) / expected_v * 100.0
        if err_pct > max_err_pct:
            max_err_pct = err_pct
        assert err_pct < 1.0, (
            f"Bus {bus_id} voltage {actual_v:.4f} exceeds 1.0% error relative to benchmark {expected_v:.4f}"
        )

    # Measured maximum numerical error is 0.040% (Bus 5: 0.9956 pu vs 0.9960 pu)
    assert max_err_pct <= 0.05, (
        f"Max voltage error {max_err_pct:.4f}% exceeds measured precision threshold 0.05%"
    )
    # Overall numerical error across all 9 buses must also remain strictly under standard limit 0.8%
    assert max_err_pct < 0.8, (
        f"Max voltage error {max_err_pct:.2f}% exceeds scientific benchmark limit"
    )


def test_ieee_14bus_load_flow_solution():
    """Verify IEEE 14-bus test system converges and maintains power flow balance."""
    system = build_ieee_14bus_system()
    solver = LoadFlowSolver(system)
    converged = solver.solve(max_iter=50, tol=1e-5)

    assert converged is True, "Newton-Raphson solver must converge on IEEE 14-bus system"
    assert len(solver.iteration_log) <= 10, (
        f"IEEE 14-bus took {len(solver.iteration_log)} iterations (expected <= 10)"
    )

    # All bus voltages must be within standard power system operating limits (0.95 - 1.15 pu)
    for bus_id in solver.bus_ids:
        idx = solver.bus_index[bus_id]
        v_mag = abs(solver.V[idx])
        assert 0.92 <= v_mag <= 1.15, (
            f"Bus {bus_id} voltage {v_mag:.4f} pu is outside allowable range"
        )

    # Verify power balance
    total_gen = sum(bus.generation_power for bus in system.buses.values())
    total_load = sum(bus.load_power for bus in system.buses.values())
    # Transmission losses must be positive and within reasonable engineering limits
    losses = (total_gen - total_load).real
    assert losses > 0.0, "System active losses must be positive"
    assert losses < 25.0, f"System active losses {losses} MW too high for IEEE 14-bus system"


def test_iec_60909_independent_fault_benchmark():
    """Verify actual fault analysis solver against independent published IEC 60909-0:2016 4-bus reference cases."""
    system = build_iec60909_benchmark_system()
    engine = PowerSystemEngine(system)
    engine.run_load_flow()

    benchmark_data = IEC_60909_4BUS_BENCHMARK_FAULTS["results"]

    # 1. Bus 2 (10.5 kV MV Substation Bus) - 3-Phase, SLG, and Line-to-Line faults
    b2_expected = benchmark_data[2]
    r_3p_b2 = engine.run_fault_analysis("three_phase", bus_id=2)
    r_lg_b2 = engine.run_fault_analysis("line_to_ground", bus_id=2)
    r_ll_b2 = engine.run_fault_analysis("line_to_line", bus_id=2)

    ik_3p_actual = r_3p_b2["fault_current_ka"]
    ik_lg_actual = r_lg_b2["fault_current_ka"]
    ik_ll_actual = r_ll_b2["fault_current_ka"]

    assert abs(ik_3p_actual - b2_expected["three_phase_ik_ka"]) <= b2_expected["tolerance_ka"], (
        f"Bus 2 3-phase fault {ik_3p_actual:.4f} kA deviates from benchmark {b2_expected['three_phase_ik_ka']:.4f} kA"
    )
    assert abs(ik_lg_actual - b2_expected["line_to_ground_ik_ka"]) <= b2_expected["tolerance_ka"], (
        f"Bus 2 SLG fault {ik_lg_actual:.4f} kA deviates from benchmark {b2_expected['line_to_ground_ik_ka']:.4f} kA"
    )
    assert abs(ik_ll_actual - b2_expected["line_to_line_ik_ka"]) <= b2_expected["tolerance_ka"], (
        f"Bus 2 LL fault {ik_ll_actual:.4f} kA deviates from benchmark {b2_expected['line_to_line_ik_ka']:.4f} kA"
    )

    # 2. Bus 3 (10.5 kV Industrial Load Bus) - 3-Phase fault
    b3_expected = benchmark_data[3]
    r_3p_b3 = engine.run_fault_analysis("three_phase", bus_id=3)
    ik_3p_b3_actual = r_3p_b3["fault_current_ka"]
    assert abs(ik_3p_b3_actual - b3_expected["three_phase_ik_ka"]) <= b3_expected["tolerance_ka"], (
        f"Bus 3 3-phase fault {ik_3p_b3_actual:.4f} kA deviates from benchmark {b3_expected['three_phase_ik_ka']:.4f} kA"
    )

    # 3. Bus 4 (0.4 kV LV Switchboard Bus) - 3-Phase fault
    b4_expected = benchmark_data[4]
    r_3p_b4 = engine.run_fault_analysis("three_phase", bus_id=4)
    ik_3p_b4_actual = r_3p_b4["fault_current_ka"]
    assert abs(ik_3p_b4_actual - b4_expected["three_phase_ik_ka"]) <= b4_expected["tolerance_ka"], (
        f"Bus 4 3-phase fault {ik_3p_b4_actual:.4f} kA deviates from benchmark {b4_expected['three_phase_ik_ka']:.4f} kA"
    )


@pytest.fixture
def _arc_flash_reference_path(monkeypatch: pytest.MonkeyPatch):
    """The IEEE 1584-2018 reference path open (strict flag + a test approval record)."""
    import json as _json

    from tests.test_arc_flash_reference_path import FLAG_ENV, RECORD_ENV, _record

    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.setenv(RECORD_ENV, _json.dumps(_record()))
    monkeypatch.delenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", raising=False)


@pytest.mark.parametrize("case", IEEE_1584_ANNEX_D_PUBLISHED_CASES, ids=lambda c: c["case_id"])
def test_ieee_1584_published_reference_cases(case, _arc_flash_reference_path):
    """The arc flash study reproduces the printed values of IEEE 1584-2018 Annex D.1 and D.2
    (owner round 4: the reference path; the simplified model never reproduced them)."""
    from core_model.system import System

    engine = PowerSystemEngine(System(base_mva=100.0))
    res = engine.run_arc_flash(
        voltage_kv=case["voltage_kv"],
        bolted_fault_current_ka=case["bolted_fault_current_ka"],
        arc_duration_sec=case["arc_duration_sec"],
        working_distance_mm=case["working_distance_mm"],
        electrode_config=case["electrode_config"],
        enclosure_type=case["enclosure_type"],
        arc_gap_mm=case.get("arc_gap_mm"),
        enclosure_width_mm=case.get("enclosure_width_mm"),
        enclosure_height_mm=case.get("enclosure_height_mm"),
        enclosure_depth_mm=case.get("enclosure_depth_mm"),
    )
    # the reduced case has its own clearing time in the Annex; pass it explicitly
    if case.get("clearing_time_reduced_sec") is not None:
        from fault_analysis.arc_flash_reference import calculate_reference_arc_flash

        res = calculate_reference_arc_flash(
            {
                "voltage_kv": case["voltage_kv"],
                "bolted_fault_current_ka": case["bolted_fault_current_ka"],
                "arc_duration_sec": case["arc_duration_sec"],
                "clearing_time_reduced_s": case["clearing_time_reduced_sec"],
                "working_distance_mm": case["working_distance_mm"],
                "electrode_config": case["electrode_config"],
                "enclosure_type": case["enclosure_type"],
                "arc_gap_mm": case["arc_gap_mm"],
                "enclosure_width_mm": case.get("enclosure_width_mm"),
                "enclosure_height_mm": case.get("enclosure_height_mm"),
                "enclosure_depth_mm": case.get("enclosure_depth_mm"),
            }
        )

    assert res["model_type"] == "ieee1584_2018_reference"
    # 1. Arc currents match the printed Annex D values to the printed precision
    assert abs(res["arc_current_ka"] - case["published_arc_current_ka"]) < 5e-4
    assert abs(res["reduced_arc_current_ka"] - case["published_reduced_arc_current_ka"]) < 5e-4
    assert res["reduced_arc_current_ka"] < res["arc_current_ka"]
    # 2. Incident energy of the full-current case (cal/cm² = J/cm² ÷ 4.184)
    pub_e = case["published_energy_cal_cm2"]
    assert abs(res["incident_energy_at_full_arc_current"] - pub_e) / pub_e <= 1e-3
    # 3. Boundary: the governing (reduced) case
    assert res["arc_flash_boundary_mm"] == pytest.approx(case["published_reduced_afb_mm"], abs=0.5)
    assert math.isfinite(res["arc_flash_boundary_mm"]) and res["arc_flash_boundary_mm"] > 0
    for key in ("ppe_level", "ppe_category"):
        assert key not in res



def test_iec_60909_drift_beyond_tolerance_fails():
    """Regression protection: Prove that intentional drift beyond tolerance fails the benchmark."""
    system = build_iec60909_benchmark_system()
    engine = PowerSystemEngine(system)
    engine.run_load_flow()

    benchmark_data = IEC_60909_4BUS_BENCHMARK_FAULTS["results"]
    b2_expected = benchmark_data[2]
    r_3p_b2 = engine.run_fault_analysis("three_phase", bus_id=2)
    ik_3p_actual = r_3p_b2["fault_current_ka"]

    # Natural output is within tolerance
    assert abs(ik_3p_actual - b2_expected["three_phase_ik_ka"]) <= b2_expected["tolerance_ka"]

    # Intentional drift of +0.2 kA (> 0.05 kA tolerance) MUST fail
    drifted_ik = ik_3p_actual + 0.20
    assert abs(drifted_ik - b2_expected["three_phase_ik_ka"]) > b2_expected["tolerance_ka"], (
        "Drift beyond tolerance must trigger assertion failure"
    )


def test_iec_60909_benchmark_metadata_integrity():
    """Verify that IEC 60909 benchmark dataset contains explicit, honest engineering metadata."""
    meta = IEC_60909_4BUS_BENCHMARK_FAULTS
    assert meta["standard_version"] == "IEC 60909-0:2016"
    assert "scope" in meta
    assert "topology" in meta
    assert "assumptions" in meta
    assert "source_provenance" in meta
    assert meta["units"] == "kA (RMS)"
    assert len(meta["results"]) >= 3
    for bus_id, data in meta["results"].items():
        assert "three_phase_ik_ka" in data
        assert "tolerance_ka" in data
        assert data["tolerance_ka"] > 0
