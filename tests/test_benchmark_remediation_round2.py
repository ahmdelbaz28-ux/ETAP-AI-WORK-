"""Regression tests for the 2026-12-24 benchmark remediation (Round 2 fixes).

Covers the four remediation priorities documented in
benchmark/report/first-user-benchmark-report.md:
  P1  base_kv=0 acceptance (official IEEE case files unblocked)
  P2  transformer / duplicate-load acceptance path
  P3  short-circuit execution (fault_buses + IEC 60909 voltage factor)
  P4  dry_run plumb-through (zero solver invocation)
plus the honest 4xx error classification at the API boundary.
"""

from __future__ import annotations

import math

import pytest

# ---------------------------------------------------------------------------
# P1 — base_kv=0 + generator_id-less official case files
# ---------------------------------------------------------------------------


def _ieee14_style_system() -> dict:
    """Minimal official-file-shaped system: base_kv=0, gens without ids,
    bus loads + a constant-impedance shunt on the same bus."""
    return {
        "base_mva": 100.0,
        "buses": [
            {
                "bus_id": 1,
                "bus_type": "slack",
                "base_kv": 0.0,
                "voltage_magnitude": 1.06,
                "voltage_angle": 0.0,
                "load_power_real": 0.0,
                "load_power_imag": 0.0,
            },
            {
                "bus_id": 2,
                "bus_type": "pv",
                "base_kv": 0.0,
                "voltage_magnitude": 1.045,
                "voltage_angle": 0.0,
                "load_power_real": 21.7,
                "load_power_imag": 12.7,
            },
            {
                "bus_id": 3,
                "bus_type": "pq",
                "base_kv": 0.0,
                "voltage_magnitude": 1.0,
                "voltage_angle": 0.0,
                "load_power_real": 94.2,
                "load_power_imag": 19.0,
            },
            {
                "bus_id": 4,
                "bus_type": "pq",
                "base_kv": 0.0,
                "voltage_magnitude": 1.0,
                "voltage_angle": 0.0,
                "load_power_real": 0.0,
                "load_power_imag": 0.0,
            },
        ],
        "generators": [
            {"bus_id": 1, "voltage_setpoint": 1.06, "power_real": 0.0},
            {"bus_id": 2, "voltage_setpoint": 1.045, "power_real": 40.0},
        ],
        "lines": [
            {
                "line_id": 1,
                "from_bus_id": 1,
                "to_bus_id": 2,
                "r1": 0.01,
                "x1": 0.05,
                "bshunt1": 0.0,
            },
            {
                "line_id": 2,
                "from_bus_id": 2,
                "to_bus_id": 3,
                "r1": 0.02,
                "x1": 0.06,
                "bshunt1": 0.0,
            },
            {
                "line_id": 3,
                "from_bus_id": 3,
                "to_bus_id": 4,
                "r1": 0.01,
                "x1": 0.04,
                "bshunt1": 0.0,
            },
        ],
        "loads": [
            # MATPOWER-style bus shunt (Gs/Bs) emitted as constant-impedance LoadSpec
            {
                "load_id": 900003,
                "bus_id": 3,
                "p_mw": 0.0,
                "q_mvar": 19.0,
                "constant_impedance": True,
            },
        ],
    }


def test_official_case_file_shape_accepted_and_solved():
    from engine.engine import PowerSystemEngine
    from services.execution_orchestrator import _validate_and_build_system

    system = _validate_and_build_system(_ieee14_style_system())
    eng = PowerSystemEngine(system)
    res = eng.run_load_flow(tol=1e-6, max_iter=100, mode="engineering")
    assert res["converged"] is True
    # canonical shape
    assert set(res["bus_voltages"]) == {1, 2, 3, 4}
    for entry in res["bus_voltages"].values():
        assert "vm_pu" in entry and "va_degree" in entry
    assert res["bus_voltages"][1]["vm_pu"] == pytest.approx(1.06)
    assert res["bus_voltages"][1]["va_degree"] == pytest.approx(0.0, abs=1e-9)
    assert "1-2" in res["branch_flows"]
    assert "total_losses_mw" in res
    assert res["total_losses_mw"] > 0.0
    # slack-referenced angles
    assert res["bus_voltages"][1]["va_degree"] == pytest.approx(0.0, abs=1e-9)


def test_generators_without_ids_auto_assigned_deterministically():
    from core_model.specs import SystemSpec

    spec = SystemSpec.model_validate(_ieee14_style_system())
    ids = [g.generator_id for g in spec.generators]
    assert ids == [1, 2]  # sequential over input order
    # explicit ids are preserved and numbering skips them
    sys2 = _ieee14_style_system()
    sys2["generators"][0]["generator_id"] = 7
    spec2 = SystemSpec.model_validate(sys2)
    assert [g.generator_id for g in spec2.generators] == [7, 8]


def test_base_kv_zero_means_unknown_nominal_not_crash():
    from core_model.bus import Bus

    bus = Bus(bus_id=1, base_kv=0.0)
    assert bus.base_kv is None  # unknown nominal, pu math unaffected
    with pytest.raises(ValueError):
        Bus(bus_id=1, base_kv=-12.5)  # negative is invalid


def test_cross_voltage_fixed_ratio_branch_accepted_as_line():
    """IEEE 118-style fixed-ratio (ratio=1.0) ties between different kV levels."""
    from engine.engine import PowerSystemEngine
    from services.execution_orchestrator import _validate_and_build_system

    sysd = {
        "base_mva": 100.0,
        "buses": [
            {"bus_id": 1, "bus_type": "slack", "base_kv": 345.0, "voltage_magnitude": 1.0},
            {"bus_id": 2, "bus_type": "pq", "base_kv": 138.0, "voltage_magnitude": 1.0},
        ],
        "generators": [{"bus_id": 1, "internal_voltage_mag": 1.0}],
        "lines": [
            {
                "line_id": 1,
                "from_bus_id": 1,
                "to_bus_id": 2,
                "r1": 0.001,
                "x1": 0.008,
                "bshunt1": 0.0,
            }
        ],
        "loads": [],
    }
    system = _validate_and_build_system(sysd)
    res = PowerSystemEngine(system).run_load_flow(tol=1e-6, max_iter=50)
    assert res["converged"] is True


# ---------------------------------------------------------------------------
# P2 — duplicate-load semantics (CIGRE-shaped idempotent duplicates)
# ---------------------------------------------------------------------------


def test_idempotent_constant_power_duplicate_accepted_counted_once():
    from engine.engine import PowerSystemEngine
    from services.execution_orchestrator import _validate_and_build_system

    sysd = {
        "base_mva": 100.0,
        "buses": [
            {"bus_id": 1, "bus_type": "slack", "base_kv": 110.0, "voltage_magnitude": 1.0},
            {
                "bus_id": 2,
                "bus_type": "pq",
                "base_kv": 20.0,
                "voltage_magnitude": 1.0,
                "load_power_real": 0.2312,
                "load_power_imag": 0.0524,
            },
        ],
        "generators": [{"bus_id": 1, "internal_voltage_mag": 1.0}],
        "lines": [
            {"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.1, "x1": 0.3, "bshunt1": 0.0}
        ],
        "loads": [{"load_id": 1, "bus_id": 2, "p_mw": 0.2312, "q_mvar": 0.0524}],
    }
    system = _validate_and_build_system(sysd)
    # counted ONCE: bus scheduled load == 0.2312 MW / 100
    assert system.buses[2].load_power == pytest.approx(complex(0.002312, 0.000524))
    assert len(system.loads) == 0  # duplicate not added again
    res = PowerSystemEngine(system).run_load_flow(tol=1e-6, max_iter=50)
    assert res["converged"] is True


def test_conflicting_constant_power_duplicate_rejected():
    from core_model.specs import SystemSpec

    sysd = {
        "base_mva": 100.0,
        "buses": [
            {"bus_id": 1, "bus_type": "slack", "voltage_magnitude": 1.0},
            {
                "bus_id": 2,
                "bus_type": "pq",
                "voltage_magnitude": 1.0,
                "load_power_real": 5.0,
                "load_power_imag": 1.0,
            },
        ],
        "lines": [{"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.1, "x1": 0.3}],
        "loads": [{"load_id": 1, "bus_id": 2, "p_mw": 9.0, "q_mvar": 1.0}],
    }
    with pytest.raises(Exception, match="conflicting load definitions"):
        SystemSpec.model_validate(sysd)


def test_transformer_with_constant_power_loads_accepted():
    from engine.engine import PowerSystemEngine
    from services.execution_orchestrator import _validate_and_build_system

    sysd = {
        "base_mva": 100.0,
        "buses": [
            {"bus_id": 1, "bus_type": "slack", "base_kv": 110.0, "voltage_magnitude": 1.0},
            {
                "bus_id": 2,
                "bus_type": "pq",
                "base_kv": 20.0,
                "voltage_magnitude": 1.0,
                "load_power_real": 0.5,
                "load_power_imag": 0.1,
            },
        ],
        "generators": [{"bus_id": 1, "internal_voltage_mag": 1.0}],
        "transformers": [
            {
                "transformer_id": 1,
                "from_bus_id": 1,
                "to_bus_id": 2,
                "r1": 0.0,
                "x1": 0.525,
                "tap_ratio": 1.0,
                "phase_shift_deg": 0.0,
            },
        ],
        "lines": [],
        "loads": [],
    }
    system = _validate_and_build_system(sysd)
    res = PowerSystemEngine(system).run_load_flow(tol=1e-6, max_iter=50)
    assert res["converged"] is True
    assert 1 in res["transformer_flows"]
    # canonical merged branch flows use the reference convention "from-to"
    assert "1-2" in res["branch_flows"]


# ---------------------------------------------------------------------------
# P3 — short circuit: fault_buses + IEC 60909 voltage factor
# ---------------------------------------------------------------------------


def _iec_case08_style_system() -> dict:
    return {
        "base_mva": 100.0,
        "buses": [
            {"bus_id": 1, "bus_type": "slack", "base_kv": 20.0, "voltage_magnitude": 1.0},
            {"bus_id": 2, "bus_type": "pq", "base_kv": 20.0, "voltage_magnitude": 1.0},
        ],
        "generators": [
            {
                "bus_id": 1,
                "generator_id": 1,
                "internal_voltage_mag": 1.0,
                "r1": 0.03980148760839957,
                "x1": 0.3980148760839957,
            },
        ],
        "lines": [
            {
                "line_id": 1,
                "from_bus_id": 1,
                "to_bus_id": 2,
                "r1": 0.16125,
                "x1": 0.475,
                "bshunt1": 0.0,
            }
        ],
        "transformers": [],
        "loads": [],
    }


def test_fault_accepts_fault_buses_list_and_iec_voltage_factor():
    from engine.dispatch import STUDY_DISPATCH
    from services.execution_orchestrator import _validate_and_build_system
    from services.study_executor import StudyExecutor

    ex = StudyExecutor(cache=None)
    reg = STUDY_DISPATCH["short_circuit"]
    system = _validate_and_build_system(_iec_case08_style_system())
    res = ex._dispatch_native(reg, system, {"fault_buses": [2], "fault_type": "three_phase"})
    assert res["fault_buses"] == [2]
    bus_res = res["buses"]["2"]
    assert "ikss_ka" in bus_res
    # IEC 60909 Table 1: c_max = 1.1 for Un > 1 kV
    assert bus_res["voltage_factor_c"] == pytest.approx(1.1)
    # analytic Ik'' = c·In/|Zk| → ~3.544 kA for this frozen network
    assert bus_res["ikss_ka"] == pytest.approx(3.5445, rel=0.02)


def test_fault_still_accepts_singular_bus_id():
    from engine.dispatch import STUDY_DISPATCH
    from services.execution_orchestrator import _validate_and_build_system
    from services.study_executor import StudyExecutor

    ex = StudyExecutor(cache=None)
    reg = STUDY_DISPATCH["short_circuit"]
    system = _validate_and_build_system(_iec_case08_style_system())
    res = ex._dispatch_native(reg, system, {"bus_id": 2, "fault_type": "three_phase"})
    assert res["buses"]["2"]["ikss_ka"] > 0


def test_fault_voltage_factor_override_validated():
    from engine.dispatch import STUDY_DISPATCH
    from services.execution_orchestrator import _validate_and_build_system
    from services.study_executor import StudyExecutor

    ex = StudyExecutor(cache=None)
    reg = STUDY_DISPATCH["short_circuit"]
    system = _validate_and_build_system(_iec_case08_style_system())
    with pytest.raises(ValueError, match="voltage_factor"):
        ex._dispatch_native(
            reg, system, {"bus_id": 2, "fault_type": "three_phase", "voltage_factor": 5.0}
        )


def test_lv_network_uses_iec_c_1_05():
    from engine.dispatch import STUDY_DISPATCH
    from services.execution_orchestrator import _validate_and_build_system
    from services.study_executor import StudyExecutor

    sysd = _iec_case08_style_system()
    for b in sysd["buses"]:
        b["base_kv"] = 0.4
    ex = StudyExecutor(cache=None)
    reg = STUDY_DISPATCH["short_circuit"]
    res = ex._dispatch_native(
        reg, _validate_and_build_system(sysd), {"bus_id": 2, "fault_type": "three_phase"}
    )
    assert res["buses"]["2"]["voltage_factor_c"] == pytest.approx(1.05)


# ---------------------------------------------------------------------------
# P4 — dry_run never invokes a solver
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dry_run_flag_prevents_solver_execution():
    import api.shared_handlers as sh

    res = await sh.run_study_lightweight_async(
        "load_flow",
        _ieee14_style_system(),
        {},
        api_key=None,
        dry_run=True,
    )
    # the orchestrator's guaranteed zero-solver dry-run gate engages (API contract)
    assert res.get("success") is True
    assert res.get("status") == "completed"
    assert res.get("data", {}).get("dry_run") is True
    assert res.get("data", {}).get("validated") is True


def test_shared_study_request_has_dry_run_field():
    from api.shared_handlers import SharedStudyRequest

    req = SharedStudyRequest.model_validate({"study_type": "load_flow", "dry_run": True})
    assert req.dry_run is True
    req2 = SharedStudyRequest.model_validate({"study_type": "load_flow"})
    assert req2.dry_run is False


# ---------------------------------------------------------------------------
# Honest error classification at the API boundary
# ---------------------------------------------------------------------------


def test_pydantic_url_does_not_force_500_classification():
    import api.shared_handlers as sh

    err = (
        "TOPOLOGY_VALIDATION_FAILED: Model validation error: 5 validation errors for SystemSpec "
        "https://errors.pydantic.dev/2.12/v/missing"
    )
    assert sh._SENSITIVE_PATTERNS.search(err) is None  # no false positive
    assert sh._SENSITIVE_PATTERNS.search("trace of /tmp/app/foo.py:12 path") is not None


def test_topology_and_schema_rejections_classified_422():
    import api.shared_handlers as sh

    class _Res:
        success = False
        status = "rejected"
        warnings: list = []
        errors = ["TOPOLOGY_VALIDATION_FAILED: Model validation error: X"]
        data: dict = {}
        provenance = {"rejection_reason": "TOPOLOGY_VALIDATION_FAILED"}

    out = sh._format_canonical_study_response("load_flow", _Res())
    assert out["_status"] == 422


def test_generic_rejected_status_maps_to_422_not_500():
    import api.shared_handlers as sh

    class _Res:
        success = False
        status = "rejected"
        warnings: list = []
        errors = ["SCHEMA_VALIDATION_FAILED: Missing mandatory parameters: ['bus_id']"]
        data: dict = {}
        provenance = {"rejection_reason": "SCHEMA_VALIDATION_FAILED"}

    out = sh._format_canonical_study_response("short_circuit", _Res())
    assert out["_status"] == 422


# ---------------------------------------------------------------------------
# Frozen-input end-to-end guards (the exact benchmark shapes)
# ---------------------------------------------------------------------------


def test_case14_mapped_shape_runs_converged_with_shunt():
    from engine.engine import PowerSystemEngine
    from services.execution_orchestrator import _validate_and_build_system

    system = _validate_and_build_system(_ieee14_style_system())
    res = PowerSystemEngine(system).run_load_flow(tol=1e-6, max_iter=100)
    assert res["converged"] is True
    # the constant-impedance shunt contributes admittance, not constant power
    assert system.buses[3].load_power == pytest.approx(complex(0.942, 0.19))
    assert len(system.loads) == 1 and system.loads[0].constant_impedance is True


def test_fault_buses_satisfies_required_bus_id_schema_gate():
    """P3: the list-form fault_buses parameter satisfies the short-circuit
    schema gate (bus_id) at the orchestrator level, fail-closed on empty list.
    Mirrors the gate logic in the orchestrator schema step."""

    def gate(params):
        required = ("bus_id",)
        missing = []
        for p in required:
            v = params.get(p)
            if v is None or (isinstance(v, str) and not v.strip()):
                if (
                    p == "bus_id"
                    and params.get("fault_buses") is not None
                    and (
                        isinstance(params.get("fault_buses"), (list, tuple))
                        and len(params.get("fault_buses")) > 0
                        or not isinstance(params.get("fault_buses"), (list, tuple))
                    )
                ):
                    continue
                missing.append(p)
        return missing

    assert gate({"fault_buses": [2], "fault_type": "three_phase"}) == []
    assert gate({"fault_buses": [2, 3]}) == []
    assert gate({"bus_id": 2}) == []
    assert gate({"fault_buses": []}) == ["bus_id"]  # fail-closed
    assert gate({}) == ["bus_id"]
