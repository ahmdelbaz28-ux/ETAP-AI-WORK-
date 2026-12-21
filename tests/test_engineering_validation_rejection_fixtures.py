"""
tests/test_engineering_validation_rejection_fixtures.py

Authoritative falsification and rejection fixture test suite for validate_engineering_output.
Strictly ensures that numerical invariants, IEEE/IEC benchmark tolerances, and physical
plausibility limits fail closed when invalid, corrupted, or non-compliant data is presented.
"""

from __future__ import annotations

import math

from engine.benchmarks.ieee_cases import IEEE_9BUS_BENCHMARK_VOLTAGES
from scripts.test_all_engineering_capabilities import validate_engineering_output


def test_load_flow_falsification_fixtures():
    # 1. Non-dict output
    assert validate_engineering_output("load_flow", ["not", "a", "dict"])["valid"] is False

    # 2. Missing bus results
    assert validate_engineering_output("load_flow", {"converged": True})["valid"] is False

    # 3. Voltage out of physical bounds (< 0.70 pu or > 1.30 pu)
    invalid_buses_low = {str(i): 0.65 for i in range(1, 10)}
    res = validate_engineering_output("load_flow", {"buses": invalid_buses_low})
    assert res["valid"] is False
    assert "out of physical bounds" in res["reason"]

    invalid_buses_high = {str(i): 1.35 for i in range(1, 10)}
    res = validate_engineering_output("load_flow", {"buses": invalid_buses_high})
    assert res["valid"] is False
    assert "out of physical bounds" in res["reason"]

    # 4. Non-finite voltage (NaN / Inf)
    nan_buses = {str(i): float("nan") if i == 1 else 1.0 for i in range(1, 10)}
    res = validate_engineering_output("load_flow", {"buses": nan_buses})
    assert res["valid"] is False
    assert "Non-finite bus voltage" in res["reason"]

    # 5. Missing required IEEE 9-bus benchmark buses (only 8 buses provided)
    partial_buses = {str(i): 1.0 for i in range(1, 9)}
    res = validate_engineering_output("load_flow", {"buses": partial_buses})
    assert res["valid"] is False
    assert "Missing expected IEEE 9-bus benchmark buses" in res["reason"]

    # 6. IEEE 9-bus benchmark tolerance exceeded (> 2.0% deviation from textbook WSCC)
    deviated_buses = {str(i): IEEE_9BUS_BENCHMARK_VOLTAGES[i] * 1.05 for i in range(1, 10)}
    res = validate_engineering_output("load_flow", {"buses": deviated_buses})
    assert res["valid"] is False
    assert "IEEE 9-bus tolerance exceeded" in res["reason"]

    # 7. Valid IEEE 9-bus benchmark match
    valid_buses = {str(i): IEEE_9BUS_BENCHMARK_VOLTAGES[i] for i in range(1, 10)}
    res = validate_engineering_output("load_flow", {"buses": valid_buses})
    assert res["valid"] is True
    assert res["evidence_category"] == "REFERENCE_BENCHMARK_MATCH"
    assert res["compliance"] == "IEEE 3002.7-2018 (IEEE 9-bus WSCC Benchmark)"


def test_short_circuit_falsification_fixtures():
    # 1. Missing fault current
    assert validate_engineering_output("short_circuit", {"branch_contributions": []})["valid"] is False

    # 2. Negative or zero fault current
    res = validate_engineering_output("short_circuit", {"fault_current_ka": -5.0})
    assert res["valid"] is False
    assert "Plausibility failure" in res["reason"]

    res = validate_engineering_output("short_circuit", {"fault_current_ka": 0.0})
    assert res["valid"] is False

    # 3. Non-finite fault current
    res = validate_engineering_output("short_circuit", {"fault_current_ka": float("inf")})
    assert res["valid"] is False

    # 4. Deviation from Bus 4 3-phase benchmark (1.767 kA +/- 5%)
    res = validate_engineering_output("short_circuit", {
        "fault_current_ka": 2.5,
        "branch_contributions": [{"from": 4, "to": 5, "ik_ka": 1.2}],
        "generator_contributions": [{"gen": "G1", "ik_ka": 1.3}],
    })
    assert res["valid"] is False
    assert "benchmark deviation" in res["reason"]

    # 5. Missing contributions
    res = validate_engineering_output("short_circuit", {"fault_current_ka": 1.767})
    assert res["valid"] is False
    assert "Missing branch or generator contributions" in res["reason"]

    # 6. Valid Bus 4 benchmark
    res = validate_engineering_output("short_circuit", {
        "fault_current_ka": 1.767,
        "branch_contributions": [{"from": 4, "to": 5, "ik_ka": 0.9}],
        "generator_contributions": [{"gen": "G1", "ik_ka": 0.867}],
    })
    assert res["valid"] is True
    assert res["evidence_category"] == "REFERENCE_BENCHMARK_MATCH"
    assert res["compliance"] == "IEC 60909-0:2016"


def test_protection_coordination_falsification_fixtures():
    # 1. Simulated fallback flag
    assert validate_engineering_output("protection_coordination", {"is_simulated": True})["valid"] is False

    # 2. Missing results
    assert validate_engineering_output("protection_coordination", {"results": []})["valid"] is False

    # 3. Invalid or non-tripping operating times
    invalid_res = {
        "results": [
            {"upstream_time": -0.1, "downstream_time": 0.2, "margin": 0.3},
        ]
    }
    assert validate_engineering_output("protection_coordination", invalid_res)["valid"] is False

    # 4. Coordination margin violation (CTI < 0.20s per IEC 60255 / IEEE 242)
    tight_margin = {
        "results": [
            {"upstream_time": 0.35, "downstream_time": 0.20, "margin": 0.15},
        ]
    }
    res = validate_engineering_output("protection_coordination", tight_margin)
    assert res["valid"] is False
    assert "margin violation" in res["reason"]

    # 5. Valid coordination results meeting CTI >= 0.20s (establishes invariant, NOT independent benchmark match)
    valid_coord = {
        "results": [
            {"upstream_time": 0.50, "downstream_time": 0.20, "margin": 0.30},
            {"upstream_time": 0.45, "downstream_time": 0.18, "margin": 0.27},
        ]
    }
    res = validate_engineering_output("protection_coordination", valid_coord)
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"
    assert res["compliance"] == "IEC 60255-151"


def test_harmonic_analysis_falsification_fixtures():
    # 1. Missing THD
    assert validate_engineering_output("harmonic_analysis", {})["valid"] is False

    # 2. Negative or non-finite THD
    assert validate_engineering_output("harmonic_analysis", {"thd_voltage": -1.0})["valid"] is False
    assert validate_engineering_output("harmonic_analysis", {"thd_voltage": float("nan")})["valid"] is False

    # 3. THD limit exceeded (> 5.0% per IEEE 519-2022)
    res = validate_engineering_output("harmonic_analysis", {"thd_voltage": 7.2})
    assert res["valid"] is False
    assert "THD limit exceeded" in res["reason"]

    # 4. Valid THD <= 5.0% (establishes invariant bound, NOT independent spectrum benchmark match)
    res = validate_engineering_output("harmonic_analysis", {"thd_voltage": 2.45})
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"
    assert res["compliance"] == "IEEE 519-2022"


def test_optimal_power_flow_falsification_fixtures():
    # 1. Unconverged solver
    assert validate_engineering_output("optimal_power_flow", {"success": False})["valid"] is False

    # 2. Invalid or non-positive cost
    res = validate_engineering_output("optimal_power_flow", {"success": True, "objective_value": -10.0})
    assert res["valid"] is False

    # 3. Missing generator dispatch
    res = validate_engineering_output("optimal_power_flow", {"success": True, "objective_value": 5420.5})
    assert res["valid"] is False
    assert "Missing generator dispatch" in res["reason"]

    # 4. Arbitrary plausible OPF that does NOT match canonical benchmark -> ENGINEERING_INVARIANTS_PASS
    res = validate_engineering_output("optimal_power_flow", {
        "success": True,
        "objective_value": 5420.5,
        "generator_dispatch": {"G1": 89.2, "G2": 134.1},
    })
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"

    # 5. Canonical 3-bus merit order case matching reference dispatch ($1200, Gen 1 = 80 MW, Gen 2 = 0 MW) -> REFERENCE_BENCHMARK_MATCH
    res_bench_mw = validate_engineering_output("optimal_power_flow", {
        "success": True,
        "objective_value": 1200.0,
        "generator_dispatch": {"1": {"P_MW": 80.0, "Q_MVAR": 0.0}, "2": {"P_MW": 0.0, "Q_MVAR": 0.0}},
    })
    assert res_bench_mw["valid"] is True
    assert res_bench_mw["evidence_category"] == "REFERENCE_BENCHMARK_MATCH"
    assert res_bench_mw.get("benchmark_error_pct", 0) <= 0.5

    # 6. Canonical 3-bus merit order case in PU (cost 12.0 pu, Gen 1 = 0.8 pu, Gen 2 = 0.0 pu)
    res_bench_pu = validate_engineering_output("optimal_power_flow", {
        "success": True,
        "objective_value": 12.0,
        "generator_dispatch": {"1": {"P_MW": 0.8, "Q_MVAR": 0.0}, "2": {"P_MW": 0.0, "Q_MVAR": 0.0}},
    })
    assert res_bench_pu["valid"] is True
    assert res_bench_pu["evidence_category"] == "REFERENCE_BENCHMARK_MATCH"

    # 7. Plausible-but-wrong dispatch when claiming canonical benchmark fails closed
    res_wrong_dispatch = validate_engineering_output("optimal_power_flow", {
        "success": True,
        "objective_value": 1200.0,
        "generator_dispatch": {"1": {"P_MW": 40.0, "Q_MVAR": 0.0}, "2": {"P_MW": 40.0, "Q_MVAR": 0.0}},
        "benchmark_case": "ieee_3bus_merit_order",
    })
    assert res_wrong_dispatch["valid"] is False
    assert "benchmark deviation" in res_wrong_dispatch["reason"]


def test_motor_starting_falsification_fixtures():
    # 1. Missing voltage dip
    assert validate_engineering_output("motor_starting", {})["valid"] is False

    # 2. Voltage dip <= 0 or > 25% (unrealistic bounds)
    assert validate_engineering_output("motor_starting", {"voltage_dip_percent": 0.0})["valid"] is False
    assert validate_engineering_output("motor_starting", {"voltage_dip_percent": 35.0})["valid"] is False
    assert validate_engineering_output("motor_starting", {"voltage_dip_percent": float("nan")})["valid"] is False

    # 3. Dynamic motor starting voltage dip in (0, 25]% is an invariant check, NOT benchmark match
    res = validate_engineering_output("motor_starting", {"voltage_dip_percent": 14.2})
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"
    assert res["compliance"] == "IEEE 399-1997"


def test_transient_stability_falsification_fixtures():
    # 1. CCT out of credible benchmark range (< 0.10s or > 0.40s)
    res = validate_engineering_output("transient_stability", {"critical_clearing_time_s": 0.05})
    assert res["valid"] is False
    assert "CCT out of benchmark range" in res["reason"]

    res = validate_engineering_output("transient_stability", {"critical_clearing_time_s": 0.85})
    assert res["valid"] is False
    assert "CCT out of benchmark range" in res["reason"]

    # 2. Valid CCT in [0.10, 0.40]s is an invariant check, NOT benchmark match
    res = validate_engineering_output("transient_stability", {"critical_clearing_time_s": 0.22})
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"
    assert res["compliance"] == "IEEE 399-1997"


def test_cable_sizing_falsification_fixtures():
    # 1. Missing or invalid ampacity
    assert validate_engineering_output("cable_sizing", {})["valid"] is False
    assert validate_engineering_output("cable_sizing", {"ampacity": {"derated_ampacity_A": -10}})["valid"] is False

    # 2. Derated ampacity exceeds base ampacity (impossible derating)
    res = validate_engineering_output("cable_sizing", {
        "ampacity": {"derated_ampacity_A": 250.0, "base_ampacity_A": 200.0}
    })
    assert res["valid"] is False
    assert "exceeds base ampacity" in res["reason"]

    # 3. Missing required design load when case requires it
    res = validate_engineering_output("cable_sizing", {
        "ampacity": {"derated_ampacity_A": 180.0, "base_ampacity_A": 220.0},
        "requires_design_load": True,
    })
    assert res["valid"] is False
    assert "Missing required design load current" in res["reason"]

    # 4. Derated ampacity less than load current
    res = validate_engineering_output("cable_sizing", {
        "ampacity": {"derated_ampacity_A": 120.0, "base_ampacity_A": 150.0, "load_current_a": 140.0}
    })
    assert res["valid"] is False
    assert "Cable ampacity inadequate" in res["reason"]

    # 5. Valid cable sizing verifies safety invariants, NOT benchmark match
    res = validate_engineering_output("cable_sizing", {
        "ampacity": {"derated_ampacity_A": 180.0, "base_ampacity_A": 220.0, "load_current_a": 140.0, "cross_section_mm2": 50.0}
    })
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"
    assert res["compliance"] == "IEC 60364-5-52:2009"


def test_earth_grid_falsification_fixtures():
    # 1. Mesh voltage exceeds allowable touch voltage (with all 5 IEEE 80 safety parameters present)
    res = validate_engineering_output("earth_grid", {
        "mesh_voltage": {"E_mesh_V": 750.0},
        "touch_voltage": {"E_touch_perimeter_V": 500.0},
        "step_voltage": {"E_step_V": 400.0},
        "allowable_limits": {
            "E_touch_allowable_V": 600.0,
            "E_step_allowable_V": 2000.0,
        },
    })
    assert res["valid"] is False
    assert "exceeds allowable touch voltage" in res["reason"]
    assert res["validation_category"] == "REJECTED_SAFETY_VIOLATION"

    # 2. Missing required allowable touch criteria fails closed on incomplete IEEE 80 parameters
    res = validate_engineering_output("earth_grid", {
        "mesh_voltage": {"mesh_voltage_v": 450.0},
        "requires_safety_criteria": True,
    })
    assert res["valid"] is False
    assert "Missing required safety parameter(s)" in res["reason"]
    assert "E_touch_allowable_V" in res["reason"]

    # 3. Valid earth grid mesh/touch/step voltages within limits verify safety invariants
    res = validate_engineering_output("earth_grid", {
        "mesh_voltage": {"E_mesh_V": 450.0},
        "touch_voltage": {"E_touch_perimeter_V": 480.0},
        "step_voltage": {"E_step_V": 400.0},
        "allowable_limits": {
            "E_touch_allowable_V": 600.0,
            "E_step_allowable_V": 2000.0,
        },
    })
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"
    assert res["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"
    assert res["compliance"] == "SAFETY_LIMITS_CHECK_PASSED"


def test_renewable_integration_falsification_fixtures():
    # 1. POI voltage out of realistic limits
    res = validate_engineering_output("renewable_integration", {
        "solar_pv": {"dc_capacity_kw": 500.0, "ac_capacity_kw": 450.0, "annual_energy_kwh": 750000.0},
        "poi_voltage_pu": 0.72,
    })
    assert res["valid"] is False
    assert "Unrealistic POI voltage" in res["reason"]

    # 2. Power factor below IEEE 1547 requirement (< 0.90)
    res = validate_engineering_output("renewable_integration", {
        "solar_pv": {"dc_capacity_kw": 500.0, "ac_capacity_kw": 450.0, "annual_energy_kwh": 750000.0},
        "power_factor": 0.82,
    })
    assert res["valid"] is False
    assert "power factor violation" in res["reason"]

    # 3. Missing required POI metrics when case requires them
    res = validate_engineering_output("renewable_integration", {
        "solar_pv": {"dc_capacity_kw": 500.0, "ac_capacity_kw": 450.0, "annual_energy_kwh": 750000.0},
        "requires_poi_metrics": True,
    })
    assert res["valid"] is False
    assert "Missing required POI voltage" in res["reason"]

    # 4. Valid renewable integration is an invariant check
    res = validate_engineering_output("renewable_integration", {
        "solar_pv": {"dc_capacity_kw": 500.0, "ac_capacity_kw": 450.0, "annual_energy_kwh": 750000.0},
        "poi_voltage_pu": 1.02,
        "power_factor": 0.95,
    })
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"
    assert res["compliance"] == "IEEE 1547-2018"


def test_battery_storage_falsification_fixtures():
    # 1. Missing sizing or non-dict
    assert validate_engineering_output("battery_storage", {})["valid"] is False

    # 2. Negative capacity
    res = validate_engineering_output("battery_storage", {
        "sizing": {"power_capacity_kw": -50.0, "energy_capacity_kwh": 200.0},
        "dispatch": {"schedule": [10.0]},
    })
    assert res["valid"] is False

    # 3. Missing dispatch
    res = validate_engineering_output("battery_storage", {
        "sizing": {"power_capacity_kw": 500.0, "energy_capacity_kwh": 2000.0},
    })
    assert res["valid"] is False

    # 4. Valid battery storage is an invariant check
    res = validate_engineering_output("battery_storage", {
        "sizing": {"power_capacity_kw": 500.0, "energy_capacity_kwh": 2000.0, "usable_soc_range": [0.1, 0.9]},
        "dispatch": {"schedule": [100.0, -100.0]},
    })
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"
    assert res["compliance"] == "IEC 62933-2-1:2017"


def test_etap_expert_falsification_fixtures():
    # 1. Truncated or empty answer
    assert validate_engineering_output("etap_expert", {"response": "short"})["valid"] is False

    # 2. Missing standard references
    assert validate_engineering_output("etap_expert", {"response": "This is a generic answer without any electrical standards mentioned at all."})["valid"] is False

    # 3. Valid structured answer is an invariant check
    res = validate_engineering_output("etap_expert", {
        "response": "Per IEEE 1584-2018, the procedure for arc flash calculation in ETAP requires specifying system voltage, bolted fault current, and clearing time.",
    })
    assert res["valid"] is True
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"
    assert res["evidence_category"] != "REFERENCE_BENCHMARK_MATCH"


def test_arc_flash_invariants_and_classification():
    # 1. Negative incident energy
    assert validate_engineering_output("arc_flash", {"incident_energy_cal_per_cm2": -2.0, "arc_flash_boundary_mm": 500})["valid"] is False

    # 2. Valid educational Annex D result
    res = validate_engineering_output("arc_flash", {"incident_energy_cal_per_cm2": 4.5, "arc_flash_boundary_mm": 850})
    assert res["valid"] is True
    assert res["compliance"] == "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"
    assert res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"


def test_non_benchmark_capabilities_classify_as_engineering_invariants():
    # Validation
    v_res = validate_engineering_output("validation", {"overall_valid": True})
    assert v_res["valid"] is True
    assert v_res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"

    # Report
    r_res = validate_engineering_output("report", {"report_generated": True, "file_path": "/tmp/rep.pdf"})
    assert r_res["valid"] is True
    assert r_res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"

    # Anomaly
    a_res = validate_engineering_output("anomaly", {"overall_severity": "low"})
    assert a_res["valid"] is True
    assert a_res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"

    # Weather
    w_res = validate_engineering_output("weather", {
        "temperature_derating": {"rating_factor": 0.92},
        "wind_impact": {"dynamic_rating_a": 420.0},
    })
    assert w_res["valid"] is True
    assert w_res["evidence_category"] == "ENGINEERING_INVARIANTS_PASS"


def test_unknown_capability_fails_closed():
    res = validate_engineering_output("non_existent_capability_123", {"converged": True})
    assert res["valid"] is False
    assert "Unknown capability" in res["reason"]
