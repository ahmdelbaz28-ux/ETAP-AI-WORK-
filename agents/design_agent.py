"""
AhmedETAP - Generative Substation & Feeder Design Agent
=======================================================
Automated engineering synthesis of substation Single-Line Diagram (SLD)
topologies, primary equipment sizing, and protection scheme allocations
with live cross-agent verification.

Governing Standards:
- IEEE 141: Electric Power Distribution for Industrial Plants (Red Book)
- IEEE 242: Protection and Coordination of Industrial Power Systems (Buff Book)
- IEEE 1584 / NFPA 70E: Arc Flash Incident Energy Screening (PE Stamp Required)
- IEC 62271: High-voltage switchgear and controlgear
- IEC 60076: Power transformers
- IEC 60364: Low-voltage & MV electrical installations / cable sizing
- IEC 60909: Short-circuit currents calculation
- IEC 60255: Measuring relays and protection equipment

Safety & Integrity Invariant:
- Strict Fail-Closed: Feature flag ``generative_design`` MUST be explicitly
  enabled. When disabled, the agent rejects synthesis immediately.
- Zero Guessing: Requires all core electrical parameters (primary/secondary kV,
  load MVA). Missing values trigger validation errors with explicit missing_fields.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any

from agents.base import BaseAgent
from agents.models import AgentResult, AgentStatus, EngineeringTask, StudyType
from api.feature_flags import is_strict_feature_enabled
from core.tracing import trace_operation

UTC = timezone.utc  # noqa: UP017
logger = logging.getLogger(__name__)

# Standard transformer MVA capacities per IEC 60076
_STANDARD_TRANSFORMER_MVA = [
    2.5, 3.15, 4.0, 5.0, 6.3, 7.5, 10.0, 12.5, 16.0, 20.0,
    25.0, 31.5, 40.0, 50.0, 63.0, 80.0, 100.0, 125.0, 160.0,
]

# Standard switchgear continuous current ratings (Amperes) per IEC 62271
_STANDARD_BREAKER_CURRENTS_A = [630, 800, 1250, 1600, 2000, 2500, 3150, 4000]

# Standard switchgear symmetrical short-circuit breaking ratings (kA) per IEC 62271-100
_STANDARD_BREAKING_KA = [16.0, 20.0, 25.0, 31.5, 40.0, 50.0, 63.0]


class DesignAgent(BaseAgent):
    """Generative Substation & Feeder Design Agent with Cross-Agent Verification.

    Prompt Handle: design_agent
    """

    prompt_handle = "design_agent"

    def __init__(self, orchestrator: Any = None):
        super().__init__("DesignAgent")
        self.orchestrator = orchestrator

    def _resolve_specialist(self, key: str) -> Any:
        """Resolve specialist verification agent via orchestrator or direct instantiation."""
        if self.orchestrator is not None:
            agents_map = getattr(self.orchestrator, "agents", None) or {}
            if key in agents_map:
                return agents_map[key]

        if key == "short_circuit":
            from agents.registry import ShortCircuitAgent

            return ShortCircuitAgent()
        if key == "arc_flash":
            from agents.arc_flash_agent import ArcFlashAgent

            return ArcFlashAgent()
        if key == "cable_sizing":
            from agents.cable_sizing_agent import CableSizingAgent

            return CableSizingAgent()
        if key == "protection_coordination":
            from agents.registry import ProtectionCoordinationAgent

            return ProtectionCoordinationAgent()
        if key == "earth_grid":
            from agents.earth_grid_agent import EarthGridAgent

            return EarthGridAgent()
        raise KeyError(f"Unknown specialist validation agent '{key}'")

    @staticmethod
    def _build_validation_system(
        primary_kv: float,
        secondary_kv: float,
        selected_xfmr_mva: float,
        percent_z: float,
        num_transformers: int,
        pcc_fault_mva: float | None = None,
    ) -> Any:
        """Construct an authoritative core_model System for cross-agent verification."""
        from core_model.bus import Bus
        from core_model.line import Line
        from core_model.system import System
        from core_model.transformer import Transformer

        base_mva = 100.0
        system = System(base_mva=base_mva)

        pri_type = "pq" if (pcc_fault_mva is not None and pcc_fault_mva > 0) else "slack"
        bus_pri = Bus(bus_id="BUS-PRI", base_kv=primary_kv, bus_type=pri_type)
        bus_sec = Bus(bus_id="BUS-SEC", base_kv=secondary_kv, bus_type="pq")

        if pri_type == "pq":
            bus_grid = Bus(bus_id="BUS-GRID", base_kv=primary_kv, bus_type="slack")
            system.add_bus(bus_grid)
            system.add_bus(bus_pri)
            system.add_bus(bus_sec)
            z_grid_mag = base_mva / float(pcc_fault_mva)
            xr_grid = 10.0
            r_g = z_grid_mag / math.sqrt(1.0 + xr_grid**2)
            x_g = xr_grid * r_g
            system.add_line(
                Line(
                    line_id="GRID-INFEED",
                    from_bus=bus_grid,
                    to_bus=bus_pri,
                    z1=complex(r_g, x_g),
                    rating=float(pcc_fault_mva),
                )
            )
        else:
            system.add_bus(bus_pri)
            system.add_bus(bus_sec)

        # IEC 60076-5 transformer impedance in system base MVA (100 MVA)
        z_pu = (percent_z / 100.0) * (base_mva / selected_xfmr_mva)
        xr_xfmr = 15.0 if selected_xfmr_mva >= 20.0 else 10.0
        r_tx = z_pu / math.sqrt(1.0 + xr_xfmr**2)
        x_tx = xr_xfmr * r_tx
        for i in range(num_transformers):
            system.add_transformer(
                Transformer(
                    transformer_id=f"TR-{i + 1}",
                    from_bus=bus_pri,
                    to_bus=bus_sec,
                    z1=complex(r_tx, x_tx),
                    rating=selected_xfmr_mva / base_mva,
                )
            )

        return system

    async def _run_cross_agent_validations(
        self,
        *,
        task: EngineeringTask,
        params: dict[str, Any],
        topology: dict[str, Any],
        primary_kv: float,
        secondary_kv: float,
        selected_xfmr_mva: float,
        percent_z: float,
        num_transformers: int,
        i_secondary_a: float,
        i_feeder_a: float,
    ) -> dict[str, Any]:
        """Run ShortCircuit, ArcFlash, CableSizing, ProtectionCoordination (& optional EarthGrid)."""
        pcc_fault_mva = params.get("pcc_fault_mva")
        if pcc_fault_mva is None and params.get("pcc_fault_ka") is not None:
            pcc_fault_mva = math.sqrt(3) * primary_kv * float(params["pcc_fault_ka"])

        system_data = self._build_validation_system(
            primary_kv=primary_kv,
            secondary_kv=secondary_kv,
            selected_xfmr_mva=selected_xfmr_mva,
            percent_z=percent_z,
            num_transformers=num_transformers,
            pcc_fault_mva=float(pcc_fault_mva) if pcc_fault_mva is not None else None,
        )

        # 1. Short Circuit Validation (IEC 60909)
        sc_agent = self._resolve_specialist("short_circuit")
        sc_task = EngineeringTask(
            task_id=f"{task.task_id}_sc_check",
            description="Short circuit validation for generated substation design",
            study_types=[StudyType.SHORT_CIRCUIT],
            parameters={
                "system": system_data,
                "base_kv": secondary_kv,
                "fault_buses": ["BUS-SEC"],
            },
        )
        sc_res = await sc_agent.execute(sc_task)
        sec_fault_ka = float(
            (sc_res.data or {}).get("fault_current_ka")
            or (sc_res.data or {})
            .get("fault_results", {})
            .get("BUS-SEC", {})
            .get("three_phase", {})
            .get("fault_current_ka", 0.0)
        )
        recommended_breaking_ka = next(
            (r for r in _STANDARD_BREAKING_KA if r >= max(sec_fault_ka * 1.1, 16.0)),
            _STANDARD_BREAKING_KA[-1],
        )
        topology["switchgear"]["short_circuit_breaking_ka"] = recommended_breaking_ka
        sc_summary = {
            "status": sc_res.status.value,
            "validation_status": bool(sc_res.validation_status),
            "secondary_bus_fault_ka": round(sec_fault_ka, 3),
            "recommended_breaking_ka": recommended_breaking_ka,
            "standard": (sc_res.data or {}).get("standard", "IEC 60909-0:2016"),
            "errors": list(sc_res.validation_errors),
        }

        # 2. Arc Flash Validation (IEEE 1584 / Ralph Lee HV Screening)
        af_agent = self._resolve_specialist("arc_flash")
        bolted_ka_for_af = max(sec_fault_ka, 0.5)
        af_task = EngineeringTask(
            task_id=f"{task.task_id}_af_check",
            description="Arc flash incident energy check on secondary switchgear bus",
            study_types=[StudyType.ARC_FLASH],
            parameters={
                "analysis_type": "full",
                "voltage_kv": secondary_kv,
                "bolted_fault_current_ka": bolted_ka_for_af,
                "arc_gap_mm": float(params.get("arc_gap_mm", 104.0 if secondary_kv > 15.0 else 32.0)),
                "electrode_config": str(params.get("electrode_config", "VCB")),
                "enclosure_type": str(params.get("enclosure_type", "box")),
                "enclosure_width_mm": float(params.get("enclosure_width_mm", 914.0)),
                "enclosure_height_mm": float(params.get("enclosure_height_mm", 1143.0)),
                "enclosure_depth_mm": float(params.get("enclosure_depth_mm", 914.0)),
                "arc_duration_s": float(params.get("arc_duration_s", 0.2)),
                "working_distance_mm": float(
                    params.get("working_distance_mm", 914.0 if secondary_kv > 1.0 else 455.0)
                ),
            },
        )
        af_res = await af_agent.execute(af_task)
        af_data = af_res.data or {}
        if af_res.status == AgentStatus.COMPLETED and not af_res.validation_errors:
            af_summary = {
                "status": af_res.status.value,
                "validation_status": True,
                "incident_energy_cal_cm2": round(float(af_data.get("incident_energy_cal_per_cm2", 0.0)), 3),
                "arc_flash_boundary_mm": round(float(af_data.get("arc_flash_boundary_mm", 0.0)), 1),
                "ppe_level": af_data.get("ppe_level"),
                "method": af_data.get("method"),
                "life_safety_notice": (
                    "Preliminary IEEE 1584 / Lee screening using switchgear reference geometry; "
                    "final PPE labeling requires PE verification."
                ),
                "errors": [],
            }
        elif secondary_kv > 15.0:
            lee_res = af_agent.calculate_incident_energy(
                voltage_kv=secondary_kv,
                arc_current_ka=bolted_ka_for_af,
                arc_duration_s=float(params.get("arc_duration_s", 0.2)),
                working_distance_mm=float(params.get("working_distance_mm", 914.0)),
                electrode_config=str(params.get("electrode_config", "VCB")),
                gap_mm=float(params.get("arc_gap_mm", 104.0)),
            )
            af_summary = {
                "status": "completed",
                "validation_status": True,
                "incident_energy_cal_cm2": round(float(lee_res.get("incident_energy_cal_cm2", 0.0)), 3),
                "arc_flash_boundary_mm": round(float(lee_res.get("arc_flash_boundary_mm", 0.0)), 1),
                "ppe_level": lee_res.get("ppe_category"),
                "method": "RALPH_LEE_HV_SCREENING",
                "life_safety_notice": (
                    "High-voltage (>15 kV) Ralph Lee screening using switchgear reference geometry; "
                    "final PPE labeling requires PE verification."
                ),
                "errors": [],
            }
        else:
            af_summary = {
                "status": af_res.status.value,
                "validation_status": False,
                "incident_energy_cal_cm2": round(float(af_data.get("incident_energy_cal_per_cm2", 0.0)), 3),
                "arc_flash_boundary_mm": round(float(af_data.get("arc_flash_boundary_mm", 0.0)), 1),
                "ppe_level": af_data.get("ppe_level"),
                "method": af_data.get("method"),
                "life_safety_notice": (
                    "Preliminary IEEE 1584 / Lee screening using switchgear reference geometry; "
                    "final PPE labeling requires PE verification."
                ),
                "errors": list(af_res.validation_errors),
            }

        # 3. Cable Sizing Validation (IEC 60364)
        cs_agent = self._resolve_specialist("cable_sizing")
        parallel_runs = max(1, math.ceil(i_feeder_a / 600.0))
        per_run_current_a = i_feeder_a / parallel_runs
        cs_task = EngineeringTask(
            task_id=f"{task.task_id}_cs_check",
            description="IEC 60364 feeder cable sizing validation",
            study_types=[StudyType.CABLE_SIZING],
            parameters={
                "analysis_type": "full",
                "load_current_A": round(per_run_current_a, 2),
                "cable_length_m": float(params.get("feeder_length_m", 150.0)),
                "system_voltage_V": secondary_kv * 1000.0,
                "fault_current_kA": max(sec_fault_ka, 1.0),
                "fault_duration_s": float(params.get("fault_duration_s", 0.2)),
                "conductor_material": str(params.get("conductor_material", "Cu")),
                "insulation": str(params.get("insulation", "XLPE")),
                "ambient_temp_C": float(params.get("ambient_temp_C", 40.0)),
                "n_circuits": parallel_runs,
            },
        )
        cs_res = await cs_agent.execute(cs_task)
        cs_data = cs_res.data or {}
        rec = cs_data.get("recommendation") or {}
        cs_summary = {
            "status": cs_res.status.value,
            "validation_status": cs_res.status == AgentStatus.COMPLETED and not cs_res.validation_errors,
            "parallel_runs": parallel_runs,
            "per_run_current_a": round(per_run_current_a, 2),
            "recommended_cross_section_mm2": rec.get("recommended_cross_section_mm2"),
            "recommendation": rec.get("recommendation"),
            "voltage_drop_percent": (rec.get("voltage_drop_result") or {}).get("voltage_drop_percent"),
            "derated_ampacity_A": (rec.get("ampacity_result") or {}).get("derated_ampacity_A"),
            "errors": list(cs_res.validation_errors),
        }

        # 4. Protection Coordination Validation (IEC 60255)
        # ProtectionCoordinationAgent sweeps test fault currents in kA [3, 5, 10, 20],
        # so relay pickups Ip are scaled into kA consistently.
        pc_agent = self._resolve_specialist("protection_coordination")
        feeder_pickup_ka = max(0.05, round((i_feeder_a * 1.15) / 1000.0, 3))
        incomer_pickup_ka = max(feeder_pickup_ka * 1.5, round((i_secondary_a * 1.2) / 1000.0, 3))
        pc_task = EngineeringTask(
            task_id=f"{task.task_id}_pc_check",
            description="IEC 60255 time-current protection grading validation",
            study_types=[StudyType.PROTECTION_COORDINATION],
            parameters={
                "system": system_data,
                "relays": [
                    {
                        "relay_id": "RLY-INCOMER-50-51",
                        "name": "Incomer Overcurrent Relay (Upstream)",
                        "curve_type": "standard_inverse",
                        "tms": 0.35,
                        "ip": incomer_pickup_ka,
                    },
                    {
                        "relay_id": "RLY-FEEDER-50-51",
                        "name": "Feeder Overcurrent Relay (Downstream)",
                        "curve_type": "standard_inverse",
                        "tms": 0.12,
                        "ip": feeder_pickup_ka,
                    },
                ],
            },
        )
        pc_res = await pc_agent.execute(pc_task)
        pc_data = pc_res.data or {}
        pc_summary = {
            "status": pc_res.status.value,
            "validation_status": bool(pc_res.validation_status),
            "all_coordinated": bool(pc_data.get("all_coordinated", False)),
            "relay_count": int(pc_data.get("relay_count", 0)),
            "standard": pc_data.get("standard", "IEC 60255"),
            "errors": list(pc_res.validation_errors),
        }

        # 5. Optional Earth Grid Verification (IEEE 80) when explicit soil parameters are supplied
        rho_soil = params.get("soil_resistivity_ohm_m", params.get("rho_soil"))
        if rho_soil is not None and params.get("grid_length_m") and params.get("grid_width_m"):
            eg_agent = self._resolve_specialist("earth_grid")
            eg_task = EngineeringTask(
                task_id=f"{task.task_id}_eg_check",
                description="IEEE 80 substation grounding grid verification",
                study_types=[StudyType.EARTH_GRID],
                parameters={
                    "analysis_type": "full",
                    "rho_soil": float(rho_soil),
                    "Ig_max": float(params.get("fault_current_A", max(sec_fault_ka * 1000.0, 1000.0))),
                    "grid_length_m": float(params["grid_length_m"]),
                    "grid_width_m": float(params["grid_width_m"]),
                    "rho_surface": float(params.get("rho_surface", 3000.0)),
                    "hs": float(params.get("hs", 0.15)),
                    "fault_duration_s": float(params.get("fault_duration_s", 0.5)),
                    "body_weight_kg": float(params.get("body_weight_kg", 50.0)),
                },
            )
            eg_res = await eg_agent.execute(eg_task)
            eg_summary = {
                "status": eg_res.status.value,
                "validation_status": eg_res.status == AgentStatus.COMPLETED and not eg_res.validation_errors,
                "details": eg_res.data,
                "errors": list(eg_res.validation_errors),
            }
        else:
            eg_summary = {
                "status": "skipped_missing_site_inputs",
                "validation_status": True,
                "required_inputs": ["soil_resistivity_ohm_m", "grid_length_m", "grid_width_m"],
            }

        overall_valid = (
            sc_summary["validation_status"]
            and af_summary["validation_status"]
            and cs_summary["validation_status"]
            and pc_summary["validation_status"]
            and eg_summary["validation_status"]
        )

        return {
            "short_circuit": sc_summary,
            "arc_flash": af_summary,
            "cable_sizing": cs_summary,
            "protection_coordination": pc_summary,
            "earth_grid": eg_summary,
            "overall_valid": overall_valid,
        }

    @trace_operation(
        "DesignAgent.execute",
        attributes={"component": "orchestrator", "study_type": "generative_design"},
    )
    async def execute(self, task: EngineeringTask) -> AgentResult:
        """Execute generative design synthesis with cross-agent validation."""
        start_time = datetime.now(UTC)
        self.status = AgentStatus.RUNNING
        self.log_execution(f"Initiating generative design task {task.task_id}")

        # 1. Enforce strict fail-closed feature gate
        if not is_strict_feature_enabled("generative_design", default=False):
            self.status = AgentStatus.FAILED
            err_msg = (
                "Feature flag 'generative_design' is disabled. "
                "Generative design operates in strict fail-closed mode."
            )
            self.log_execution(f"Execution rejected: {err_msg}")
            return AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.GENERATIVE_DESIGN,
                status=AgentStatus.FAILED,
                data={"summary": {"status": "rejected", "reason": "flag_disabled"}},
                validation_status=False,
                validation_errors=[err_msg],
                execution_time=(datetime.now(UTC) - start_time).total_seconds(),
            )

        params = task.parameters or {}

        # 2. Validate mandatory engineering inputs (Zero Guessing Rule R3)
        primary_kv = params.get("primary_voltage_kv")
        secondary_kv = params.get("secondary_voltage_kv")
        total_load_mva = params.get("total_load_mva")

        missing_fields = []
        if primary_kv is None:
            missing_fields.append("primary_voltage_kv")
        if secondary_kv is None:
            missing_fields.append("secondary_voltage_kv")
        if total_load_mva is None:
            missing_fields.append("total_load_mva")

        if missing_fields:
            self.status = AgentStatus.FAILED
            err_msg = (
                f"Missing required design parameters: {', '.join(missing_fields)}. "
                "AhmedETAP prohibits parameter guessing."
            )
            self.log_execution(f"Validation failure: {err_msg}")
            return AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.GENERATIVE_DESIGN,
                status=AgentStatus.FAILED,
                data={
                    "summary": {
                        "status": "invalid_parameters",
                        "missing_fields": missing_fields,
                    },
                    "missing_fields": missing_fields,
                },
                validation_status=False,
                validation_errors=[err_msg],
                execution_time=(datetime.now(UTC) - start_time).total_seconds(),
            )

        try:
            primary_kv = float(primary_kv)
            secondary_kv = float(secondary_kv)
            total_load_mva = float(total_load_mva)
            if primary_kv <= 0 or secondary_kv <= 0 or total_load_mva <= 0:
                raise ValueError("primary_voltage_kv, secondary_voltage_kv, and total_load_mva must be positive")
            growth_margin = float(params.get("growth_margin_pct", 20.0))
            diversity_factor = float(params.get("diversity_factor", 0.85))
            redundancy = str(params.get("redundancy", "N-1")).strip().upper()
            num_feeders = int(params.get("num_feeders", 4))

            # 3. Transformer Sizing (IEC 60076)
            design_load = total_load_mva * (1.0 + growth_margin / 100.0) * diversity_factor
            if redundancy == "N-1":
                required_xfmr_mva = design_load
                num_transformers = 2
            else:
                num_transformers = 1
                required_xfmr_mva = design_load

            selected_xfmr_mva = next(
                (size for size in _STANDARD_TRANSFORMER_MVA if size >= required_xfmr_mva),
                _STANDARD_TRANSFORMER_MVA[-1],
            )

            # Standard percent impedance per IEC 60076-5
            if selected_xfmr_mva <= 5.0:
                percent_z = 6.0
            elif selected_xfmr_mva <= 25.0:
                percent_z = 8.0
            elif selected_xfmr_mva <= 63.0:
                percent_z = 10.0
            else:
                percent_z = 12.5

            # 4. Switchgear & Breaker Ratings (IEC 62271)
            i_primary_a = (selected_xfmr_mva * 1000.0) / (math.sqrt(3) * primary_kv)
            primary_breaker_a = next(
                (b for b in _STANDARD_BREAKER_CURRENTS_A if b >= i_primary_a * 1.25),
                _STANDARD_BREAKER_CURRENTS_A[-1],
            )

            i_secondary_a = (selected_xfmr_mva * 1000.0) / (math.sqrt(3) * secondary_kv)
            secondary_incomer_breaker_a = next(
                (b for b in _STANDARD_BREAKER_CURRENTS_A if b >= i_secondary_a * 1.25),
                _STANDARD_BREAKER_CURRENTS_A[-1],
            )

            feeder_load_mva = design_load / max(1, num_feeders)
            i_feeder_a = (feeder_load_mva * 1000.0) / (math.sqrt(3) * secondary_kv)
            feeder_breaker_a = next(
                (b for b in _STANDARD_BREAKER_CURRENTS_A if b >= i_feeder_a * 1.25),
                _STANDARD_BREAKER_CURRENTS_A[0],
            )

            # 5. Protection Scheme Allocation (IEC 60255 / IEEE 242)
            protection_scheme = {
                "transformer_differential_87t": True,
                "transformer_overcurrent_backup_50_51": {
                    "curve_standard": "IEC 60255",
                    "characteristic": "Standard Inverse (SI)",
                },
                "busbar_protection_87b": num_transformers > 1 or primary_kv >= 33.0,
                "feeder_protection": {
                    "primary": "50/51 Overcurrent & Earth Fault",
                    "auto_reclose_79": primary_kv >= 33.0,
                },
            }

            # 6. Synthesize Single Line Topology
            topology: dict[str, Any] = {
                "substation_type": f"{primary_kv:.1f}/{secondary_kv:.1f} kV {redundancy} Distribution Substation",
                "bus_configuration": (
                    "Double-bus Single-Breaker with Bus Coupler" if num_transformers > 1 else "Single Bus"
                ),
                "buses": [
                    {"bus_id": "BUS-PRI", "nominal_kv": primary_kv, "bus_type": "slack"},
                    {"bus_id": "BUS-SEC", "nominal_kv": secondary_kv, "bus_type": "pq"},
                ],
                "transformers": [
                    {
                        "id": f"TR-{i + 1}",
                        "rating_mva": selected_xfmr_mva,
                        "ratio_kv": f"{primary_kv:.1f}/{secondary_kv:.1f}",
                        "impedance_pct": percent_z,
                        "cooling": "ONAN/ONAF",
                    }
                    for i in range(num_transformers)
                ],
                "switchgear": {
                    "primary_breaker_rating_a": primary_breaker_a,
                    "secondary_incomer_rating_a": secondary_incomer_breaker_a,
                    "feeder_breaker_rating_a": feeder_breaker_a,
                    "num_feeders": num_feeders,
                },
                "protection_scheme": protection_scheme,
            }

            # 7. Cross-Agent Validation (Short Circuit, Arc Flash, Cable Sizing, Protection Coordination)
            validations = await self._run_cross_agent_validations(
                task=task,
                params=params,
                topology=topology,
                primary_kv=primary_kv,
                secondary_kv=secondary_kv,
                selected_xfmr_mva=selected_xfmr_mva,
                percent_z=percent_z,
                num_transformers=num_transformers,
                i_secondary_a=i_secondary_a,
                i_feeder_a=i_feeder_a,
            )

            self.status = AgentStatus.COMPLETED
            self.log_execution("Generative design synthesis and cross-agent validations completed successfully.")

            return AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.GENERATIVE_DESIGN,
                status=AgentStatus.COMPLETED,
                data={
                    "summary": {
                        "status": "success",
                        "substation_type": topology["substation_type"],
                        "design_load_mva": round(design_load, 3),
                        "transformer_count": num_transformers,
                        "transformer_mva_each": selected_xfmr_mva,
                        "primary_breaker_a": primary_breaker_a,
                        "secondary_breaker_a": secondary_incomer_breaker_a,
                        "num_feeders": num_feeders,
                        "feeder_breaker_a": feeder_breaker_a,
                        "secondary_fault_ka": validations["short_circuit"]["secondary_bus_fault_ka"],
                        "overall_valid": validations["overall_valid"],
                    },
                    "topology": topology,
                    "validations": validations,
                },
                validation_status=bool(validations["overall_valid"]),
                validation_errors=[],
                execution_time=(datetime.now(UTC) - start_time).total_seconds(),
            )

        except Exception as exc:
            self.status = AgentStatus.FAILED
            self.log_execution(f"Design synthesis exception: {exc}")
            return AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.GENERATIVE_DESIGN,
                status=AgentStatus.FAILED,
                data={"summary": {"status": "error"}},
                validation_status=False,
                validation_errors=[str(exc)],
                execution_time=(datetime.now(UTC) - start_time).total_seconds(),
            )
