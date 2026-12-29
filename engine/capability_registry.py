"""
engine/capability_registry.py — Canonical Capability Contract & Unified Registry.

Phase 2 & Phase 3 authoritative implementation.
Single source of truth for all engineering capabilities, specialist agents,
study executors, and external bridges across the platform.

All dispatch tables (engine.dispatch.STUDY_DISPATCH), agent mappings
(agents.STUDY_TYPE_AGENT_MAP, agents.ETAP_EXECUTION_AGENT_MAP), and namespace
declarations (agents.registry.CANONICAL_AGENT_KEYS) are projections derived
from this canonical registry.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

from engine.arc_flash_policy import ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Phase 2: Canonical Capability Contract
# ─────────────────────────────────────────────────────────────────────────────

class ExecutorKind(str, Enum):
    """Execution model for an engineering capability."""

    NATIVE = "native"
    AGENT = "agent"
    ETAP = "etap"
    EXTERNAL_SERVICE = "external_service"
    COMPOSITE = "composite"


class LifecycleStatus(str, Enum):
    """Authoritative lifecycle status of a capability."""

    EXPERIMENTAL = "experimental"
    INTERNAL = "internal"
    PILOT = "pilot"
    PRODUCTION = "production"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class CapabilityDefinition:
    """Canonical Capability Definition contract (Phase 2 & Phase 3 Production Gate).

    Attributes
    ----------
    capability_id : str
        Unique identifier for the capability (e.g. 'load_flow', 'breaker_duty').
    study_type : str | None
        Associated canonical StudyType value or dispatch key, if applicable.
    executor_kind : ExecutorKind | str
        Execution model: native, agent, etap, external_service, composite.
    input_schema : Any
        Input parameter schema specification or model definition.
    output_schema : Any
        Output result schema specification or return model.
    requires_system : bool
        Whether this capability requires a populated System/SystemSpec model.
    provider_policy : Any
        Execution provider selection policy (e.g. 'internal_python', 'etap_com').
    validation_policy : Any
        Pre/post-execution validation criteria and standards compliance rules.
    authorization_policy : Any
        Role-based access control or permission tier (e.g. 'engineer', 'admin').
    approval_policy : Any
        Maker-checker dual-control requirement or automated approval policy.
    feature_flag : str | None
        Feature flag governing activation, if gated.
    risk_class : str
        Operational risk level ('low', 'medium', 'high', 'critical').
    version : str
        Semantic version of the capability contract.
    lifecycle_status : LifecycleStatus | str
        Lifecycle status: production, pilot, internal, experimental, disabled, unavailable.
    handler : str
        Execution handler identifier (method name, class path, or endpoint).
    required_params : tuple[str, ...]
        Tuple of mandatory parameter names in request payload.
    required_system_data : tuple[str, ...]
        Tuple of mandatory system model components (e.g. ('buses', 'lines', 'base_mva')).
    agent_key : str | None
        Associated canonical agent key in agents.registry, if applicable.
    benchmark_status : str
        Benchmark validation status ('VERIFIED_BENCHMARK', 'VERIFIED_EXPERT_KB', 'VERIFIED_CANONICAL', 'PENDING', 'NONE').
    standards_scope : str
        Explicit standard edition/version and clause scope (e.g. 'IEEE 3002.2-2018', 'IEC 60909-0:2016').
    validation_evidence : str
        Documentation of independent reference evidence, benchmark suites, and test coverage.
    reference_cases : tuple[str, ...]
        Tuple of benchmark reference case IDs validating this capability.
    validation_version : str
        Version of the validation and reference ruleset.
    production_supported : bool
        Whether this capability is officially verified and certified for production engineering execution.
    blocked_reason : str
        Domain-specific reason a DISABLED capability is quarantined (empty when not quarantined).
        Surfaced verbatim in every rejection so callers can explain the block.
    description : str
        Human-readable capability documentation.
    """

    capability_id: str
    study_type: str | None
    executor_kind: ExecutorKind | str
    input_schema: Any = None
    output_schema: Any = None
    requires_system: bool = False
    provider_policy: Any = "internal_python"
    validation_policy: Any = "standard_validation"
    authorization_policy: Any = "engineer"
    approval_policy: Any = "standard"
    feature_flag: str | None = None
    risk_class: str = "low"
    version: str = "1.0.0"
    lifecycle_status: LifecycleStatus | str = LifecycleStatus.PRODUCTION
    handler: str = ""
    required_params: tuple[str, ...] = ()
    required_system_data: tuple[str, ...] = ()
    agent_key: str | None = None
    benchmark_status: str = "VERIFIED_CANONICAL"
    standards_scope: str = "Authoritative Engineering Standards"
    validation_evidence: str = "Canonical validation and test coverage"
    reference_cases: tuple[str, ...] = ()
    validation_version: str = "1.0.0"
    production_supported: bool = True
    description: str = ""
    blocked_reason: str = ""

    def is_production_eligible(self) -> bool:
        """Deterministic evaluation of production-readiness criteria.

        A capability is eligible for PRODUCTION engineering execution if and only if:
        1. Lifecycle status is strictly PRODUCTION.
        2. production_supported is True.
        3. Lifecycle status is not DISABLED, UNAVAILABLE, EXPERIMENTAL, INTERNAL, or PILOT.
        4. Standards scope is explicitly declared and non-empty.
        5. Validation evidence is documented and non-empty.
        6. Benchmark status is verified ('VERIFIED_BENCHMARK', 'VERIFIED_EXPERT_KB', 'VERIFIED_CANONICAL').
        7. Capability ID and Executor Kind are valid.
        """
        status_str = (
            self.lifecycle_status.value
            if isinstance(self.lifecycle_status, LifecycleStatus)
            else str(self.lifecycle_status).lower()
        )
        if status_str != "production":
            return False
        if not self.production_supported:
            return False
        if not self.standards_scope or not self.standards_scope.strip():
            return False
        if not self.validation_evidence or not self.validation_evidence.strip():
            return False
        if self.benchmark_status in ("NONE", "PENDING"):
            return False
        if self.benchmark_status not in ("VERIFIED_BENCHMARK", "VERIFIED_EXPERT_KB", "VERIFIED_CANONICAL"):
            return False
        return bool(self.capability_id and self.executor_kind)


# ─────────────────────────────────────────────────────────────────────────────
# Phase 3: Canonical Capability Registry
# ─────────────────────────────────────────────────────────────────────────────

class CapabilityRegistry:
    """Unified Canonical Capability Registry.

    Promoted to single source of truth for the platform. Manages all
    CapabilityDefinition instances and produces projections for dispatch
    and agent routing.
    """

    def __init__(self) -> None:
        self._capabilities: dict[str, CapabilityDefinition] = {}
        self._study_type_index: dict[str, str] = {}
        self._agent_key_index: dict[str, str] = {}
        self._aliases: dict[str, str] = {
            "fault": "short_circuit",
            "fault_analysis": "short_circuit",
            "coordination": "protection_coordination",
            "harmonic": "harmonic_analysis",
            "opf": "optimal_power_flow",
            "protection": "protection_coordination",
            "ahmed_etap": "ahmed_etap_orchestration",
        }

    def register(self, cap: CapabilityDefinition) -> None:
        """Register a canonical capability definition."""
        if cap.capability_id in self._capabilities:
            raise ValueError(f"Capability '{cap.capability_id}' already registered")
        self._capabilities[cap.capability_id] = cap
        if cap.study_type:
            self._study_type_index[cap.study_type] = cap.capability_id
        if cap.agent_key:
            self._agent_key_index[cap.agent_key] = cap.capability_id

    def unregister(self, capability_id: str) -> bool:
        """Unregister a capability definition (useful for test isolation)."""
        cap = self._capabilities.pop(capability_id, None)
        if cap is None:
            return False
        if cap.study_type and self._study_type_index.get(cap.study_type) == capability_id:
            del self._study_type_index[cap.study_type]
        if cap.agent_key and self._agent_key_index.get(cap.agent_key) == capability_id:
            del self._agent_key_index[cap.agent_key]
        return True

    def get_capability_definition(self, capability_id: str) -> CapabilityDefinition:
        """Lookup capability definition by capability_id (or alias)."""
        if capability_id in self._capabilities:
            return self._capabilities[capability_id]
        resolved = self._aliases.get(capability_id)
        if resolved and resolved in self._capabilities:
            return self._capabilities[resolved]
        raise KeyError(f"Capability '{capability_id}' not found in canonical registry")

    def get(self, capability_id: str, default: Any = None) -> CapabilityDefinition | None:
        """Lookup capability definition or return default."""
        try:
            return self.get_capability_definition(capability_id)
        except KeyError:
            return default

    def get_by_study_type(self, study_type: str) -> CapabilityDefinition | None:
        """Lookup capability definition by study type string."""
        resolved = self._aliases.get(study_type, study_type)
        cap_id = self._study_type_index.get(resolved)
        if cap_id:
            return self._capabilities[cap_id]
        return None

    def get_by_agent_key(self, agent_key: str) -> CapabilityDefinition | None:
        """Lookup capability definition by agent key."""
        resolved = self._aliases.get(agent_key, agent_key)
        cap_id = self._agent_key_index.get(resolved)
        if cap_id:
            return self._capabilities[cap_id]
        return None

    def list_capabilities(self) -> list[CapabilityDefinition]:
        """Return all registered capability definitions."""
        return list(self._capabilities.values())

    def all_capabilities(self) -> dict[str, CapabilityDefinition]:
        """Return dictionary of all registered capability definitions."""
        return dict(self._capabilities)

    # ── Projections for Architecture Compatibility ────────────────────────

    def get_dispatch_capabilities(self) -> dict[str, CapabilityDefinition]:
        """Return the 20 dispatchable capabilities for engine.dispatch.STUDY_DISPATCH."""
        return {
            cap.study_type: cap
            for cap in self._capabilities.values()
            if cap.study_type is not None
        }

    def to_canonical_agent_keys(self) -> frozenset[str]:
        """Project the 27 canonical agent keys."""
        return frozenset(
            cap.agent_key
            for cap in self._capabilities.values()
            if cap.agent_key is not None
        )

    def to_agent_key_aliases(self) -> Mapping[str, str]:
        """Project the backward-compatible agent key aliases."""
        return dict(self._aliases)

    def to_study_type_mapping(self) -> dict[str, str]:
        """Project study_type string to agent_key mapping."""
        from agents.registry import STUDY_TYPE_MAPPING

        return dict(STUDY_TYPE_MAPPING)

    def to_study_type_agent_map(self) -> dict[Any, Any]:
        """Project StudyType enum to BaseAgent class mapping for agents.__init__.py."""
        from agents.arc_flash_agent import ArcFlashAgent
        from agents.battery_storage_agent import BatteryStorageAgent
        from agents.cable_sizing_agent import CableSizingAgent
        from agents.design_agent import DesignAgent
        from agents.digital_twin_agent import DigitalTwinAgent
        from agents.earth_grid_agent import EarthGridAgent
        from agents.etap_expert_agent import ETAPExpertAgent
        from agents.etap_gui_agent import ETAPGUIAgent
        from agents.models import StudyType
        from agents.motor_starting_agent import MotorStartingAgent
        from agents.orchestrator import (
            HarmonicAnalysisAgent,
            LoadFlowAgent,
            OptimalPowerFlowAgent,
            ProtectionCoordinationAgent,
            ShortCircuitAgent,
        )
        from agents.renewable_agent import RenewableAgent
        from agents.scada_agent import SCADAAgent
        from agents.stability_agent import StabilityAgent

        class_map: dict[str, type] = {
            "load_flow": LoadFlowAgent,
            "short_circuit": ShortCircuitAgent,
            "harmonic_analysis": HarmonicAnalysisAgent,
            "optimal_power_flow": OptimalPowerFlowAgent,
            "protection_coordination": ProtectionCoordinationAgent,
            "motor_starting": MotorStartingAgent,
            "transient_stability": StabilityAgent,
            "arc_flash": ArcFlashAgent,
            "cable_sizing": CableSizingAgent,
            "earth_grid": EarthGridAgent,
            "renewable_integration": RenewableAgent,
            "battery_storage": BatteryStorageAgent,
            "scada": SCADAAgent,
            "digital_twin": DigitalTwinAgent,
            "etap_expert": ETAPExpertAgent,
            "etap_gui": ETAPGUIAgent,
            "generative_design": DesignAgent,
        }
        res: dict[Any, Any] = {}
        for st in StudyType:
            if st.value in class_map:
                res[st] = class_map[st.value]
        return res

    def to_etap_execution_agent_map(self) -> dict[Any, Any]:
        """Project StudyType enum to ETAPExecutionAgent mapping for provider execution."""
        from agents.models import StudyType
        from agents.orchestrator import ETAPExecutionAgent

        supported_studies = (
            StudyType.LOAD_FLOW,
            StudyType.SHORT_CIRCUIT,
            StudyType.ARC_FLASH,
            StudyType.HARMONIC_ANALYSIS,
            StudyType.OPTIMAL_POWER_FLOW,
            StudyType.MOTOR_STARTING,
            StudyType.PROTECTION_COORDINATION,
            StudyType.TRANSIENT_STABILITY,
        )
        return dict.fromkeys(supported_studies, ETAPExecutionAgent)

    def get_etap_availability_status(self) -> str:
        """Consume 3-state AvailabilityStatus from etap_integration provider.

        Never advertises ETAP-integration as 'available' unless the live
        provider probe confirms AvailabilityStatus.AVAILABLE.
        """
        try:
            from etap_integration.etap_provider import get_etap_provider

            return get_etap_provider().availability_status().value
        except Exception:
            return "unknown"

    def is_etap_integration_available(self) -> bool:
        """Return True ONLY when ETAP provider reports AvailabilityStatus.AVAILABLE."""
        return self.get_etap_availability_status() == "available"


# ─────────────────────────────────────────────────────────────────────────────
# Factory & Built-in Canonical Population
# ─────────────────────────────────────────────────────────────────────────────

def _populate_canonical_registry(registry: CapabilityRegistry) -> None:
    """Populate registry with all canonical capabilities with strict maturity verification."""

    # 1. Production-Certified Native Study Capabilities (4)
    registry.register(
        CapabilityDefinition(
            capability_id="load_flow",
            study_type="load_flow",
            executor_kind=ExecutorKind.NATIVE,
            handler="run_load_flow",
            requires_system=True,
            required_params=(),
            required_system_data=("buses", "lines", "base_mva"),
            agent_key="load_flow",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEEE 3002.2-2018 (AC/DC Newton-Raphson, Fast Decoupled, DC Power Flow)",
            validation_evidence="IEEE 9-bus WSCC, IEEE 14-bus, IEEE 30-bus, IEEE 39-bus gold standard test suites",
            reference_cases=("ieee_9_bus", "ieee_14_bus", "ieee_30_bus", "ieee_39_bus"),
            production_supported=True,
            risk_class="low",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Newton-Raphson / Fast Decoupled AC/DC power flow analysis per IEEE 3002.2.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="short_circuit",
            study_type="short_circuit",
            executor_kind=ExecutorKind.NATIVE,
            handler="run_fault_analysis",
            requires_system=True,
            required_params=("bus_id",),
            required_system_data=("buses", "lines", "base_mva"),
            agent_key="short_circuit",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEC 60909-0:2016 Initial Symmetrical Short-Circuit Current (Ik'', ip, Ib, Sk'' 3-phase, SLG, line-to-line via Sequence Networks)",
            validation_evidence="IEC 60909-0:2016 4-bus industrial distribution benchmark network with independent analytical sequence network derivation",
            reference_cases=("iec60909_case_industrial_4bus",),
            production_supported=True,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Three-phase and unbalanced short-circuit analysis per IEC 60909 sequence networks.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="arc_flash",
            study_type="arc_flash",
            executor_kind=ExecutorKind.NATIVE,
            handler="run_arc_flash",
            requires_system=False,
            required_params=(
                "voltage_kv",
                "bolted_fault_current_ka",
                "arc_duration_sec",
                "working_distance_mm",
            ),
            required_system_data=(),
            agent_key="arc_flash",
            feature_flag="arc_flash",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEEE 1584-2018 Annex D Parametric Hazard Screening (0.208-15 kV, VCB/VCBB/HCB/VOA/HOA, Typical Electrode Gaps; NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL)",
            validation_evidence="Simplified empirical screening regression benchmark based on Annex D Table D.1 parameter ranges (ST-1 through ST-5 regression snapshots; NOT certified for full IEEE 1584-2018 PPE selection)",
            reference_cases=("ST-1", "ST-2", "ST-3", "ST-4", "ST-5"),
            production_supported=False,
            risk_class="high",
            version="1.1.0",
            # Review item 2 (AI-layer remediation, 2026-12-29): the simplified educational model is
            # QUARANTINED — DISABLED cannot be overridden by any feature flag — until the certified
            # IEEE 1584-2018 model is implemented (reference cases + human engineer review).
            lifecycle_status=LifecycleStatus.DISABLED,
            blocked_reason=ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE,
            description=(
                "QUARANTINED (ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED): simplified educational arc flash screening model "
                "(IEEE 1584-2018 Annex D empirical equations, NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL). No result is served "
                "through chat, reports or the API until the certified IEEE 1584-2018 model is implemented and reviewed."
            ),
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="protection_coordination",
            study_type="protection_coordination",
            executor_kind=ExecutorKind.NATIVE,
            handler="run_protection_coordination",
            requires_system=True,
            required_params=("upstream_relay_id", "downstream_relay_id"),
            required_system_data=("buses",),
            agent_key="protection_coordination",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEC 60255-151 (Standard Inverse, Very Inverse, Extremely Inverse, Long Time Inverse)",
            validation_evidence="IEC 60255-151 standard curve selectivity & operating time benchmarks",
            reference_cases=("iec60255_si_curve_benchmark", "iec60255_vi_curve_benchmark"),
            production_supported=True,
            risk_class="high",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Relay coordination and time-current curve selectivity verification per IEC 60255.",
        )
    )

    registry.register(
        CapabilityDefinition(
            capability_id="unbalanced_load_flow",
            study_type="unbalanced_load_flow",
            executor_kind=ExecutorKind.NATIVE,
            handler="run_unbalanced_load_flow",
            requires_system=False,
            required_params=("unbalanced_system",),
            required_system_data=(),
            agent_key="load_flow",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEEE 13/34/123-node test feeders; three-phase unbalanced power flow (exact Y-bus injection iteration with OpenDSS-equivalent load models and RegControl STATIC tap law)",
            validation_evidence="IEEE 13-node, IEEE 34-node (Mod1) and IEEE 123-node frozen OpenDSS reference solutions: max |dV| <= 4.4e-5 pu, max |dAng| <= 0.003 deg, regulator taps converge to the reference tap positions",
            reference_cases=("ieee13_unbalanced", "ieee34_unbalanced", "ieee123_unbalanced"),
            production_supported=True,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Three-phase unbalanced power flow for distribution networks from per-phase primitives (transformer connections, regulator tap control, OpenDSS-equivalent load models).",
        )
    )

    # 2. Agent-Routed Study Capabilities (Honest PILOT / Internal classification)
    registry.register(
        CapabilityDefinition(
            capability_id="harmonic_analysis",
            study_type="harmonic_analysis",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.orchestrator.HarmonicAnalysisAgent",
            requires_system=True,
            required_params=(),
            agent_key="harmonic_analysis",
            feature_flag="harmonic_analysis",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEEE 519-2022 Table 1 & Table 2 (Harmonic flow and point of common coupling limits)",
            validation_evidence="IEEE 519-2022 3-case benchmark suite (IEEE 13-bus distribution, 4-bus industrial ASD, 480V commercial SMPS) in engine/benchmarks/ieee_cases.py and docs/validation/harmonic_analysis_validation.md",
            production_supported=True,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Harmonic distortion and resonance assessment per IEEE 519-2022 (Production validated).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="optimal_power_flow",
            study_type="optimal_power_flow",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.orchestrator.OptimalPowerFlowAgent",
            requires_system=True,
            required_params=(),
            agent_key="optimal_power_flow",
            feature_flag="optimal_power_flow",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEEE 3002.2 & Alsac-Stott IEEE 30-bus benchmark (DC-OPF and AC-OPF economic dispatch)",
            validation_evidence="IEEE 30-bus OPF benchmark suite (DC-OPF merit order and AC-OPF quadratic dispatch) in engine/benchmarks/ieee_cases.py and docs/validation/optimal_power_flow_validation.md",
            production_supported=True,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Optimal power flow economic dispatch and voltage optimization per IEEE 3002.2 (Production validated).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="motor_starting",
            study_type="motor_starting",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.motor_starting_agent.MotorStartingAgent",
            requires_system=True,
            required_params=(),
            agent_key="motor_starting",
            feature_flag="motor_starting",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEEE 3002.7-2018 Clause 7.2 (Motor-Starting Studies RP) + IEEE 399-1997 Ch.9 & Ch.10 (legacy dynamics)",
            validation_evidence="IEEE 399 benchmark suite (DOL and Star-Delta RK4 dynamic simulation) in engine/benchmarks/ieee_cases.py and docs/validation/motor_starting_validation.md",
            production_supported=True,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Dynamic and static motor starting voltage dip assessment per IEEE 3002.7-2018 (Motor-Starting Studies RP) with IEEE 399-1997 legacy dynamics (Production validated).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="transient_stability",
            study_type="transient_stability",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.stability_agent.StabilityAgent",
            requires_system=True,
            required_params=(),
            agent_key="transient_stability",
            feature_flag="transient_stability",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEEE 399-1997 Chapter 8 (Transient & Small-Signal Stability Analysis and Critical Clearing Time)",
            validation_evidence="IEEE 399 SMIB equal-area criterion and multi-machine RK4 dynamic stability benchmark in engine/benchmarks/ieee_cases.py and docs/validation/transient_stability_validation.md",
            production_supported=True,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Transient and small-signal stability assessment per IEEE 399-1997 (Production validated).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="cable_sizing",
            study_type="cable_sizing",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.cable_sizing_agent.CableSizingAgent",
            requires_system=True,
            required_params=(),
            agent_key="cable_sizing",
            feature_flag="cable_sizing",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEC 60364-5-52:2009 Clause 523 & Table B.52.4 / IEC 60949:1988 (Ampacity derating, grouping, voltage drop, and adiabatic short-circuit withstand)",
            validation_evidence="IEC 60364-5-52 / IEC 60949 benchmark suite (3 real loads: 50kW motor, 120kW MDB, 25kW Al HVAC) in engine/benchmarks/ieee_cases.py and docs/validation/cable_sizing_validation.md",
            production_supported=True,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Cable ampacity, derating, and voltage drop sizing per IEC 60364 (Production validated).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="earth_grid",
            study_type="earth_grid",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.earth_grid_agent.EarthGridAgent",
            requires_system=True,
            required_params=(),
            agent_key="earth_grid",
            feature_flag="earth_grid",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEEE 80-2013 Section 16 & Annex B / IEEE 81-2012 (Substation grounding grid design, mesh/step/touch voltage, and tolerable limits)",
            validation_evidence="IEEE 80-2013 Annex B standard worked example (70x70m and 50x40m grids) in engine/benchmarks/ieee_cases.py and docs/validation/earth_grid_validation.md",
            production_supported=True,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Substation grounding grid design and step/touch potential per IEEE 80 (Production validated).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="renewable_integration",
            study_type="renewable_integration",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.renewable_agent.RenewableAgent",
            requires_system=True,
            required_params=(),
            agent_key="renewable_integration",
            feature_flag="renewable_integration",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEEE 1547-2018 Clause 5 & 6 / IEEE 1547.1-2020 / IEC 61400-12-1 (DER interconnection, measured solar PV/wind curves, voltage regulation, and ride-through)",
            validation_evidence="IEEE 1547-2018 / IEC 61400-12-1 benchmark suite (measured NSRDB 24h solar profile, Vestas V80 wind curve, Category II compliance) in engine/benchmarks/ieee_cases.py and docs/validation/renewable_integration_validation.md",
            production_supported=True,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Distributed energy resource (PV/Wind) grid integration per IEEE 1547-2018 (Production validated).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="battery_storage",
            study_type="battery_storage",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.battery_storage_agent.BatteryStorageAgent",
            requires_system=True,
            required_params=(),
            agent_key="battery_storage",
            feature_flag="battery_storage",
            benchmark_status="VERIFIED_BENCHMARK",
            standards_scope="IEC 62933-1:2018 / IEC 62933-2-1:2017 (Clause 5 & 6) / IEC 62933-5-2:2020",
            validation_evidence="IEC 62933 BESS Sizing, Dispatch & Degradation Benchmarks (Benchmark #12 in scripts/run_ieee_benchmarks.py; tests/test_battery_storage_acceptance.py; tests/scenarios/test_battery_storage_scenario.py)",
            production_supported=True,
            risk_class="medium",
            version="2.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Battery energy storage system (BESS) sizing, TOU arbitrage dispatch, financial ROI & cycle life degradation per IEC 62933.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="scada",
            study_type="scada",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.scada_agent.SCADAAgent",
            requires_system=True,
            required_params=(),
            agent_key="scada",
            feature_flag="scada",
            benchmark_status="PENDING",
            standards_scope="IEC 61850 (SCADA data mapping and state estimation)",
            validation_evidence="SCADA agent unit test suite",
            production_supported=False,
            risk_class="high",
            authorization_policy="lead_engineer",
            approval_policy="dual_control",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PILOT,
            description="SCADA integration, state estimation, and data mapping per IEC 61850 (pilot status).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="digital_twin",
            study_type="digital_twin",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.digital_twin_agent.DigitalTwinAgent",
            requires_system=True,
            required_params=(),
            agent_key="digital_twin",
            feature_flag="digital_twin",
            benchmark_status="NONE",
            standards_scope="Platform Digital Twin Synchronization",
            validation_evidence="Digital twin state store tests",
            production_supported=False,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PILOT,
            description="Real-time digital twin synchronization (PILOT silent-observer; no actuation).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="etap_expert",
            study_type="etap_expert",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.etap_expert_agent.ETAPExpertAgent",
            requires_system=False,
            required_params=("question",),
            agent_key="etap_expert",
            benchmark_status="VERIFIED_EXPERT_KB",
            standards_scope="IEEE / IEC ETAP Engineering Knowledge Base Guidelines, NFPA 70E, NEC",
            validation_evidence="22 deterministic scenario tests covering complete/incomplete/incorrect/adms formats",
            reference_cases=("etap_expert_6step_workflow", "etap_expert_adms_scenarios"),
            production_supported=True,
            risk_class="low",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="ETAP expert knowledge base reasoning and engineering guidance.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="etap_gui",
            study_type="etap_gui",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.etap_gui_agent.ETAPGUIAgent",
            requires_system=False,
            required_params=("question",),
            agent_key="etap_gui",
            feature_flag="etap_gui",
            benchmark_status="PENDING",
            standards_scope="ETAP Graphical Interface Computer-Use Navigation",
            validation_evidence="CUA safety kill-switch test suite",
            production_supported=False,
            risk_class="high",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PILOT,
            description="ETAP graphical interface navigation and CUA automation with kill-switch safeguards (pilot status).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="generative_design",
            study_type="generative_design",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.design_agent.DesignAgent",
            requires_system=False,
            required_params=(),
            agent_key="generative_design",
            feature_flag="generative_design",
            benchmark_status="VERIFIED_CROSS_AGENT",
            standards_scope="IEEE 141/242, IEC 62271/60076/60364/60909 Substation Topology Synthesis",
            validation_evidence="DesignAgent scenario suite + cross-agent ShortCircuit/ArcFlash/CableSizing/Protection checks",
            reference_cases=("generative_design_132_33kv_n1",),
            production_supported=True,
            risk_class="high",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Generative substation & feeder SLD topology synthesis with cross-agent engineering validation.",
        )
    )

    # 3. External / Bridge Study Capabilities (3)
    registry.register(
        CapabilityDefinition(
            capability_id="ahmed_etap_orchestration",
            study_type="ahmed_etap_orchestration",
            executor_kind=ExecutorKind.COMPOSITE,
            handler="AhmedETAPSkillAgent",
            requires_system=False,
            required_params=(),
            agent_key="ahmed_etap",
            feature_flag="ahmed_etap_orchestration",
            benchmark_status="PENDING",
            standards_scope="Autonomous Multi-Agent Power System Orchestration",
            validation_evidence="Multi-agent composite pipeline tests",
            production_supported=False,
            risk_class="high",
            authorization_policy="lead_engineer",
            approval_policy="maker_checker",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PILOT,
            description="Autonomous multi-agent study orchestrator combining load flow, short circuit, and protection.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="optimization",
            study_type="optimization",
            executor_kind=ExecutorKind.AGENT,
            handler="agents.optimizers.optimization_agent.OptimizationAgent",
            requires_system=False,
            required_params=(),
            agent_key="optimization",
            feature_flag="optimization",
            benchmark_status="PENDING",
            standards_scope="Metaheuristic Swarm Optimization (PSO filter design and placement)",
            validation_evidence="Optimization agent test suite",
            production_supported=False,
            risk_class="medium",
            authorization_policy="engineer",
            approval_policy="standard",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PILOT,
            description="Specialist optimization agent delivering metaheuristic swarm optimizations.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="breaker_duty",
            study_type="breaker_duty",
            executor_kind=ExecutorKind.EXTERNAL_SERVICE,
            handler="breaker_duty.evaluator.BreakerDutyEvaluator",
            requires_system=False,
            required_params=(),
            agent_key=None,
            feature_flag="breaker_duty",
            benchmark_status="VERIFIED_CANONICAL",
            standards_scope="IEC 62271-100 Circuit Breaker Duty",
            validation_evidence="Breaker duty test suite (tests/test_breaker_duty.py)",
            production_supported=False,
            risk_class="high",
            authorization_policy="engineer",
            version="0.1.0",
            lifecycle_status=LifecycleStatus.PILOT,
            description="Circuit breaker interrupting rating and stress evaluation per IEC 62271-100 (pilot-gated via FEATURE_FLAG_BREAKER_DUTY).",
        )
    )

    # 4. Specialist Non-Study Canonical Agents (8)
    registry.register(
        CapabilityDefinition(
            capability_id="etap_execution",
            study_type=None,
            executor_kind=ExecutorKind.ETAP,
            handler="agents.orchestrator.ETAPExecutionAgent",
            requires_system=True,
            required_params=(),
            required_system_data=("buses",),
            agent_key="etap_execution",
            benchmark_status="VERIFIED_CANONICAL",
            standards_scope="ETAP Windows COM API Automation Interface",
            validation_evidence="ETAP COM provider integration test suite with fail-closed safety",
            production_supported=True,
            risk_class="high",
            authorization_policy="lead_engineer",
            approval_policy="maker_checker",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="ETAP Windows COM automation provider interface for multi-study execution.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="validation",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="agents.orchestrator.ValidationAgent",
            requires_system=False,
            required_params=(),
            agent_key="validation",
            benchmark_status="VERIFIED_CANONICAL",
            standards_scope="Multi-Agent Assertion Validation Ruleset",
            validation_evidence="ValidationAgent assertion rule verification test suite",
            production_supported=True,
            risk_class="low",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Multi-agent result cross-checking and engineering assertion validation.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="report",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="agents.orchestrator.ReportGenerationAgent",
            requires_system=False,
            required_params=(),
            agent_key="report",
            benchmark_status="VERIFIED_CANONICAL",
            standards_scope="ISO/IEC 25010 Engineering Report Compilation",
            validation_evidence="Report generation test suite (PDF, DOCX, XLSX)",
            production_supported=True,
            risk_class="low",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Automated engineering report compilation (PDF, DOCX, XLSX).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="anomaly",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="agents.anomaly_agent.AnomalyAgent",
            requires_system=False,
            required_params=(),
            agent_key="anomaly",
            benchmark_status="NONE",
            standards_scope="Operational Anomaly Detection",
            validation_evidence="Anomaly agent unit tests",
            production_supported=False,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.INTERNAL,
            description="Context-bound operational anomaly detection (M4.4 non-study agent).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="predictive",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="agents.predictive_agent.PredictiveAgent",
            requires_system=False,
            required_params=(),
            agent_key="predictive",
            benchmark_status="NONE",
            standards_scope="Predictive Maintenance Assessment",
            validation_evidence="Predictive agent unit tests",
            production_supported=False,
            risk_class="medium",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.INTERNAL,
            description="Context-bound predictive maintenance assessment (M4.4 non-study agent).",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="weather",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="agents.weather_agent.WeatherAgent",
            requires_system=False,
            required_params=(),
            agent_key="weather",
            benchmark_status="PENDING",
            standards_scope="Meteorological Data Integration",
            validation_evidence="Weather tool unit tests",
            production_supported=False,
            risk_class="low",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PILOT,
            description="Meteorological data integration for renewables and thermal rating analysis.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="goal_planner",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="agents.goal_planner_agent.GoalPlannerAgent",
            requires_system=False,
            required_params=(),
            agent_key="goal_planner",
            benchmark_status="VERIFIED_CANONICAL",
            standards_scope="Structured JSON Engineering Goal Planning",
            validation_evidence="Goal planner task decomposition test suite",
            production_supported=True,
            risk_class="low",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Structured engineering goal decomposition and task planning.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="code_guard",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="agents.code_guard_agent.CodeGuardAgent",
            requires_system=False,
            required_params=(),
            agent_key="code_guard",
            benchmark_status="VERIFIED_CANONICAL",
            standards_scope="AST & Static Security Guardrail Validation",
            validation_evidence="Code guard security verification test suite",
            production_supported=True,
            risk_class="high",
            authorization_policy="admin",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Code guardrail verification and AST security validation.",
        )
    )

    # 4. Native CAD & 3D Electrical BIM Export Capabilities
    registry.register(
        CapabilityDefinition(
            capability_id="CAD_SLD_DXF_EXPORT",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="cad_bim.agents.cad_drafting_agent.CadDraftingAgent",
            requires_system=False,
            required_params=(),
            agent_key=None,
            benchmark_status="VERIFIED_CANONICAL",
            standards_scope="IEEE 3002.2-2018 / IEC 60909 / AutoCAD DXF R2018",
            validation_evidence="ezdxf drawing integrity audit, Title Block study_run_id binding",
            reference_cases=("cad_bim_sld_feeder_case",),
            production_supported=True,
            risk_class="low",
            authorization_policy="engineer",
            version="1.1.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="Authoritative Single-Line Diagram DXF export with verified Title Block.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="BIM_REVIT_EXPORT",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="cad_bim.revit.bim_sync_service.BimSyncService",
            requires_system=False,
            required_params=(),
            agent_key=None,
            benchmark_status="VERIFIED_CANONICAL",
            standards_scope="IEC 60364-5-52:2009 / IEC 61386",
            validation_evidence="conduit sizing calculations, grouping derating factors, M-1 idempotency",
            reference_cases=("cad_bim_conduit_sizing_case",),
            production_supported=True,
            risk_class="low",
            authorization_policy="engineer",
            version="1.1.0",
            lifecycle_status=LifecycleStatus.PRODUCTION,
            description="3D Electrical BIM spatial synthesis with automated IEC 60364 conduit sizing.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="AUTOCAD_DRAWING",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="cad_bim.agents.cad_drafting_agent.CadDraftingAgent",
            requires_system=False,
            required_params=(),
            agent_key=None,
            benchmark_status="PILOT_CANONICAL",
            standards_scope="IEC 60617 / ANSI Y32.2 / AutoCAD COM Named Pipe",
            validation_evidence="Stage 1-3 AutoCAD 2021 live COM verification + reconciliation",
            reference_cases=("cad_bim_sld_feeder_case",),
            production_supported=False,
            risk_class="medium",
            authorization_policy="engineer",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PILOT,
            description="Interactive AutoCAD desktop drawing, panel/cable schedule, and DWG export bridge.",
        )
    )
    registry.register(
        CapabilityDefinition(
            capability_id="REVIT_SYNC",
            study_type=None,
            executor_kind=ExecutorKind.AGENT,
            handler="cad_bim.agents.cad_drafting_agent.CadDraftingAgent",
            requires_system=False,
            required_params=(),
            agent_key=None,
            benchmark_status="PILOT_CANONICAL",
            standards_scope="IEC 60364-5-52 / Revit 69-Category Electrical Mapping",
            validation_evidence="Stage 4-7 Revit Pipe Bridge, 69-category mapper, and M-1 idempotent sync",
            reference_cases=("cad_bim_conduit_sizing_case",),
            production_supported=False,
            risk_class="medium",
            authorization_policy="engineer",
            version="1.0.0",
            lifecycle_status=LifecycleStatus.PILOT,
            description="Revit BIM synchronization, 69-category electrical mapping, and conduit layout.",
        )
    )


# Singleton Registry Instance
_DEFAULT_REGISTRY: CapabilityRegistry | None = None


def get_capability_registry() -> CapabilityRegistry:
    """Return the global singleton canonical capability registry."""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        reg = CapabilityRegistry()
        _populate_canonical_registry(reg)
        _DEFAULT_REGISTRY = reg
    return _DEFAULT_REGISTRY


def reset_capability_registry() -> CapabilityRegistry:
    """Reset the global singleton canonical capability registry to its default pristine state.

    Enforces test isolation and prevents test pollution from transient registrations.
    """
    global _DEFAULT_REGISTRY
    reg = CapabilityRegistry()
    _populate_canonical_registry(reg)
    _DEFAULT_REGISTRY = reg
    return _DEFAULT_REGISTRY


def get_capability_definition(capability_id: str) -> CapabilityDefinition:
    """Convenience helper to lookup a capability definition from the canonical registry."""
    return get_capability_registry().get_capability_definition(capability_id)
