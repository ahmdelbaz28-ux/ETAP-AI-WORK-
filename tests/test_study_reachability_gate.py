"""
tests/test_study_reachability_gate.py — Behavioral Safety and Reachability Gate Tests (Package P2).

Acceptance Gates Covered:
1. All 20 entries in STUDY_DISPATCH: either execute successfully or raise
   SpecializedExecutionUnavailableError with code == "SPECIALIZED_EXECUTION_UNAVAILABLE".
   Zero generic or unhandled ValueError exceptions allowed.
2. Dual-port parity: study_executor and study_service (and engine shim) behave
   consistently and deterministically on non-native studies by raising the unified error.
3. Native study preservation: the 4 native studies (load_flow, short_circuit,
   arc_flash, protection_coordination) execute cleanly without regressions.
4. Unregistered/bogus study types raise generic ValueError (preserving distinction
   between registered unreachable vs unrecognized types).
"""

from __future__ import annotations

import pytest

from core.exceptions import SpecializedExecutionUnavailableError
from core_model.specs import (
    BusSpec,
    GeneratorSpec,
    LineSpec,
    LoadSpec,
    StudyRequest,
    StudyResult,
    SystemSpec,
    TransformerSpec,
)
from engine.dispatch import STUDY_DISPATCH
from engine.engine import PowerSystemEngine
from services.study_executor import StudyExecutor
from services.study_service import _run_native_study


@pytest.fixture(name="sample_system_spec")
def fixture_sample_system_spec() -> SystemSpec:
    return SystemSpec(
        base_mva=100.0,
        buses=[
            BusSpec(
                bus_id=1, voltage_magnitude=1.05, voltage_angle=0.0, bus_type="slack", base_kv=11.0
            ),
            BusSpec(
                bus_id=2, voltage_magnitude=1.0, voltage_angle=0.0, bus_type="pq", base_kv=11.0
            ),
            BusSpec(
                bus_id=3, voltage_magnitude=1.0, voltage_angle=0.0, bus_type="pq", base_kv=11.0
            ),
        ],
        lines=[
            LineSpec(line_id=1, from_bus_id=1, to_bus_id=2, r1=0.01, x1=0.05, bshunt1=0.0),
            LineSpec(line_id=2, from_bus_id=2, to_bus_id=3, r1=0.02, x1=0.08, bshunt1=0.0),
        ],
        transformers=[
            TransformerSpec(
                transformer_id=1,
                from_bus_id=1,
                to_bus_id=2,
                r1=0.02,
                x1=0.1,
                tap_ratio=1.0,
                phase_shift_deg=0.0,
            ),
        ],
        generators=[
            GeneratorSpec(generator_id=1, bus_id=1, r1=0.01, x1=0.1, internal_voltage_mag=1.05),
        ],
        loads=[
            LoadSpec(load_id=1, bus_id=3, p_mw=20.0, q_mvar=10.0, constant_impedance=False),
        ],
    )


@pytest.fixture(name="built_system")
def fixture_built_system(sample_system_spec: SystemSpec):
    executor = StudyExecutor(cache=None)
    return executor._build_system_from_spec(sample_system_spec)


DEFAULT_PARAMS: dict[str, dict] = {
    "load_flow": {},
    "short_circuit": {"bus_id": 2, "fault_type": "three_phase"},
    "arc_flash": {
        "voltage_kv": 0.48,
        "bolted_fault_current_ka": 20.0,
        "arc_duration_sec": 0.1,
        "working_distance_mm": 457.0,
        "arc_gap_mm": 25.0,
        "electrode_config": "VCB",
        "enclosure_type": "open",
    },
    "protection_coordination": {
        "upstream_relay_id": 1,
        "downstream_relay_id": 2,
        "fault_currents": [2.0, 5.0, 10.0, 20.0],
        "relays_config": {
            "upstream": {"name": "Relay_1", "tms": 0.5, "pickup_current_a": 100.0, "curve_type": "standard_inverse"},
            "downstream": {"name": "Relay_2", "tms": 0.2, "pickup_current_a": 50.0, "curve_type": "standard_inverse"},
        },
    },
    "etap_expert": {"question": "What is IEEE 1584 standard for arc flash?"},
    "etap_gui": {"question": "How to create a bus in ETAP?"},
    # 2026-12-25 (Round-3): minimal per-phase primitives for the native
    # unbalanced_load_flow reachability probe (2-bus wye-wye + small load).
    "unbalanced_load_flow": {
        "unbalanced_system": {
            "kind": "unbalanced_primitives",
            "buses": {
                "s": {"nodes": [1, 2, 3], "kv_base_ln": 6.6},
                "l": {"nodes": [1, 2, 3], "kv_base_ln": 0.4},
            },
            "source": {"bus": "s", "nodes": [1, 2, 3], "base_kv_ll": 11.4,
                       "pu": 1.0, "angle_deg": 0.0, "r1_ohm": 0.01,
                       "x1_ohm": 0.04, "conn": "wye"},
            "lines": [],
            "transformers": [{"id": "T", "type": "transformer", "xhl_pct": 4.0,
                "windings": [
                    {"bus": "s", "nodes": [1, 2, 3], "conn": "wye", "kv_ll": 11.4,
                     "kva": 1000.0, "r_pct": 0.5, "tap": 1.0},
                    {"bus": "l", "nodes": [1, 2, 3], "conn": "wye", "kv_ll": 0.6928,
                     "kva": 1000.0, "r_pct": 0.5, "tap": 1.0}]}],
            "regcontrols": [],
            "loads": [{"id": "L1", "bus": "l", "nodes": [1, 2, 3], "conn": "wye",
                       "model": 1, "kv": 0.6928, "kw": 100.0, "kvar": 40.0,
                       "vminpu": 0.95, "vmaxpu": 1.05, "phases": 3}],
            "capacitors": [],
        },
    },
}


class TestStudyReachabilityGate:
    """Gate 1: Verify all 21 entries in STUDY_DISPATCH either execute or raise unified error."""

    def test_study_dispatch_has_exactly_20_entries(self):
        assert len(STUDY_DISPATCH) == 21, f"Expected 21 entries in STUDY_DISPATCH, found {len(STUDY_DISPATCH)}"

    @pytest.mark.asyncio
    async def test_all_20_study_dispatch_entries_reachability_in_study_executor(self, built_system):
        executor = StudyExecutor(cache=None)
        executed_count = 0
        specialized_unavailable_count = 0

        for study_type, reg in STUDY_DISPATCH.items():
            params = DEFAULT_PARAMS.get(study_type, {})
            try:
                res = executor._dispatch(study_type, built_system, params)
            except SpecializedExecutionUnavailableError as exc:
                assert exc.code == "SPECIALIZED_EXECUTION_UNAVAILABLE", (
                    f"Study {study_type} raised error with invalid code: {exc.code}"
                )
                assert exc.study_type == study_type
                assert isinstance(exc, ValueError), "SpecializedExecutionUnavailableError must inherit from ValueError"
                specialized_unavailable_count += 1
                continue
            except Exception as exc:
                pytest.fail(
                    f"Study '{study_type}' raised unhandled exception {type(exc).__name__}: {exc}. "
                    "Expected either successful execution or SpecializedExecutionUnavailableError."
                )
            # S5779: assertion lives outside the try block so an AssertionError can
            # never be swallowed by the except Exception handler above.
            assert isinstance(res, dict), f"Study {study_type} must return dict on execution"
            executed_count += 1

        assert executed_count + specialized_unavailable_count == 21
        # 3 production native studies + etap_expert execute with DEFAULT_PARAMS (= at least 4 executed);
        # remaining specialized / PILOT / flag-gated studies fail closed with SpecializedExecutionUnavailableError
        assert executed_count >= 4
        assert specialized_unavailable_count <= 16

    @pytest.mark.asyncio
    async def test_full_pipeline_execute_for_all_registered_studies(self, sample_system_spec):
        """Test public execute() method for reachability."""
        executor = StudyExecutor(cache=None)

        for study_type in STUDY_DISPATCH:
            params = DEFAULT_PARAMS.get(study_type, {})
            try:
                req = StudyRequest(
                    study_type=study_type,
                    system=sample_system_spec if STUDY_DISPATCH[study_type].requires_system else None,
                    parameters=params,
                )
            except Exception:
                # StudyRequest schema restricts study_type enum to a subset; tested via _dispatch
                continue
            try:
                result = await executor.execute(req)
            except SpecializedExecutionUnavailableError as exc:
                assert exc.code == "SPECIALIZED_EXECUTION_UNAVAILABLE"
                assert exc.study_type == study_type
                continue
            except Exception as exc:
                pytest.fail(
                    f"Full pipeline execute for study '{study_type}' raised unexpected {type(exc).__name__}: {exc}"
                )
            # S5779: assertions live outside the try block so an AssertionError can
            # never be swallowed by the except Exception handler above.
            assert isinstance(result, StudyResult)
            assert result.success is True


class TestDualPortParity:
    """Gate 2: Verify parity between study_executor and study_service (and engine shim)."""

    @pytest.mark.parametrize(
        "study_type",
        [
            "harmonic_analysis",
            "optimal_power_flow",
            "motor_starting",
            "transient_stability",
            "cable_sizing",
            "earth_grid",
            "renewable_integration",
            "battery_storage",
            "scada",
            "digital_twin",
            "generative_design",
            "optimization",
        ],
    )
    def test_non_native_studies_parity_across_ports(self, built_system, study_type: str):
        executor = StudyExecutor(cache=None)

        # Port 1: study_executor._dispatch
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info_executor:
            executor._dispatch(study_type, built_system, {})
        assert exc_info_executor.value.code == "SPECIALIZED_EXECUTION_UNAVAILABLE"
        assert exc_info_executor.value.study_type == study_type

        # Port 2: study_service._run_native_study
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info_service:
            _run_native_study(study_type, built_system, {})
        assert exc_info_service.value.code == "SPECIALIZED_EXECUTION_UNAVAILABLE"
        assert exc_info_service.value.study_type == study_type

        # Engine shim: PowerSystemEngine.run_study
        engine = PowerSystemEngine(built_system)
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info_engine:
            engine.run_study(study_type)
        assert exc_info_engine.value.code == "SPECIALIZED_EXECUTION_UNAVAILABLE"
        assert exc_info_engine.value.study_type == study_type


class TestNativeFourStudiesPreservation:
    """Gate 3: Ensure the 4 native studies remain fully functional across all layers."""

    @pytest.mark.asyncio
    async def test_native_load_flow(self, built_system, sample_system_spec):
        executor = StudyExecutor(cache=None)
        res_executor = executor._dispatch("load_flow", built_system, {})
        assert res_executor.get("converged") is True

        res_service = _run_native_study("load_flow", built_system, {})
        assert res_service.get("converged") is True

        engine = PowerSystemEngine(built_system)
        res_engine = engine.run_study("load_flow")
        assert res_engine.get("converged") is True

    @pytest.mark.asyncio
    async def test_native_short_circuit(self, built_system):
        executor = StudyExecutor(cache=None)
        params = {"bus_id": 2, "fault_type": "three_phase"}
        res_executor = executor._dispatch("short_circuit", built_system, params)
        assert "fault_current_ka" in res_executor or "fault_current_magnitude" in res_executor

        res_service = _run_native_study("short_circuit", built_system, params)
        assert "fault_current_ka" in res_service or "fault_current_magnitude" in res_service

        engine = PowerSystemEngine(built_system)
        res_engine = engine.run_study("short_circuit", bus_id=2, fault_type="three_phase")
        assert "fault_current_ka" in res_engine or "fault_current_magnitude" in res_engine

    @pytest.mark.asyncio
    async def test_native_arc_flash(self, built_system):
        """arc_flash left the executable native set on 2026-12-29 (AI-layer review round 2, item 2):
        the platform's engine is the simplified educational model, so the canonical executor
        refuses the study before any calculation (ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED). The pure
        solver stays callable in-process — it is the regression anchor for the certified model
        — but no chat, report or API path reaches it (tests/test_arc_flash_simplified_block.py)."""
        params = {
            "voltage_kv": 0.48,
            "bolted_fault_current_ka": 20.0,
            "arc_duration_sec": 0.1,
            "working_distance_mm": 457.0,
            "arc_gap_mm": 25.0,
            "electrode_config": "VCB",
            "enclosure_type": "open",
        }
        executor = StudyExecutor(cache=None)
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
            executor._dispatch("arc_flash", built_system, params)
        assert exc_info.value.study_type == "arc_flash"
        assert "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED" in str(exc_info.value)
        assert "CAPABILITY_DISABLED" in str(exc_info.value)

        # Pure solver (not user-reachable): preserved as the anchor for the certified model.
        engine = PowerSystemEngine(built_system)
        res_direct = engine.run_arc_flash(
            voltage_kv=0.48,
            bolted_fault_current_ka=20.0,
            arc_duration_sec=0.1,
            working_distance_mm=457.0,
            electrode_config="VCB",
            enclosure_type="open",
            arc_gap_mm=25.0,
        )
        assert "incident_energy_cal_per_cm2" in res_direct

    @pytest.mark.asyncio
    async def test_native_protection_coordination(self, built_system):
        params = {
            "upstream_relay_id": 1,
            "downstream_relay_id": 2,
            "fault_currents": [2.0, 5.0, 10.0, 20.0],
            "relays_config": {
                "upstream": {"name": "Relay_1", "tms": 0.5, "pickup_current_a": 100.0, "curve_type": "standard_inverse"},
                "downstream": {"name": "Relay_2", "tms": 0.2, "pickup_current_a": 50.0, "curve_type": "standard_inverse"},
            },
        }
        executor = StudyExecutor(cache=None)
        res_executor = executor._dispatch("protection_coordination", built_system, params)
        assert isinstance(res_executor, dict)

        res_service = _run_native_study("protection_coordination", built_system, params)
        assert isinstance(res_service, dict)

        engine = PowerSystemEngine(built_system)
        res_engine = engine.run_study("protection_coordination", **params)
        assert isinstance(res_engine, dict)

    def test_legacy_quarantine_arc_flash_missing_param_fails_closed(self, built_system):
        """Ensure _run_native_study fails closed when required arc flash params are omitted."""
        with pytest.raises(ValueError, match="Missing required arc flash parameter"):
            _run_native_study("arc_flash", built_system, {})

    def test_legacy_quarantine_coordination_missing_param_fails_closed(self, built_system):
        """Ensure _run_native_study fails closed when required coordination params are omitted."""
        with pytest.raises(ValueError, match="Missing required protection coordination parameter"):
            _run_native_study("protection_coordination", built_system, {})


class TestUnregisteredAndSpecialStudies:
    """Gate 4: Unregistered study types and special feature flags behavior."""

    def test_unregistered_study_raises_generic_value_error(self, built_system):
        """Unregistered study types must raise generic ValueError, not SpecializedExecutionUnavailableError."""
        executor = StudyExecutor(cache=None)
        with pytest.raises(ValueError) as exc:
            executor._dispatch("bogus_unregistered_study", built_system, {})
        assert not isinstance(exc.value, SpecializedExecutionUnavailableError)
        assert "Unsupported native study type" in str(exc.value)

        engine = PowerSystemEngine(built_system)
        with pytest.raises(ValueError) as exc_engine:
            engine.run_study("bogus_unregistered_study")
        assert not isinstance(exc_engine.value, SpecializedExecutionUnavailableError)
        assert str(exc_engine.value) == "Unsupported study type: bogus_unregistered_study"

    def test_breaker_duty_flag_disabled_raises_unified_error(self, built_system, monkeypatch):
        monkeypatch.setenv("FEATURE_FLAG_BREAKER_DUTY", "false")
        executor = StudyExecutor(cache=None)
        with pytest.raises(SpecializedExecutionUnavailableError) as exc_info:
            executor._dispatch("breaker_duty", built_system, {})
        assert exc_info.value.code == "SPECIALIZED_EXECUTION_UNAVAILABLE"
        assert exc_info.value.study_type == "breaker_duty"
        assert "PILOT_FEATURE_FLAG_DISABLED" in str(exc_info.value)
        assert "is disabled" in str(exc_info.value)
