"""
Deep Tests for StudyExecutor - services/study_executor.py

Covers:
- System building from SystemSpec, dict, or System instance
- Spec validation errors (unknown bus references)
- Pre-flight and feature flag validation
- End-to-end execute() for arc_flash, load_flow, short_circuit, etap_expert
- Aliases mapping (_NATIVE_ALIASES)
- Serialization helpers (_to_jsonable)
- Post-execution checks (risk scoring)
"""

from __future__ import annotations

import numpy as np
import pytest

from core_model.bus import Bus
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
from core_model.system import System
from etap_integration.etap_provider import ETAPStudyType
from services.study_executor import (
    _ETAP_STUDY_TYPE_MAP,
    _NATIVE_ALIASES,
    _TYPES_REQUIRING_SYSTEM,
    StudyExecutor,
)


@pytest.fixture(name="executor")
def fixture_executor():
    return StudyExecutor(cache=None)


@pytest.fixture(name="sample_spec")
def fixture_sample_spec():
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


class TestSystemBuilding:
    def test_build_system_from_spec(self, executor, sample_spec):
        system = executor._build_system_from_spec(sample_spec)
        assert isinstance(system, System)
        assert len(system.buses) == 3
        assert len(system.lines) == 2
        assert len(system.transformers) == 1
        assert len(system.generators) == 1
        assert len(system.loads) == 1

    def test_build_system_from_system_instance_returns_self(self, executor):
        sys = System()
        assert executor._build_system_from_spec(sys) is sys

    def test_build_system_from_dict(self, executor, sample_spec):
        spec_dict = sample_spec.model_dump()
        system = executor._build_system_from_spec(spec_dict)
        assert isinstance(system, System)
        assert len(system.buses) == 3

    def test_line_unknown_bus_raises(self, executor):
        bad_spec = SystemSpec(
            base_mva=100.0,
            buses=[BusSpec(bus_id=1, base_kv=11.0)],
            lines=[LineSpec(line_id=1, from_bus_id=1, to_bus_id=99, r1=0.01, x1=0.05)],
        )
        with pytest.raises(ValueError, match="Line 1 references unknown bus"):
            executor._build_system_from_spec(bad_spec)

    def test_transformer_unknown_bus_raises(self, executor):
        bad_spec = SystemSpec(
            base_mva=100.0,
            buses=[BusSpec(bus_id=1, base_kv=11.0)],
            transformers=[
                TransformerSpec(transformer_id=1, from_bus_id=1, to_bus_id=99, r1=0.01, x1=0.05)
            ],
        )
        with pytest.raises(ValueError, match="Transformer 1 references unknown bus"):
            executor._build_system_from_spec(bad_spec)

    def test_generator_unknown_bus_raises(self, executor):
        bad_spec = SystemSpec(
            base_mva=100.0,
            buses=[BusSpec(bus_id=1, base_kv=11.0)],
            generators=[GeneratorSpec(generator_id=1, bus_id=99, r1=0.01, x1=0.05)],
        )
        with pytest.raises(ValueError, match="Generator 1 references unknown bus"):
            executor._build_system_from_spec(bad_spec)

    def test_load_unknown_bus_raises(self, executor):
        bad_spec = SystemSpec(
            base_mva=100.0,
            buses=[BusSpec(bus_id=1, base_kv=11.0)],
            loads=[LoadSpec(load_id=1, bus_id=99, p_mw=10.0, q_mvar=5.0)],
        )
        with pytest.raises(ValueError, match="Load 1 references unknown bus"):
            executor._build_system_from_spec(bad_spec)


class TestRequestValidation:
    def test_system_required_for_load_flow(self, executor):
        req = StudyRequest(study_type="load_flow", system=None)
        with pytest.raises(ValueError, match="System configuration is required"):
            executor._validate_request(req)

    def test_arc_flash_does_not_require_system(self, executor):
        req = StudyRequest(
            study_type="arc_flash",
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_sec": 0.1,
                "working_distance_mm": 457.0,
            },
        )
        executor._validate_request(req)  # Should not raise

    def test_native_load_flow_accepted(self, executor, sample_spec):
        req = StudyRequest(study_type="load_flow", system=sample_spec)
        executor._validate_request(req)  # Should not raise

    def test_native_fault_alias_accepted(self, executor, sample_spec):
        req = StudyRequest(study_type="fault", system=sample_spec)
        executor._validate_request(req)  # Should not raise

    def test_use_etap_etap_load_flow_accepted(self, executor):
        req = StudyRequest(
            study_type="etap_load_flow",
            use_etap=True,
            etap_project_path="dummy.oti",
        )
        executor._validate_request(req)  # Should not raise

    def test_use_etap_etap_short_circuit_accepted(self, executor):
        req = StudyRequest(
            study_type="etap_short_circuit",
            use_etap=True,
            etap_project_path="dummy.oti",
        )
        executor._validate_request(req)  # Should not raise

    def test_invalid_etap_mapping_rejected(self, executor):
        req = StudyRequest.model_construct(study_type="etap_nonexistent", use_etap=True)
        with pytest.raises(ValueError, match="Unknown or unsupported ETAP study type"):
            executor._validate_request(req)

    def test_unknown_native_type_rejected(self, executor):
        req = StudyRequest.model_construct(study_type="nonexistent_physics_study", use_etap=False)
        with pytest.raises(ValueError, match="Unknown or unsupported native study type"):
            executor._validate_request(req)

    def test_unregistered_ahmed_etap_rejected(self, executor):
        req = StudyRequest.model_construct(study_type="ahmed_etap", use_etap=False)
        with pytest.raises(ValueError, match="Unknown or unsupported native study type"):
            executor._validate_request(req)

    def test_disabled_feature_flag_path(self, executor, monkeypatch):
        from api.feature_flags import FEATURE_FLAGS

        monkeypatch.setitem(
            FEATURE_FLAGS,
            "load_flow",
            {"enabled": False, "status": "disabled", "description": "Disabled in test"},
        )
        monkeypatch.setattr("services.study_executor.is_feature_enabled", lambda x: False)
        req = StudyRequest.model_construct(study_type="load_flow")
        with pytest.raises(ValueError, match="This study type is currently disabled in production"):
            executor._validate_request(req)


class TestExecutionPipeline:
    @staticmethod
    def _to_execution_request(
        req: StudyRequest,
        *,
        user_id: str = "test-user-id",
        tenant_id: str = "tenant-deep-test",
        user_role: str = "engineer",
    ):
        from services.execution_request import ExecutionRequest

        return ExecutionRequest.from_study_request(
            study_request=req,
            user_id=user_id,
            tenant_id=tenant_id,
            user_role=user_role,
        )

    @pytest.mark.asyncio
    async def test_legacy_execute_without_trusted_role_fails_closed(self, executor, sample_spec):
        from core.exceptions import SpecializedExecutionUnavailableError

        req = StudyRequest(study_type="load_flow", system=sample_spec)
        with pytest.raises(SpecializedExecutionUnavailableError, match="AUTHORIZATION_DENIED"):
            await executor.execute(req)

    def test_execute_arc_flash(self, executor, monkeypatch, tmp_path):
        from dataclasses import replace
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace

        from core.exceptions import SpecializedExecutionUnavailableError
        from engine.capability_registry import get_capability_definition, get_capability_registry
        from services.pilot_entitlements import PilotEntitlementStore

        req = StudyRequest(
            study_type="arc_flash",
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_sec": 0.1,
                "working_distance_mm": 457.0,
                "arc_gap_mm": 25.0,
                "electrode_config": "VCB",
                "enclosure_type": "open",
            },
        )
        exec_req = self._to_execution_request(req, user_role="lead_engineer")
        with pytest.raises(SpecializedExecutionUnavailableError, match="PILOT_FEATURE_FLAG_DISABLED"):
            executor.execute_native(exec_req)

        reg = get_capability_registry()
        cap = get_capability_definition("arc_flash")
        monkeypatch.setitem(
            reg._capabilities,
            "arc_flash",
            replace(cap, feature_flag="arc_flash", production_supported=False),
        )
        monkeypatch.setenv("FEATURE_FLAG_ARC_FLASH", "true")

        store = PilotEntitlementStore(persistence_path=tmp_path / "arc_flash_grants.db")
        store.issue_grant(
            admin_user=SimpleNamespace(role="admin", user_id="admin-deep-test"),
            user_id="test-user-id",
            tenant_id="tenant-deep-test",
            capability_id="arc_flash",
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
        monkeypatch.setattr("services.execution_policy.get_pilot_store", lambda: store)

        res = executor.execute_native(exec_req)
        assert isinstance(res, StudyResult)
        assert res.success is True
        assert res.study_type == "arc_flash"
        # IEEE 1584-2018 Clause 4.11 & 4.12: Physical incident energy and boundary limits
        energy = res.data.get("incident_energy_cal_per_cm2", 0)
        afb = res.data.get("arc_flash_boundary_mm", 0)
        assert 0.0005 <= energy <= 100.0, f"Incident energy {energy} out of IEEE 1584 bounds"
        assert 0.1 <= afb <= 10000.0, f"Arc flash boundary {afb} mm out of physical bounds"

    def test_execute_load_flow(self, executor, sample_spec):
        req = StudyRequest(
            study_type="load_flow",
            system=sample_spec,
        )
        res = executor.execute_native(self._to_execution_request(req))
        assert isinstance(res, StudyResult)
        assert res.success is True
        assert res.data.get("converged") is True
        # IEEE 3002.7 & ANSI C84.1: Bus voltage magnitudes must lie in 0.90 - 1.10 pu range
        voltages = res.data.get("voltages", {})
        for bus_id, v in voltages.items():
            vmag = abs(complex(v["re"], v["im"])) if isinstance(v, dict) else abs(v)
            assert 0.90 <= vmag <= 1.10, f"Bus {bus_id} voltage {vmag} outside IEEE 3002.7 limits"

    def test_execute_short_circuit(self, executor, sample_spec):
        req = StudyRequest(
            study_type="short_circuit",
            system=sample_spec,
            parameters={"bus_id": 2, "fault_type": "three_phase"},
        )
        res = executor.execute_native(self._to_execution_request(req))
        assert isinstance(res, StudyResult)
        assert res.success is True
        ik = res.data.get("fault_current_ka") or res.data.get("fault_current_magnitude")
        assert ik >= 0.1, f"Fault current {ik} outside IEC 60909 prospective range"
        assert ik <= 500.0, f"Fault current {ik} outside IEC 60909 prospective range"

    def test_execute_etap_expert(self, executor):
        req = StudyRequest(
            study_type="etap_expert",
            parameters={"question": "What is IEEE 1584 standard for arc flash?"},
        )
        res = executor.execute_native(self._to_execution_request(req))
        assert isinstance(res, StudyResult)
        assert res.success is True
        assert len(res.data) > 0

    def test_execute_etap_expert_missing_question_raises(self, executor):
        req = StudyRequest(
            study_type="etap_expert",
            parameters={"question": ""},
        )
        with pytest.raises(ValueError, match="'question' field is required"):
            executor.execute_native(self._to_execution_request(req))

    def test_execute_fault_alias_end_to_end(self, executor, sample_spec):
        req = StudyRequest(
            study_type="fault",
            system=sample_spec,
            parameters={"bus_id": 2, "fault_type": "three_phase"},
        )
        res = executor.execute_native(self._to_execution_request(req))
        assert isinstance(res, StudyResult)
        assert res.success is True
        assert res.study_type == "short_circuit"
        ik = res.data.get("fault_current_ka") or res.data.get("fault_current_magnitude")
        assert ik is not None
        assert 0.1 <= ik <= 500.0

    @pytest.mark.parametrize(
        ("alias_input", "canonical_expected"),
        [
            ("fault", "short_circuit"),
            ("coordination", "protection_coordination"),
            ("harmonic", "harmonic_analysis"),
        ],
    )
    def test_native_alias_resolves_to_canonical_dispatch(
        self, executor, sample_spec, monkeypatch, alias_input, canonical_expected
    ):
        routed_targets = []

        def mock_dispatch_native(registration, system, parameters):
            routed_targets.append(registration.handler)
            return {"handler": registration.handler, "success": True}

        def mock_dispatch_agent(canonical, parameters, **kwargs):
            routed_targets.append(canonical)
            return {"agent": canonical, "success": True}

        monkeypatch.setattr(executor, "_dispatch_native", mock_dispatch_native)
        monkeypatch.setattr(executor, "_dispatch_agent", mock_dispatch_agent)
        if canonical_expected == "harmonic_analysis":
            monkeypatch.setenv("FEATURE_FLAG_HARMONIC_ANALYSIS", "true")

        req = StudyRequest.model_construct(
            study_type=alias_input,
            system=sample_spec,
            parameters={"bus_id": 1, "upstream_relay_id": 1, "downstream_relay_id": 2, "fault_currents": [1.0]},
        )
        res = executor.execute_native(self._to_execution_request(req))
        assert res.success is True
        from engine.dispatch import STUDY_DISPATCH

        expected_handler = STUDY_DISPATCH[canonical_expected].handler
        if STUDY_DISPATCH[canonical_expected].handler_type == "native":
            assert routed_targets == [expected_handler]
        else:
            assert routed_targets == [canonical_expected]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("etap_study_name", "expected_enum"),
        [
            ("etap_load_flow", ETAPStudyType.LOAD_FLOW),
            ("etap_short_circuit", ETAPStudyType.SHORT_CIRCUIT),
            ("etap_arc_flash", ETAPStudyType.ARC_FLASH),
            ("etap_harmonic_analysis", ETAPStudyType.HARMONIC_ANALYSIS),
            ("etap_optimal_power_flow", ETAPStudyType.OPTIMAL_POWER_FLOW),
            ("etap_motor_starting", ETAPStudyType.MOTOR_STARTING),
            ("etap_protection_coordination", ETAPStudyType.PROTECTION_COORDINATION),
        ],
    )
    async def test_all_supported_etap_mappings_dispatch_to_provider(
        self, executor, monkeypatch, etap_study_name, expected_enum
    ):
        recorded_calls = []

        class MockETAPProvider:
            def execute_study(self, project_path, study_type):
                recorded_calls.append((project_path, study_type))
                return type(
                    "MockResult",
                    (),
                    {
                        "success": True,
                        "data": {"executed": study_type.value},
                        "warnings": [],
                        "errors": [],
                    },
                )()

        monkeypatch.setattr(
            "etap_integration.etap_provider.get_etap_provider",
            lambda: MockETAPProvider(),
        )

        req = StudyRequest(
            study_type=etap_study_name,
            use_etap=True,
            etap_project_path="C:/projects/substation.oti",
        )
        res = await executor.execute(req)
        assert res.success is True
        assert res.provider == "etap"
        assert len(recorded_calls) == 1
        path, dispatched_enum = recorded_calls[0]
        assert path == "C:/projects/substation.oti"
        assert dispatched_enum == expected_enum
        assert res.data["executed"] == expected_enum.value


class TestJsonSerialization:
    def test_to_jsonable_complex(self, executor):
        val = complex(3.0, 4.0)
        res = executor._to_jsonable(val)
        assert res == {"re": 3.0, "im": 4.0, "real": 3.0, "imag": 4.0}

    def test_to_jsonable_numpy(self, executor):
        arr = np.array([1.0, 2.0, 3.0])
        res = executor._to_jsonable(arr)
        assert res == [1.0, 2.0, 3.0]

    def test_to_jsonable_nested(self, executor):
        data = {"v": complex(1.0, -2.0), "arr": np.array([5])}
        res = executor._to_jsonable(data)
        assert res == {"v": {"re": 1.0, "im": -2.0, "real": 1.0, "imag": -2.0}, "arr": [5]}


class TestPreFlightChecks:
    def test_pre_flight_basic_validations(self, executor):
        # Missing system
        assert "System configuration is required" in executor._pre_flight_basic({})["error"]
        # No buses
        assert "must have at least one bus" in executor._pre_flight_basic({"buses": []})["error"]
        # No lines
        assert (
            "must have at least one line"
            in executor._pre_flight_basic({"buses": [{"bus_id": 1}], "lines": []})["error"]
        )
        # Invalid base_mva
        assert (
            "base_mva must be > 0"
            in executor._pre_flight_basic(
                {"buses": [{"bus_id": 1}], "lines": [{"line_id": 1}], "base_mva": 0}
            )["error"]
        )

    def test_pre_flight_lines_impedance_and_bus_lookup(self, executor):
        # Zero / negative impedance
        lines = [{"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0, "x1": 0}]
        assert "zero/negative impedance" in executor._pre_flight_lines(lines, {1, 2})["error"]

        # Unknown from_bus
        lines = [{"line_id": 1, "from_bus_id": 99, "to_bus_id": 2, "r1": 0.01, "x1": 0.05}]
        assert "references unknown from_bus" in executor._pre_flight_lines(lines, {1, 2})["error"]

        # Unknown to_bus
        lines = [{"line_id": 1, "from_bus_id": 1, "to_bus_id": 99, "r1": 0.01, "x1": 0.05}]
        assert "references unknown to_bus" in executor._pre_flight_lines(lines, {1, 2})["error"]

    def test_pre_flight_voltage_bounds(self, executor):
        # Out of bounds low voltage (< 0.5)
        buses = [{"bus_id": 1, "voltage_magnitude": 0.005}]
        assert "out of realistic range" in executor._pre_flight_voltage_bounds(buses)["error"]

        # Out of bounds high voltage (> 2.0)
        buses = [{"bus_id": 1, "voltage_magnitude": 2.5}]
        assert "out of realistic range" in executor._pre_flight_voltage_bounds(buses)["error"]

        # In bounds voltage
        buses = [{"bus_id": 1, "voltage_magnitude": 1.02}]
        assert executor._pre_flight_voltage_bounds(buses) is None


class TestETAPGUIAndFailureScan:
    @staticmethod
    def _enable_etap_gui_pilot(monkeypatch, tmp_path):
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace

        from services.pilot_entitlements import PilotEntitlementStore

        store = PilotEntitlementStore(persistence_path=tmp_path / "etap_gui_grants.db")
        store.issue_grant(
            admin_user=SimpleNamespace(role="admin", user_id="admin-deep-test"),
            user_id="test-user-id",
            tenant_id="tenant-deep-test",
            capability_id="etap_gui",
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
        monkeypatch.setattr(
            "api.feature_flags.is_strict_feature_enabled",
            lambda key, default=False, **kwargs: key == "etap_gui",
        )
        monkeypatch.setattr("services.execution_policy.get_pilot_store", lambda: store)

    def test_execute_etap_gui(self, executor, monkeypatch, tmp_path):
        from core.exceptions import SpecializedExecutionUnavailableError

        req = StudyRequest(
            study_type="etap_gui",
            parameters={"question": "How do I run load flow in ETAP?"},
        )
        exec_req = TestExecutionPipeline._to_execution_request(req, user_role="lead_engineer")
        with pytest.raises(SpecializedExecutionUnavailableError, match="FEATURE_FLAG_DISABLED"):
            executor.execute_native(exec_req)

        self._enable_etap_gui_pilot(monkeypatch, tmp_path)
        res = executor.execute_native(exec_req)
        assert isinstance(res, StudyResult)
        assert res.success is True

    def test_execute_etap_gui_missing_question_raises(self, executor, monkeypatch, tmp_path):
        self._enable_etap_gui_pilot(monkeypatch, tmp_path)
        req = StudyRequest(
            study_type="etap_gui",
            parameters={"question": "   "},
        )
        with pytest.raises(ValueError, match="'question' field is required"):
            executor.execute_native(
                TestExecutionPipeline._to_execution_request(req, user_role="lead_engineer")
            )

    def test_scan_ai_failure_modes(self, executor):
        # Small payload should return empty list without error
        res = executor._scan_ai_failure_modes({"test": 123}, "load_flow")
        assert isinstance(res, list)
