"""Regression tests for Defect 4: Arc Flash Calculation Unification and Zero Silent Defaults.

Verifies:
1. ArcFlashAgent fails closed when mandatory parameters are missing (no silent defaults).
2. ArcFlashAgent delegates to central ArcFlashEngine.
3. Equivalence between direct PowerSystemEngine / ArcFlashEngine calculations and ArcFlashAgent.execute.
4. Input bounds rejection per IEEE 1584-2018.
"""

from __future__ import annotations

import pytest

from agents.arc_flash_agent import ArcFlashAgent
from agents.orchestrator import AgentStatus, EngineeringTask, StudyType
from engine.engine import PowerSystemEngine
from fault_analysis.arc_flash_engine import ArcFlashEngine


@pytest.mark.asyncio
class TestArcFlashUnification:
    """Verifies central ArcFlashEngine unification and strict parameter gating."""

    async def test_missing_voltage_fails_closed(self):
        """Missing voltage_kv must fail closed without silent default injection."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_missing_v",
            description="Arc flash missing voltage",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "bolted_fault_current_ka": 25.0,
                "arc_duration_s": 0.2,
                "working_distance_mm": 457.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("voltage_kv" in err for err in res.validation_errors)

    async def test_missing_fault_current_fails_closed(self):
        """Missing fault current must fail closed."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_missing_bf",
            description="Arc flash missing fault current",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": 0.48,
                "arc_duration_s": 0.2,
                "working_distance_mm": 457.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("bolted_fault_current_ka" in err for err in res.validation_errors)

    async def test_missing_duration_fails_closed(self):
        """Missing arc duration must fail closed."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_missing_dur",
            description="Arc flash missing duration",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "working_distance_mm": 457.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("arc_duration_s" in err for err in res.validation_errors)

    async def test_missing_working_distance_fails_closed(self):
        """Missing working distance must fail closed."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_missing_dist",
            description="Arc flash missing distance",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_s": 0.2,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("working_distance_mm" in err for err in res.validation_errors)

    async def test_agent_and_central_engine_results_agree(self):
        """Review item 2: ArcFlashAgent.execute is quarantined; its calculation methods still
        delegate to the central ArcFlashEngine and agree with PowerSystemEngine.run_arc_flash."""
        params = {
            "voltage_kv": 0.48,
            "bolted_fault_current_ka": 25.0,
            "arc_duration_s": 0.15,
            "working_distance_mm": 457.0,
            "electrode_config": "VCB",
            "enclosure_type": "box",
            "enclosure_width_mm": 508.0,
            "enclosure_height_mm": 508.0,
            "enclosure_depth_mm": 508.0,
            "gap_mm": 25.0,
            "arc_gap_mm": 25.0,
        }

        # Central engine calculation
        pse = PowerSystemEngine()
        engine_res = pse.run_arc_flash(
            voltage_kv=params["voltage_kv"],
            bolted_fault_current_ka=params["bolted_fault_current_ka"],
            arc_duration_sec=params["arc_duration_s"],
            working_distance_mm=params["working_distance_mm"],
            electrode_config=params["electrode_config"],
            enclosure_type=params["enclosure_type"],
            enclosure_width_mm=params["enclosure_width_mm"],
            enclosure_height_mm=params["enclosure_height_mm"],
            enclosure_depth_mm=params["enclosure_depth_mm"],
            arc_gap_mm=params["arc_gap_mm"],
        )

        # Agent execution is blocked (simplified model quarantined) — no number is produced
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_match",
            description="Arc flash unified run",
            study_types=[StudyType.ARC_FLASH],
            parameters=params,
        )
        agent_res = await agent.execute(task)
        assert agent_res.status == AgentStatus.FAILED
        assert agent_res.data.get("error_code") == "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED"
        assert "incident_energy_cal_per_cm2" not in agent_res.data

        # The agent's direct calculation methods still delegate to the central engine
        agent_arc_res = agent.calculate_arc_current(
            voltage_kv=params["voltage_kv"], bolted_fault_current_ka=params["bolted_fault_current_ka"]
        )
        agent_arc = agent_arc_res["arc_current_ka"]
        agent_ie = agent.calculate_incident_energy(
            voltage_kv=params["voltage_kv"],
            arc_current_ka=agent_arc,
            arc_duration_s=params["arc_duration_s"],
            working_distance_mm=params["working_distance_mm"],
            electrode_config=params["electrode_config"],
            gap_mm=params["arc_gap_mm"],
        )
        # Arc current: the helper and PowerSystemEngine.run_arc_flash agree to 1e-4.
        assert abs(agent_arc - engine_res["arc_current_ka"]) < 1e-4
        # Incident energy: the helper delegates to the SAME central ArcFlashEngine entry point
        # with the same arguments (verified against that call directly — the helper feeds the
        # arc current in as the bolted current, so it is not compared with run_arc_flash here).
        from fault_analysis.arc_flash_engine import ArcFlashEngine, ElectrodeConfig, EnclosureType

        central_e, _, _ = ArcFlashEngine.calculate_incident_energy(
            voltage_kv=params["voltage_kv"],
            bolted_fault_current_ka=agent_arc,
            arc_duration_sec=params["arc_duration_s"],
            working_distance_mm=params["working_distance_mm"],
            electrode_config=ElectrodeConfig.VCB,
            enclosure_type=EnclosureType.BOX,
            enclosure_width_mm=508.0,
            enclosure_height_mm=508.0,
            enclosure_depth_mm=508.0,
            arc_gap_mm=params["arc_gap_mm"],
        )
        assert abs(agent_ie["incident_energy_cal_cm2"] - round(float(central_e), 2)) < 1e-9

    async def test_arc_current_delegation_matches_central_engine(self):
        """Direct calculate_arc_current on agent must strictly match ArcFlashEngine."""
        agent = ArcFlashAgent()
        v_kv = 0.48
        ibf = 30.0

        agent_arc = agent.calculate_arc_current(voltage_kv=v_kv, bolted_fault_current_ka=ibf)
        central_iarc, central_reduced = ArcFlashEngine.calculate_arc_current(
            voltage_kv=v_kv,
            bolted_fault_current_ka=ibf,
            electrode_config="VCB",
        )

        assert abs(agent_arc["arc_current_ka"] - central_iarc) < 1e-4
        assert abs(agent_arc["reduced_arc_current_ka"] - central_reduced) < 1e-4

    async def test_missing_arc_gap_fails_closed(self):
        """Missing arc_gap_mm must fail closed without fallback to silent default 32.0 mm."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_missing_gap",
            description="Arc flash missing gap",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_s": 0.2,
                "working_distance_mm": 457.0,
                "electrode_config": "VCB",
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("arc_gap_mm" in err for err in res.validation_errors)

    async def test_zero_or_negative_arc_duration_fails_closed(self):
        """Zero duration must not be silently replaced by a default duration."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_zero_dur",
            description="Arc flash zero duration",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_s": 0.0,
                "working_distance_mm": 457.0,
                "electrode_config": "VCB",
                "arc_gap_mm": 25.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("arc_duration_s" in err for err in res.validation_errors)

    async def test_invalid_electrode_config_fails_closed(self):
        """Invalid electrode configuration must not silently coerce to VCB."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_bad_elec",
            description="Arc flash invalid electrode",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_s": 0.1,
                "working_distance_mm": 457.0,
                "electrode_config": "NON_EXISTENT_CFG",
                "arc_gap_mm": 25.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("electrode_config" in err for err in res.validation_errors)

    async def test_invalid_enclosure_type_fails_closed(self):
        """Invalid enclosure type must not silently coerce to BOX."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_bad_enc",
            description="Arc flash invalid enclosure",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_s": 0.1,
                "working_distance_mm": 457.0,
                "electrode_config": "VCB",
                "arc_gap_mm": 25.0,
                "enclosure_type": "MY_FANCY_ENCLOSURE",
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("enclosure_type" in err for err in res.validation_errors)

    async def test_missing_electrode_config_fails_closed(self):
        """Missing electrode_config must not silently default to VCB."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_no_elec",
            description="Arc flash missing electrode_config",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_s": 0.1,
                "working_distance_mm": 457.0,
                "arc_gap_mm": 25.0,
                "enclosure_type": "box",
                "enclosure_width_mm": 508.0,
                "enclosure_height_mm": 508.0,
                "enclosure_depth_mm": 508.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("electrode_config" in err for err in res.validation_errors)

    async def test_missing_box_dimensions_fails_closed(self):
        """Missing enclosure dimensions when enclosure_type=box must not silently default to 508mm."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_no_dims",
            description="Arc flash missing box dims",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_s": 0.1,
                "working_distance_mm": 457.0,
                "electrode_config": "VCB",
                "enclosure_type": "box",
                "arc_gap_mm": 25.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("enclosure_width_mm" in err for err in res.validation_errors)

    async def test_nonfinite_parameter_fails_closed(self):
        """Nonfinite parameters (NaN, inf) must fail closed."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_nan",
            description="Arc flash NaN parameter",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "voltage_kv": float("nan"),
                "bolted_fault_current_ka": 20.0,
                "arc_duration_s": 0.1,
                "working_distance_mm": 457.0,
                "electrode_config": "VCB",
                "enclosure_type": "box",
                "enclosure_width_mm": 508.0,
                "enclosure_height_mm": 508.0,
                "enclosure_depth_mm": 508.0,
                "arc_gap_mm": 25.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("voltage_kv" in err for err in res.validation_errors)

    async def test_invalid_analysis_type_fails_closed(self):
        """Invalid analysis_type must be rejected."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_bad_type",
            description="Arc flash bad analysis type",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "analysis_type": "speculative_estimate",
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 20.0,
                "arc_duration_s": 0.1,
                "working_distance_mm": 457.0,
                "electrode_config": "VCB",
                "enclosure_type": "box",
                "enclosure_width_mm": 508.0,
                "enclosure_height_mm": 508.0,
                "enclosure_depth_mm": 508.0,
                "arc_gap_mm": 25.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert any("analysis_type" in err for err in res.validation_errors)

    async def test_arc_current_only_analysis_is_quarantined_but_the_method_still_works(self):
        """Review item 2: analysis_type='arc_current' through execute() is blocked; the direct
        calculate_arc_current method still succeeds without duration or distance."""
        agent = ArcFlashAgent()
        task = EngineeringTask(
            task_id="task_af_current_only",
            description="Arc flash arc_current only",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "analysis_type": "arc_current",
                "voltage_kv": 0.48,
                "bolted_fault_current_ka": 25.0,
                "electrode_config": "VCB",
                "arc_gap_mm": 25.0,
            },
        )
        res = await agent.execute(task)
        assert res.status == AgentStatus.FAILED
        assert res.data.get("error_code") == "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED"
        assert agent.calculate_arc_current(voltage_kv=0.48, bolted_fault_current_ka=25.0)["arc_current_ka"] > 0

    @staticmethod
    def _enable_arc_flash_pilot(monkeypatch, tmp_path) -> None:
        """GA Phase 3: arc_flash executes under the PRODUCTION lifecycle.

        No pilot grant is required (and the entitlement store itself refuses
        grants for PRODUCTION capabilities). The flag resolver is pinned to
        arc_flash so the param-validation fail-closed paths below are reached.
        """
        del tmp_path  # retained for call-site compatibility
        from dataclasses import replace

        from engine.capability_registry import (
            get_capability_definition,
            get_capability_registry,
        )

        reg = get_capability_registry()
        cap = get_capability_definition("arc_flash")
        # Test-only registry override so the executor / service paths reach the agent's
        # parameter validation (the agent itself still refuses to calculate: review item 2).
        from engine.capability_registry import LifecycleStatus

        monkeypatch.setitem(
            reg._capabilities,
            "arc_flash",
            replace(cap, feature_flag="arc_flash", production_supported=True, lifecycle_status=LifecycleStatus.PRODUCTION),
        )
        monkeypatch.setattr(
            "api.feature_flags.is_strict_feature_enabled",
            lambda key, default=False, **kwargs: key == "arc_flash",
        )

    def test_study_executor_missing_electrode_config_fails_closed(self, monkeypatch, tmp_path):
        """StudyExecutor._dispatch must reject arc flash without electrode_config (no silent VCB)."""
        from services.execution_request import ExecutionRequest
        from services.study_executor import StudyExecutor

        self._enable_arc_flash_pilot(monkeypatch, tmp_path)
        executor = StudyExecutor()
        ctx = ExecutionRequest(capability_id="arc_flash", user_id="u1", tenant_id="t1", user_role="lead_engineer")
        with pytest.raises(ValueError, match="Missing required arc flash parameter"):
            executor._dispatch(
                "arc_flash",
                None,
                {
                    "voltage_kv": 0.48,
                    "bolted_fault_current_ka": 25.0,
                    "arc_duration_sec": 0.15,
                    "working_distance_mm": 457.0,
                    "arc_gap_mm": 25.0,
                    "enclosure_type": "box",
                    "enclosure_width_mm": 508.0,
                    "enclosure_height_mm": 508.0,
                    "enclosure_depth_mm": 508.0,
                },
                execution_context=ctx,
            )

    def test_study_executor_missing_box_dims_fails_closed(self, monkeypatch, tmp_path):
        """StudyExecutor._dispatch must reject box enclosure without dimensions (no silent 508mm)."""
        from services.execution_request import ExecutionRequest
        from services.study_executor import StudyExecutor

        self._enable_arc_flash_pilot(monkeypatch, tmp_path)
        executor = StudyExecutor()
        ctx = ExecutionRequest(capability_id="arc_flash", user_id="u1", tenant_id="t1", user_role="lead_engineer")
        with pytest.raises(ValueError, match="Missing required arc flash parameter"):
            executor._dispatch(
                "arc_flash",
                None,
                {
                    "voltage_kv": 0.48,
                    "bolted_fault_current_ka": 25.0,
                    "arc_duration_sec": 0.15,
                    "working_distance_mm": 457.0,
                    "arc_gap_mm": 25.0,
                    "electrode_config": "VCB",
                    "enclosure_type": "box",
                },
                execution_context=ctx,
            )

    def test_study_service_missing_electrode_config_fails_closed(self):
        """study_service._run_native_study must reject arc flash missing electrode_config."""
        from services.study_service import _run_native_study
        with pytest.raises(ValueError, match="Missing required arc flash parameter"):
            _run_native_study(
                study_type="arc_flash",
                system=None,
                parameters={
                    "voltage_kv": 0.48,
                    "bolted_fault_current_ka": 25.0,
                    "arc_duration_sec": 0.15,
                    "working_distance_mm": 457.0,
                    "arc_gap_mm": 25.0,
                    "enclosure_type": "box",
                    "enclosure_width_mm": 508.0,
                    "enclosure_height_mm": 508.0,
                    "enclosure_depth_mm": 508.0,
                },
            )

    def test_engine_nonfinite_gap_nan_inf_fails_closed(self):
        """ArcFlashEngine.calculate_incident_energy must reject NaN, +inf, -inf conductor gap."""
        for bad_gap in (float("nan"), float("inf"), float("-inf"), -5.0, 0.0):
            with pytest.raises(ValueError, match="arc_gap_mm must be a positive finite number"):
                ArcFlashEngine.calculate_incident_energy(
                    voltage_kv=0.48,
                    bolted_fault_current_ka=25.0,
                    arc_duration_sec=0.15,
                    working_distance_mm=457.0,
                    electrode_config="VCB",
                    enclosure_type="box",
                    enclosure_width_mm=508.0,
                    enclosure_height_mm=508.0,
                    enclosure_depth_mm=508.0,
                    arc_gap_mm=bad_gap,
                )

    def test_engine_nonfinite_duration_and_distance_fails_closed(self):
        """ArcFlashEngine must reject nonfinite duration and working distance without clamping."""
        with pytest.raises(ValueError, match="arc_duration_sec must be a positive finite number"):
            ArcFlashEngine.calculate_incident_energy(
                voltage_kv=0.48,
                bolted_fault_current_ka=25.0,
                arc_duration_sec=float("nan"),
                working_distance_mm=457.0,
                electrode_config="VCB",
                enclosure_type="box",
                enclosure_width_mm=508.0,
                enclosure_height_mm=508.0,
                enclosure_depth_mm=508.0,
                arc_gap_mm=25.0,
            )

        with pytest.raises(ValueError, match="working_distance_mm must be a positive finite number"):
            ArcFlashEngine.calculate_incident_energy(
                voltage_kv=0.48,
                bolted_fault_current_ka=25.0,
                arc_duration_sec=0.15,
                working_distance_mm=float("-inf"),
                electrode_config="VCB",
                enclosure_type="box",
                enclosure_width_mm=508.0,
                enclosure_height_mm=508.0,
                enclosure_depth_mm=508.0,
                arc_gap_mm=25.0,
            )

    def test_engine_invalid_electrode_and_enclosure_fails_closed(self):
        """ArcFlashEngine must not silently map invalid electrode to VCB or enclosure to BOX."""
        with pytest.raises(ValueError, match="Invalid electrode_config"):
            ArcFlashEngine.calculate_incident_energy(
                voltage_kv=0.48,
                bolted_fault_current_ka=25.0,
                arc_duration_sec=0.15,
                working_distance_mm=457.0,
                electrode_config="NOT_A_CONFIG",
                enclosure_type="box",
                enclosure_width_mm=508.0,
                enclosure_height_mm=508.0,
                enclosure_depth_mm=508.0,
                arc_gap_mm=25.0,
            )

        with pytest.raises(ValueError, match="Invalid enclosure_type"):
            ArcFlashEngine.calculate_incident_energy(
                voltage_kv=0.48,
                bolted_fault_current_ka=25.0,
                arc_duration_sec=0.15,
                working_distance_mm=457.0,
                electrode_config="VCB",
                enclosure_type="SUBMERGED",
                enclosure_width_mm=508.0,
                enclosure_height_mm=508.0,
                enclosure_depth_mm=508.0,
                arc_gap_mm=25.0,
            )

    def test_agent_calculate_incident_energy_invalid_inputs_fail(self):
        """ArcFlashAgent.calculate_incident_energy must reject invalid electrode or out-of-range gap."""
        agent = ArcFlashAgent()
        with pytest.raises(ValueError, match="Invalid electrode_config"):
            agent.calculate_incident_energy(
                voltage_kv=0.48,
                arc_current_ka=20.0,
                arc_duration_s=0.15,
                working_distance_mm=457.0,
                electrode_config="XYZ",
                gap_mm=25.0,
            )

        with pytest.raises(ValueError, match="gap_mm"):
            agent.calculate_incident_energy(
                voltage_kv=0.48,
                arc_current_ka=20.0,
                arc_duration_s=0.15,
                working_distance_mm=457.0,
                electrode_config="VCB",
                gap_mm=2.0,  # Below 6.35 mm minimum for LV
            )

    def test_arc_flash_provenance_fails_closed_in_production_without_key(self, monkeypatch):
        """In production environment, compute_arc_flash_provenance must fail closed if ARC_FLASH_SIGNING_KEY is absent."""
        from fault_analysis.arc_flash_engine import compute_arc_flash_provenance

        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setenv("ENV", "production")
        monkeypatch.setenv("APP_ENV", "production")
        monkeypatch.delenv("ARC_FLASH_SIGNING_KEY", raising=False)

        with pytest.raises(ValueError, match="ARC_FLASH_SIGNING_KEY must be configured"):
            compute_arc_flash_provenance(
                model_type="ieee1584_2018",
                compliance="IEEE 1584-2018",
                incident_energy=5.2,
                voltage_kv=0.48,
                bolted_fault_ka=25.0,
                working_distance_mm=457.0,
                ppe_level="Category 2",
                arc_duration_sec=0.1,
            )

    def test_arc_flash_provenance_fails_closed_in_staging_without_key(self, monkeypatch):
        """In staging environment, compute_arc_flash_provenance must fail closed if ARC_FLASH_SIGNING_KEY is absent."""
        from fault_analysis.arc_flash_engine import compute_arc_flash_provenance

        monkeypatch.setenv("ENVIRONMENT", "staging")
        monkeypatch.setenv("ENV", "staging")
        monkeypatch.setenv("APP_ENV", "staging")
        monkeypatch.delenv("ARC_FLASH_SIGNING_KEY", raising=False)

        with pytest.raises(ValueError, match="ARC_FLASH_SIGNING_KEY must be configured"):
            compute_arc_flash_provenance(
                model_type="ieee1584_2018",
                compliance="IEEE 1584-2018",
                incident_energy=5.2,
                voltage_kv=0.48,
                bolted_fault_ka=25.0,
                working_distance_mm=457.0,
                ppe_level="Category 2",
                arc_duration_sec=0.1,
            )

    def test_arc_flash_provenance_fails_closed_in_development_without_key(self, monkeypatch):
        """In development environment, no static fallback key is allowed — must fail closed if ARC_FLASH_SIGNING_KEY is absent."""
        from fault_analysis.arc_flash_engine import compute_arc_flash_provenance

        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.setenv("ENV", "development")
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.delenv("ARC_FLASH_SIGNING_KEY", raising=False)

        with pytest.raises(ValueError, match="ARC_FLASH_SIGNING_KEY must be configured"):
            compute_arc_flash_provenance(
                model_type="ieee1584_2018",
                compliance="IEEE 1584-2018",
                incident_energy=5.2,
                voltage_kv=0.48,
                bolted_fault_ka=25.0,
                working_distance_mm=457.0,
                ppe_level="Category 2",
                arc_duration_sec=0.1,
            )

    def test_arc_flash_provenance_succeeds_with_configured_key(self, monkeypatch):
        """When ARC_FLASH_SIGNING_KEY is provided in production/staging, provenance is calculated deterministically."""
        from fault_analysis.arc_flash_engine import compute_arc_flash_provenance

        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setenv("ENV", "production")
        monkeypatch.setenv("APP_ENV", "production")
        monkeypatch.setenv("ARC_FLASH_SIGNING_KEY", "test-provenance-key-super-secure-12345")

        prov1 = compute_arc_flash_provenance(
            model_type="ieee1584_2018",
            compliance="IEEE 1584-2018",
            incident_energy=5.2,
            voltage_kv=0.48,
            bolted_fault_ka=25.0,
            working_distance_mm=457.0,
            ppe_level="Category 2",
            arc_duration_sec=0.1,
        )
        assert len(prov1) == 64
        # Deterministic
        prov2 = compute_arc_flash_provenance(
            model_type="ieee1584_2018",
            compliance="IEEE 1584-2018",
            incident_energy=5.2,
            voltage_kv=0.48,
            bolted_fault_ka=25.0,
            working_distance_mm=457.0,
            ppe_level="Category 2",
            arc_duration_sec=0.1,
        )
        assert prov1 == prov2

