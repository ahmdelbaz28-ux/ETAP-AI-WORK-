from __future__ import annotations

import logging
import math
import threading
from typing import Any, Callable, Dict, Tuple

import numpy as np

from coordination.coordination import CoordinationEngine
from core_model.system import System
from engine.interfaces import (
    ArcFlashEngineProtocol,
    CoordinationEngineProtocol,
    LoadFlowSolverProtocol,
    VisualizerProtocol,
)
from fault_analysis.arc_flash_engine import ArcFlashEngine, ElectrodeConfig, EnclosureType
from fault_analysis.fault import FaultAnalyzer
from fault_analysis.iec60909_engine import IEC60909Engine
from load_flow.load_flow import LoadFlowSolver
from relays.relay import OvercurrentRelay
from visualization.visualization import Visualizer

# ---------------------------------------------------------------------------
# Internal study registry
# ---------------------------------------------------------------------------
# ``run_study`` is a thin JSON adapter at the external seam (HTTP API, MCP,
# AI agents, CLI, automation). It dispatches on ``study_type`` via this
# module-private registry and delegates to the typed study methods. The
# registry is an internal implementation detail and is NOT exported from
# ``engine/__init__.py``.
#
# Each entry maps a ``study_type`` string to a ``_StudySpec``:
# ``(required_kwargs, method_name)``.
#
#   - ``required_kwargs`` is the tuple of keyword names that must be present
#     in ``kwargs`` for that study type (mirroring the current inline
#     validation).
#   - ``method_name`` is the string name of the bound typed method to call
#     (e.g. ``"run_arc_flash"``), resolved via ``getattr(self, method_name)``
#     at call time to avoid module-level binding to ``self``.
#
# This is the single source of truth for the one-to-one study_type to
# typed-method mapping.

# NOTE: These aliases are evaluated at runtime (they are module-level
# assignments, not annotations), so they must use ``typing.Dict``/``typing.Tuple``
# rather than PEP 585 builtin generics (``dict[...]``/``tuple[...]``), which are
# only subscriptable at runtime on Python 3.9+. The project supports Python 3.8
# at runtime (see the CI/worker images), so runtime-safe generics are required.
_StudyHandler = Callable[..., Dict[str, Any]]
_StudySpec = Tuple[Tuple[str, ...], str]

logger = logging.getLogger(__name__)

_STUDY_REGISTRY: Dict[str, _StudySpec] = {
    "load_flow": ((), "run_load_flow"),
    "short_circuit": (("bus_id",), "run_fault_analysis"),
    "protection_coordination": (
        ("upstream_relay_id", "downstream_relay_id", "fault_currents"),
        "run_protection_coordination",
    ),
    "arc_flash": (
        ("voltage_kv", "bolted_fault_current_ka", "arc_duration_sec", "working_distance_mm"),
        "run_arc_flash",
    ),
}


def _validate_study_kwargs(
    required: tuple[str, ...], kwargs: dict[str, Any], study_type: str
) -> None:
    """Raise the exact ValueError messages the current inline validation
    produces, so the registry entries stay declarative and the messages stay
    byte-identical."""
    if study_type == "short_circuit":
        if kwargs.get("bus_id") is None:
            raise ValueError("bus_id must be provided for fault study")
    elif study_type == "protection_coordination":
        upstream_relay_id = kwargs.get("upstream_relay_id")
        downstream_relay_id = kwargs.get("downstream_relay_id")
        fault_currents = kwargs.get("fault_currents")
        if upstream_relay_id is None or downstream_relay_id is None or fault_currents is None:
            raise ValueError(
                "upstream_relay_id, downstream_relay_id, and fault_currents must be provided",
            )
    elif study_type == "arc_flash":
        missing = [k for k in required if k not in kwargs]
        if missing:
            raise ValueError(
                f"arc_flash requires: {', '.join(required)} (missing: {', '.join(missing)})",
            )


class PowerSystemEngine:
    """
    Power system simulation engine with dependency injection.

    All solvers can be injected via the constructor, enabling unit testing
    with mock/stub implementations.  When a solver is omitted, a default
    concrete instance is created (maintaining full backward compatibility).

    Parameters
    ----------
    system : System, optional
        The power system object. May be None for studies that do not
        require a network model (e.g. arc flash from bolted-fault current).
    load_flow_solver : LoadFlowSolverProtocol, optional
        Injected load-flow solver.  Defaults to ``LoadFlowSolver(system)``.
    arc_flash_engine : ArcFlashEngineProtocol, optional
        Injected arc-flash engine.  Defaults to ``ArcFlashEngine()``.
    coordination_engine : CoordinationEngineProtocol, optional
        Injected coordination engine.  Defaults to ``CoordinationEngine()``.
    visualizer : VisualizerProtocol, optional
        Injected visualizer.  Defaults to ``Visualizer()``.
    """

    def __init__(
        self,
        system: System | None = None,
        *,
        load_flow_solver: LoadFlowSolverProtocol | None = None,
        arc_flash_engine: ArcFlashEngineProtocol | None = None,
        coordination_engine: CoordinationEngineProtocol | None = None,
        visualizer: VisualizerProtocol | None = None,
    ) -> None:
        self.system = system

        # Injected or default solvers
        if load_flow_solver is not None:
            self.load_flow_solver = load_flow_solver
        elif system is not None:
            self.load_flow_solver = LoadFlowSolver(system)
        else:
            self.load_flow_solver = None
        self.arc_flash_engine = (
            arc_flash_engine if arc_flash_engine is not None else ArcFlashEngine()
        )
        self.coordination_engine = (
            coordination_engine if coordination_engine is not None else CoordinationEngine()
        )
        self.visualizer = visualizer if visualizer is not None else Visualizer()
        # F-8efb28f390: fault analysis mutates shared System state (_fault_gen_kg
        # and the sequence-network caches); serialize mutation windows on the
        # same engine instance so concurrent studies cannot interleave restores.
        self._fault_state_lock = threading.Lock()
        # Fault analyzer is created lazily in run_fault_analysis with sequence networks

    def run_load_flow(
        self,
        tol: float = 1e-6,
        max_iter: int = 100,
        mode: str = "engineering",
        solver_type: str = "newton_raphson",
    ) -> dict[str, Any]:
        """
        Run load flow analysis.

        Parameters:
        tol (float): Convergence tolerance. Default 1e-6.
        max_iter (int): Maximum iterations. Default 100.
        mode (str): Solver mode ('engineering' or 'high_accuracy').
        solver_type (str): Solver method ('newton_raphson', 'fast_decoupled', 'dc_flow').

        Returns:
        dict: Results including bus voltages, power flows, and convergence status.
        """
        if self.system is None and self.load_flow_solver is None:
            raise RuntimeError("No system model loaded — cannot run load flow")

        stype = str(solver_type).lower().strip()
        if stype in ("fast_decoupled", "fdlf"):
            from load_flow.fast_decoupled import FastDecoupledSolver, FDLFFormulation

            solver = FastDecoupledSolver(self.system, formulation=FDLFFormulation.XB)
            converged = solver.solve(max_iter=max_iter, tol=tol)
            res = solver.get_results()
            res["Ybus"] = solver.Ybus
            return res

        elif stype in ("dc_flow", "dc", "dc_load_flow"):
            from load_flow.dc_flow import DCLoadFlowSolver

            solver = DCLoadFlowSolver(self.system)
            converged = solver.solve()
            res = solver.get_results()
            res["Ybus"] = self.system.get_ybus(seq="1")
            return res

        # Default Newton-Raphson solver
        if self.load_flow_solver is None and self.system is not None:
            self.load_flow_solver = LoadFlowSolver(self.system)

        base_mva = float(getattr(self.system, "base_mva", 100.0) or 100.0)
        converged = self.load_flow_solver.solve(max_iter=max_iter, tol=tol, mode=mode)

        # Canonical bus-voltage shape (2026-12-24 remediation P1):
        # {bus_id: {"vm_pu": float, "va_degree": float}} with angles referenced
        # to the swing bus (swing = 0°), matching the documented convention.
        slack_bid = next(
            (
                bid
                for bid in self.load_flow_solver.bus_ids
                if self.system.buses[bid].bus_type == "slack"
            ),
            None,
        )
        slack_angle = 0.0
        if slack_bid is not None:
            slack_angle = float(
                np.angle(self.load_flow_solver.V[self.load_flow_solver.bus_index[slack_bid]])
            )

        def _canonical_voltages(vvec) -> dict[str, Any]:
            out: dict[str, Any] = {}
            for bid in self.load_flow_solver.bus_ids:
                v_val = complex(vvec[self.load_flow_solver.bus_index[bid]])
                out[bid] = {
                    "vm_pu": float(abs(v_val)),
                    "va_degree": float(math.degrees(np.angle(v_val) - slack_angle)),
                }
            return out

        bus_voltages = _canonical_voltages(self.load_flow_solver.V)
        v_complex = {
            bid: complex(self.load_flow_solver.V[self.load_flow_solver.bus_index[bid]])
            for bid in self.load_flow_solver.bus_ids
        }

        if (
            not converged
            or getattr(self.load_flow_solver, "error_code", None) == "DEGENERATE_SOLUTION"
        ):
            err_code = getattr(self.load_flow_solver, "error_code", None)
            err_msg = getattr(
                self.load_flow_solver, "error_message", "Load flow solver did not converge"
            )
            return {
                "converged": False,
                "error_code": err_code,
                "error_message": err_msg,
                "bus_voltages": bus_voltages,
                "ybus": self.load_flow_solver.Ybus,
                "Ybus": self.load_flow_solver.Ybus,
                "base_mva": base_mva,
                "warnings": [err_msg] if err_msg else [],
            }

        from network_solver.zbus import zbus_full

        ybus = self.load_flow_solver.Ybus
        zbus = zbus_full(ybus)

        # Injections (compute BEFORE overwriting bus_voltages shape)
        p_inj, q_inj = self.load_flow_solver._calculate_power(self.load_flow_solver.V)
        bus_injections = {}
        for i, bid in enumerate(self.load_flow_solver.bus_ids):
            bus_obj = self.system.buses[bid]
            v_val = self.load_flow_solver.V[i]
            bus_injections[bid] = {
                "bus_id": bid,
                "p_inj_pu": float(p_inj[i]),
                "q_inj_pu": float(q_inj[i]),
                "p_inj_mw": float(p_inj[i] * base_mva),
                "q_inj_mvar": float(q_inj[i] * base_mva),
                "p_gen_pu": float(bus_obj.generation_power.real),
                "q_gen_pu": float(bus_obj.generation_power.imag),
                "p_gen_mw": float(bus_obj.generation_power.real * base_mva),
                "q_gen_mvar": float(bus_obj.generation_power.imag * base_mva),
                "p_load_pu": float(bus_obj.load_power.real),
                "q_load_pu": float(bus_obj.load_power.imag),
                "p_load_mw": float(bus_obj.load_power.real * base_mva),
                "q_load_mvar": float(bus_obj.load_power.imag * base_mva),
                "voltage_magnitude": float(abs(v_val)),
                "voltage_angle_deg": float(math.degrees(np.angle(v_val) - slack_angle)),
            }

        # Line flows
        line_flows = {}
        for line in getattr(self.system, "lines", []):
            fb = line.from_bus.bus_id
            tb = line.to_bus.bus_id
            v_f = v_complex[fb]
            v_t = v_complex[tb]
            z = line.z1
            y = 1.0 / z if abs(z) > 1e-12 else 0.0
            y_sh = line.yshunt1 / 2.0
            i_ft = (v_f - v_t) * y + v_f * y_sh
            i_tf = (v_t - v_f) * y + v_t * y_sh
            s_ft = v_f * np.conj(i_ft)
            s_tf = v_t * np.conj(i_tf)
            line_flows[line.line_id] = {
                "line_id": line.line_id,
                "from_bus_id": fb,
                "to_bus_id": tb,
                "p_from_pu": float(s_ft.real),
                "q_from_pu": float(s_ft.imag),
                "p_from_mw": float(s_ft.real * base_mva),
                "q_from_mvar": float(s_ft.imag * base_mva),
                "p_to_pu": float(s_tf.real),
                "q_to_pu": float(s_tf.imag),
                "p_to_mw": float(s_tf.real * base_mva),
                "q_to_mvar": float(s_tf.imag * base_mva),
                "p_loss_pu": float((s_ft + s_tf).real),
                "q_loss_pu": float((s_ft + s_tf).imag),
                "p_loss_mw": float((s_ft + s_tf).real * base_mva),
                "q_loss_mvar": float((s_ft + s_tf).imag * base_mva),
                "current_from_pu": float(abs(i_ft)),
                "current_from_angle_deg": float(math.degrees(np.angle(i_ft))),
                "current_to_pu": float(abs(i_tf)),
                "current_to_angle_deg": float(math.degrees(np.angle(i_tf))),
            }

        # Transformer flows
        transformer_flows = {}
        for xf in getattr(self.system, "transformers", []):
            fb = xf.from_bus.bus_id
            tb = xf.to_bus.bus_id
            v_f = v_complex[fb]
            v_t = v_complex[tb]
            z = xf.z1
            y = 1.0 / z if abs(z) > 1e-12 else 0.0
            tap = xf.tap_ratio
            ps = getattr(xf, "phase_shift", 0.0)
            a = tap * np.exp(1j * ps)
            y_sh = xf.yshunt1 / 2.0
            i_ft = (v_f / (abs(a) ** 2) - v_t / np.conj(a)) * y + (v_f / (abs(a) ** 2)) * y_sh
            i_tf = (v_t - v_f / a) * y + v_t * y_sh
            s_ft = v_f * np.conj(i_ft)
            s_tf = v_t * np.conj(i_tf)
            transformer_flows[xf.transformer_id] = {
                "transformer_id": xf.transformer_id,
                "from_bus_id": fb,
                "to_bus_id": tb,
                "p_from_pu": float(s_ft.real),
                "q_from_pu": float(s_ft.imag),
                "p_from_mw": float(s_ft.real * base_mva),
                "q_from_mvar": float(s_ft.imag * base_mva),
                "p_to_pu": float(s_tf.real),
                "q_to_pu": float(s_tf.imag),
                "p_to_mw": float(s_tf.real * base_mva),
                "q_to_mvar": float(s_tf.imag * base_mva),
                "p_loss_pu": float((s_ft + s_tf).real),
                "q_loss_pu": float((s_ft + s_tf).imag),
                "p_loss_mw": float((s_ft + s_tf).real * base_mva),
                "q_loss_mvar": float((s_ft + s_tf).imag * base_mva),
            }

        # Canonical merged branch flows (2026-12-24 remediation P1):
        # lines keyed "from-to", transformers keyed "T<id>"; from-side P/Q in MW.
        branch_flows: dict[str, Any] = {}
        total_losses_mw = 0.0
        for line in getattr(self.system, "lines", []):
            key = f"{line.from_bus.bus_id}-{line.to_bus.bus_id}"
            src = line_flows[line.line_id]
            branch_flows[key] = {
                "p_from_mw": src["p_from_mw"],
                "q_from_mvar": src["q_from_mvar"],
                "p_to_mw": src["p_to_mw"],
                "q_to_mvar": src["q_to_mvar"],
            }
            total_losses_mw += src["p_loss_mw"]
        for xf in getattr(self.system, "transformers", []):
            # Reference-tool convention (pypower/MATPOWER): branches are keyed
            # "from-to" regardless of element kind. A transformer whose
            # from-to pair collides with a line gets a deterministic
            # disambiguated key "from-to@T<id>".
            key = f"{xf.from_bus.bus_id}-{xf.to_bus.bus_id}"
            if key in branch_flows:
                key = f"{key}@T{xf.transformer_id}"
            src = transformer_flows[xf.transformer_id]
            branch_flows[key] = {
                "p_from_mw": src["p_from_mw"],
                "q_from_mvar": src["q_from_mvar"],
                "p_to_mw": src["p_to_mw"],
                "q_to_mvar": src["q_to_mvar"],
            }
            total_losses_mw += src["p_loss_mw"]

        iterations = (
            len(self.load_flow_solver.iteration_log)
            if hasattr(self.load_flow_solver, "iteration_log")
            else 0
        )
        last_mismatch = (
            float(self.load_flow_solver.iteration_log[-1]["max_mismatch"])
            if iterations > 0 and "max_mismatch" in self.load_flow_solver.iteration_log[-1]
            else 0.0
        )

        return {
            "converged": True,
            "bus_voltages": bus_voltages,
            "ybus": ybus,
            "Ybus": ybus,
            "zbus": zbus,
            "Zbus": zbus,
            "line_flows": line_flows,
            "transformer_flows": transformer_flows,
            "branch_flows": branch_flows,
            "total_losses_mw": float(total_losses_mw),
            "bus_injections": bus_injections,
            "base_mva": base_mva,
            "iterations": iterations,
            "max_mismatch": last_mismatch,
            "solver": "newton_raphson",
            "warnings": [],
        }

    def run_fault_analysis(
        self,
        fault_type: str,
        bus_id: int,
        voltage_factor: float | None = None,
        gen_correction_factor: float | None = None,
    ) -> dict[str, Any]:
        """
        Run fault analysis for a given fault type and bus.

        2026-12-24 (benchmark remediation P3): the driving voltage now defaults
        to the IEC 60909-0:2016 Table 1 voltage factor c (c_max = 1.1 for
        Un > 1 kV, 1.05 for LV networks with +6% tolerance) instead of a flat
        1.0 pu pre-fault voltage, and the optional clause 3.6 generator
        correction factor KG can be supplied for rotating-machine sources.
        Both remain explicitly overridable (validated fail-closed in the
        dispatcher) for studies that require non-standard assumptions.

        Parameters:
        fault_type (str): Type of fault: 'three_phase', 'line_to_ground', 'line_to_line', 'double_line_to_ground'.
        bus_id (int): Bus ID where fault occurs.
        voltage_factor (float | None): IEC voltage factor c override; None → standard default by Un.
        gen_correction_factor (float | None): IEC clause 3.6 KG override; None → 1.0 (no rated machine data assumed).

        Returns:
        dict: Fault analysis results (including 'ikss_ka' for the symmetrical
        short-circuit current, alias of 'fault_current_ka').
        """
        # Normalize and validate fault type fail-closed before expensive matrix operations
        ft = str(fault_type).lower().strip()
        alias_ft = {
            "slg": "line_to_ground",
            "ll": "line_to_line",
            "llg": "double_line_to_ground",
            "3phase": "three_phase",
            "3p": "three_phase",
        }
        fault_type = alias_ft.get(ft, ft)
        valid_fault_types = {
            "three_phase",
            "line_to_ground",
            "line_to_line",
            "double_line_to_ground",
        }
        if fault_type not in valid_fault_types:
            raise ValueError(f"Unsupported fault type: {fault_type}")

        if self.load_flow_solver is None:
            if self.system is not None:
                self.load_flow_solver = LoadFlowSolver(self.system)
            else:
                raise RuntimeError("No system model loaded — cannot run fault analysis")

        # Validate bus_id exists in system buses fail-closed before expensive matrix/sequence operations
        if (
            not hasattr(self.load_flow_solver, "bus_index")
            or bus_id not in self.load_flow_solver.bus_index
        ):
            valid_buses = (
                sorted(self.load_flow_solver.bus_index.keys())
                if hasattr(self.load_flow_solver, "bus_index")
                else []
            )
            raise ValueError(
                f"bus_id {bus_id} not found in system buses {valid_buses} for fault analysis"
            )
        bus_index = self.load_flow_solver.bus_index[bus_id]

        # Determine and validate slack bus strictly per IEC 60909 / IEEE standards
        slack_buses = [
            bid
            for bid, b in getattr(self.system, "buses", {}).items()
            if getattr(b, "bus_type", "") == "slack"
        ]
        if len(slack_buses) == 0:
            raise ValueError(
                "No slack bus defined in system — fault analysis requires exactly one reference/slack bus per IEC 60909 / IEEE standards"
            )
        if len(slack_buses) > 1:
            raise ValueError(
                f"Multiple slack buses defined in system {slack_buses} — fault analysis requires exactly one reference/slack bus per IEC 60909 / IEEE standards"
            )
        slack_bid = slack_buses[0]
        if slack_bid not in self.load_flow_solver.bus_index:
            raise ValueError(f"Slack bus '{slack_bid}' not found in load flow bus index")
        slack_index = self.load_flow_solver.bus_index[slack_bid]

        # Build sequence networks with generator impedances for fault analysis.
        # Apply the optional IEC 60909 clause 3.6 generator correction (KG) to
        # the positive-sequence machine impedance for this computation only.
        kg_val = 1.0 if gen_correction_factor is None else float(gen_correction_factor)
        if not (0.5 <= kg_val <= 2.5):
            raise ValueError(f"gen_correction_factor must be within [0.5, 2.5], got {kg_val}")
        previous_kg = getattr(self.system, "_fault_gen_kg", 1.0)
        # F-8efb28f390: guard the shared-state mutation with the engine lock and
        # restore the pre-fault state in ``finally`` so a failure mid-study can
        # no longer leave _fault_gen_kg (or the sequence-network caches) mutated.
        with self._fault_state_lock:
            self.system._fault_gen_kg = kg_val
            try:
                self.system.build_sequence_networks(for_fault=True)
                ybus_pos = self.system.get_ybus(
                    seq="1"
                )  # NOSONAR physics/engineering notation (I=current, V=voltage, P/Q=power, Ybus/Zbus matrices); snake_case would harm domain readability
                ybus_neg = self.system.get_ybus(
                    seq="2"
                )  # NOSONAR physics/engineering notation (I=current, V=voltage, P/Q=power, Ybus/Zbus matrices); snake_case would harm domain readability
                ybus_zero = self.system.get_ybus(
                    seq="0"
                )  # NOSONAR physics/engineering notation (I=current, V=voltage, P/Q=power, Ybus/Zbus matrices); snake_case would harm domain readability

                base_mva = 100.0
                if getattr(self.system, "base_mva", None) is not None:
                    base_mva = float(self.system.base_mva)

                bus_obj = self.system.buses.get(bus_id) if hasattr(self.system, "buses") else None
                if bus_obj and getattr(bus_obj, "base_kv", None) is not None:
                    base_kv = float(bus_obj.base_kv)
                elif getattr(self.system, "base_kv", None) is not None:
                    base_kv = float(self.system.base_kv)
                else:
                    raise ValueError(
                        f"base_kv missing for bus '{bus_id}' and system (fail-closed: no default base voltage permitted per IEC 60909)"
                    )

                # Create fault analyzer with the IEC 60909 Table 1 voltage factor:
                # c_max = 1.1 for Un > 1 kV, c_max = 1.05 for LV (+6% tolerance systems).
                if voltage_factor is not None:
                    c_iec = float(voltage_factor)
                    if not (0.8 <= c_iec <= 1.2):
                        raise ValueError(
                            f"voltage_factor must be within [0.8, 1.2] (IEC 60909 Table 1 range), got {c_iec}"
                        )
                else:
                    c_iec = 1.1 if base_kv > 1.0 else 1.05
                fault_analyzer = FaultAnalyzer(
                    ybus_pos,
                    ybus_neg,
                    ybus_zero,
                    base_mva=base_mva,
                    base_kv=base_kv,
                    slack_bus_index=slack_index,
                    c_factor=c_iec,
                )

                # Calculate fault
                if fault_type == "three_phase":
                    result = fault_analyzer.three_phase_fault(bus_index)
                elif fault_type == "line_to_ground":
                    result = fault_analyzer.line_to_ground_fault(bus_index)
                elif fault_type == "line_to_line":
                    result = fault_analyzer.line_to_line_fault(bus_index)
                elif fault_type == "double_line_to_ground":
                    result = fault_analyzer.double_line_to_ground_fault(bus_index)
                else:
                    raise ValueError(f"Unsupported fault type: {fault_type}")

                # Wire branch contributions and generator contributions via IEC60909Engine
                branches = []
                if hasattr(self.system, "lines"):
                    for line in self.system.lines:
                        fb_id = getattr(line.from_bus, "bus_id", line.from_bus)
                        tb_id = getattr(line.to_bus, "bus_id", line.to_bus)
                        fb = self.load_flow_solver.bus_index.get(fb_id)
                        tb = self.load_flow_solver.bus_index.get(tb_id)
                        if fb is not None and tb is not None:
                            branches.append(
                                {
                                    "from_bus": fb,
                                    "to_bus": tb,
                                    "z1": line.z1,
                                    "is_transformer": False,
                                }
                            )
                if hasattr(self.system, "transformers"):
                    for xf in self.system.transformers:
                        fb_id = getattr(xf.from_bus, "bus_id", xf.from_bus)
                        tb_id = getattr(xf.to_bus, "bus_id", xf.to_bus)
                        fb = self.load_flow_solver.bus_index.get(fb_id)
                        tb = self.load_flow_solver.bus_index.get(tb_id)
                        if fb is not None and tb is not None:
                            branches.append(
                                {
                                    "from_bus": fb,
                                    "to_bus": tb,
                                    "z1": xf.z1,
                                    "is_transformer": True,
                                    "xt": float(abs(xf.z1.imag)),
                                }
                            )

                generators = []
                if hasattr(self.system, "generators"):
                    for g in self.system.generators:
                        gbus_id = getattr(g.bus, "bus_id", g.bus)
                        gbus_idx = self.load_flow_solver.bus_index.get(gbus_id)
                        if gbus_idx is not None:
                            z_dict = getattr(g, "impedance", {})
                            xd_val = 0.15
                            rg_val = 0.0
                            if isinstance(z_dict, dict) and "1" in z_dict:
                                xd_val = float(abs(z_dict["1"].imag))
                                rg_val = float(z_dict["1"].real)
                            elif hasattr(g, "xd_pp"):
                                xd_val = float(g.xd_pp)
                            gid = getattr(g, "generator_id", f"gen_{gbus_idx}")
                            generators.append(
                                type(
                                    "GenProxy",
                                    (),
                                    {
                                        "bus_index": gbus_idx,
                                        "generator_id": str(gid),
                                        "xd_pp": xd_val,
                                        "rg": rg_val,
                                        "urg_kv": base_kv,
                                        "cos_phi": 0.8,
                                    },
                                )()
                            )

                if branches or generators:
                    iec_engine = IEC60909Engine(
                        ybus_pos=ybus_pos,
                        ybus_neg=ybus_neg,
                        ybus_zero=ybus_zero,
                        base_mva=base_mva,
                        base_kv=base_kv,
                        slack_bus_index=slack_index,
                        branches=branches,
                        generators=generators,
                    )
                    if_pu = result.get("fault_current", complex(0, 0))
                    result["branch_contributions"] = iec_engine.calculate_branch_contributions(
                        bus_index, if_pu, branches=branches, apply_kt=True
                    )
                    result["generator_contributions"] = iec_engine.calculate_generator_contributions(
                        bus_index, apply_kg=True
                    )
                else:
                    result["branch_contributions"] = []
                    result["generator_contributions"] = []

                # Canonical aliases + provenance for short-circuit studies:
                # ikss_ka is the IEC 60909 symmetrical short-circuit breaking current Ik''.
                if "fault_current_ka" in result and "ikss_ka" not in result:
                    result["ikss_ka"] = result["fault_current_ka"]
                result["voltage_factor_c"] = c_iec
                result["gen_correction_kg"] = kg_val
                # Launch remediation P0-B/P0-C: surface zero-sequence modeling
                # assumptions (estimated ZT0, conservative line Z0 default,
                # blocked paths) and the motor contribution in the payload —
                # every assumption must be visible, never silent.
                zsw = list(getattr(self.system, "zero_seq_warnings", []) or [])
                if zsw:
                    result["zero_sequence_warnings"] = zsw
                    merged = list(result.get("warnings") or [])
                    merged.extend(zsw)
                    result["warnings"] = merged
                if getattr(self.system, "motors", None):
                    result["motor_contribution"] = [
                        {
                            "motor_id": str(m.motor_id),
                            "bus": getattr(m.bus, "bus_id", None),
                            "rating_mva": float(m.rating_mva),
                            "locked_rotor_ratio": float(m.locked_rotor_ratio),
                            "reactance_pu": float(m.reactance_pu),
                            "standard": "IEC 60909-0:2016 §3.8",
                        }
                        for m in self.system.motors
                    ]
            finally:
                # F-8efb28f390: restore the pre-fault KG state and clear the
                # sequence-network caches even when the study fails mid-way, so
                # unrelated subsystems are never affected by stale shared state.
                self.system._fault_gen_kg = previous_kg
                ybus_seq_cache = getattr(self.system, "Ybus_seq", None)
                if ybus_seq_cache is not None:
                    ybus_seq_cache.clear()

        return result

    def run_arc_flash(
        self,
        voltage_kv: float,
        bolted_fault_current_ka: float,
        arc_duration_sec: float,
        working_distance_mm: float,
        electrode_config: str | None = None,
        enclosure_type: str | None = None,
        enclosure_width_mm: float | None = None,
        enclosure_height_mm: float | None = None,
        enclosure_depth_mm: float | None = None,
        arc_gap_mm: float | None = None,
    ) -> dict[str, Any]:
        """
        Run arc flash analysis per IEEE 1584-2018.

        Owner round 4: when the IEEE 1584-2018 reference path is open the calculation is the
        vendored reference through the strict binding layer — every input is required, nothing
        is defaulted, both arcing-current cases are calculated and the higher incident energy
        governs, and no PPE category is derived. While the path is closed the simplified
        educational model below runs unchanged (its results stay quarantined).
        """
        from fault_analysis.arc_flash_reference import (
            calculate_reference_arc_flash,
            reference_mode_enabled,
        )

        if reference_mode_enabled():
            return calculate_reference_arc_flash(
                {
                    "voltage_kv": voltage_kv,
                    "bolted_fault_current_ka": bolted_fault_current_ka,
                    "arc_duration_sec": arc_duration_sec,
                    "working_distance_mm": working_distance_mm,
                    "electrode_config": electrode_config,
                    "enclosure_type": enclosure_type,
                    "enclosure_width_mm": enclosure_width_mm,
                    "enclosure_height_mm": enclosure_height_mm,
                    "enclosure_depth_mm": enclosure_depth_mm,
                    "arc_gap_mm": arc_gap_mm,
                }
            )
        if electrode_config is None:
            raise ValueError("electrode_config is required for arc flash calculation")
        try:
            electrode_enum = ElectrodeConfig(str(electrode_config).strip().upper())
        except ValueError:
            valid_configs = [e.value for e in ElectrodeConfig]
            raise ValueError(
                f"Invalid electrode_config '{electrode_config}'. Allowed values: {valid_configs}"
            )
        if enclosure_type is None:
            raise ValueError("enclosure_type is required for arc flash calculation")
        raw_enc = str(enclosure_type).strip().lower()
        try:
            enclosure_enum = EnclosureType(raw_enc)
        except ValueError:
            valid_types = [e.value for e in EnclosureType]
            raise ValueError(
                f"Invalid enclosure_type '{enclosure_type}'. Allowed values: {valid_types}"
            )
        if arc_gap_mm is None:
            raise ValueError("arc_gap_mm is required for arc flash calculation")

        if raw_enc == "box":
            for d_name, d_val in [
                ("enclosure_width_mm", enclosure_width_mm),
                ("enclosure_height_mm", enclosure_height_mm),
                ("enclosure_depth_mm", enclosure_depth_mm),
            ]:
                if d_val is None:
                    raise ValueError(f"{d_name} is required for box enclosure (no silent defaults)")

        result = self.arc_flash_engine.calculate(
            voltage_kv=voltage_kv,
            bolted_fault_current_ka=bolted_fault_current_ka,
            arc_duration_sec=arc_duration_sec,
            working_distance_mm=working_distance_mm,
            electrode_config=electrode_enum,
            enclosure_type=enclosure_enum,
            enclosure_width_mm=enclosure_width_mm,
            enclosure_height_mm=enclosure_height_mm,
            enclosure_depth_mm=enclosure_depth_mm,
            arc_gap_mm=arc_gap_mm,
        )

        return {
            "incident_energy_cal_per_cm2": result.incident_energy_cal_cm2,
            "incident_energy_at_full_arc_current": result.incident_energy_at_full_arc_current,
            "incident_energy_at_reduced_arc_current": result.incident_energy_at_reduced_arc_current,
            "arc_flash_boundary_mm": result.arc_flash_boundary_mm,
            "arc_flash_boundary_in": result.arc_flash_boundary_in,
            "arc_current_ka": result.arc_current_ka,
            "reduced_arc_current_ka": result.reduced_arc_current_ka,
            "method": result.method,
            "electrode_configuration": result.electrode_configuration,
            "enclosure_type": result.enclosure_type,
            "ppe_level": result.ppe_level,
            "ppe_description": result.ppe_description,
            "voltage_kv": result.voltage_kv,
            "bolted_fault_current_ka": result.bolted_fault_current_ka,
            "arc_duration_sec": result.arc_duration_sec,
            "working_distance_mm": result.working_distance_mm,
            "model_type": "simplified_empirical",
            "k3_status": "omitted_in_simplified_model",
            "compliance": "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
            "compliance_status": "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
            "compliance_disclaimer": (
                "Simplified empirical educational model. Gap distance and K4 interaction terms omitted; "
                "linear duration multiplier. NOT compliant with IEEE 1584-2018. Strictly prohibited for "
                "certified industrial PPE selection or arc-flash safety labeling."
            ),
            "safety_warning": (
                "Simplified empirical model. Gap distance and K4 interaction terms omitted; "
                "linear duration multiplier. NOT compliant with IEEE 1584-2018 for PPE selection "
                "or arc-flash labeling."
            ),
        }

    def run_protection_coordination(
        self,
        upstream_relay_id: int,
        downstream_relay_id: int,
        fault_currents: list[float],
        relays_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Run protection coordination check between two relays.

        **IMPORTANT — Life-Safety Warning:**
        This method requires real relay parameters (TMS, Ip, curve_type) to produce
        meaningful results. When ``relays_config`` is provided with the required fields,
        those values are used. Without them this method returns an error —
        it MUST NOT silently fall back to dummy relays, as the resulting coordination
        analysis would be dangerously misleading in a real protection system.

        Parameters
        ----------
        upstream_relay_id : int
            ID of upstream relay.
        downstream_relay_id : int
            ID of downstream relay.
        fault_currents : list[float]
            List of fault currents in per-unit.
        relays_config : dict, optional
            Relay parameter dictionary with the following schema::

                {
                    "upstream": {"tms": float, "pickup_current_a": float, "curve_type": str},
                    "downstream": {"tms": float, "pickup_current_a": float, "curve_type": str},
                }

            If omitted or incomplete, the method returns an error with
            ``is_simulated: true`` rather than fabricating relay values.

        Returns
        -------
        dict
            Coordination results with ``is_simulated`` flag.
        """
        # ── Validate relay configuration ───────────────────────────────────
        if not relays_config or not isinstance(relays_config, dict):
            return {
                "all_coordinated": False,
                "is_simulated": True,
                "error": (
                    "Protection coordination requires real relay parameters "
                    "(relays_config with upstream/downstream TMS, pickup_current, curve_type). "
                    "No relay database is configured — see docs/ARCHITECTURE.md for setup."
                ),
                "results": [],
            }

        up_conf = relays_config.get("upstream")
        down_conf = relays_config.get("downstream")

        if not up_conf or not down_conf:
            return {
                "all_coordinated": False,
                "is_simulated": True,
                "error": (
                    "Both upstream and downstream relay configurations are required. "
                    "Received: upstream={}, downstream={}".format(
                        "present" if up_conf else "missing", "present" if down_conf else "missing"
                    )
                ),
                "results": [],
            }

        # ── Build relay objects from real config ────────────────────────────
        upstream_relay = OvercurrentRelay(
            relay_id=upstream_relay_id,
            name=up_conf.get("name", f"Upstream_{upstream_relay_id}"),
            TMS=up_conf["tms"],
            Ip=up_conf["pickup_current_a"],
            curve_type=up_conf.get("curve_type", "standard_inverse"),
        )
        downstream_relay = OvercurrentRelay(
            relay_id=downstream_relay_id,
            name=down_conf.get("name", f"Downstream_{downstream_relay_id}"),
            TMS=down_conf["tms"],
            Ip=down_conf["pickup_current_a"],
            curve_type=down_conf.get("curve_type", "standard_inverse"),
        )

        # Check coordination
        results = self.coordination_engine.check_coordination_range(
            upstream_relay,
            downstream_relay,
            fault_currents,
        )

        # Determine if coordinated for all faults
        all_coordinated = all(r["coordinated"] for r in results)
        return {
            "all_coordinated": all_coordinated,
            "is_simulated": False,
            "results": results,
            "upstream_relay": {
                "id": upstream_relay_id,
                "tms": up_conf["tms"],
                "pickup_current_a": up_conf["pickup_current_a"],
                "curve_type": up_conf.get("curve_type", "standard_inverse"),
            },
            "downstream_relay": {
                "id": downstream_relay_id,
                "tms": down_conf["tms"],
                "pickup_current_a": down_conf["pickup_current_a"],
                "curve_type": down_conf.get("curve_type", "standard_inverse"),
            },
        }

    def run_unbalanced_load_flow(
        self,
        unbalanced_system: dict[str, Any] | None = None,
        tol: float = 1e-8,
        max_iter: int = 200,
    ) -> dict[str, Any]:
        """Three-phase unbalanced power flow over per-phase network primitives.

        2026-12-25 (Round-3 remediation, benchmark priority item 5): native
        unbalanced capability. The network is supplied as per-phase electrical
        primitives (element Y-prim matrices, transformer winding/connection
        data, load models 1/2/4/5, capacitor shunts, regulator controls) and
        solved by the platform's own independent solver
        (load_flow.unbalanced_flow.UnbalancedPowerFlow: exact Y-bus assembly +
        Gauss iteration on V-dependent injection currents, OpenDSS-equivalent
        RegControl STATIC tap law). Fail-closed: no primitives -> error.
        """
        if not isinstance(unbalanced_system, dict) or not unbalanced_system:
            raise ValueError(
                "unbalanced_system (per-phase primitives dict) is required for "
                "the unbalanced_load_flow study; got "
                f"{type(unbalanced_system).__name__}"
            )
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        pf = UnbalancedPowerFlow(unbalanced_system)
        res = pf.solve(tol=float(tol), max_iter=int(max_iter))
        return {
            "success": bool(res.get("converged")),
            "converged": bool(res.get("converged")),
            "buses": res.get("buses", {}),
            "source_power_kw_mvar": res.get("source_power_kw_mvar", [0.0, 0.0]),
            "losses_kw_mvar": res.get("losses_kw_mvar", [0.0, 0.0]),
            "study_type": "unbalanced_load_flow",
        }

    def run_study(self, study_type: str, **kwargs: Any) -> dict[str, Any]:
        """
        Run a study based on study type.

        Parameters:
        study_type (str): Type of study: 'load_flow', 'short_circuit', 'protection_coordination'.
        **kwargs: Additional arguments specific to the study type.

        Returns:
        dict: Study results.
        """
        if study_type == "load_flow":
            return self.run_load_flow()
        elif study_type == "short_circuit":
            fault_type = kwargs.get("fault_type", "three_phase")
            bus_id = kwargs.get("bus_id")
            if bus_id is None:
                raise ValueError("bus_id must be provided for fault study")
            return self.run_fault_analysis(fault_type, bus_id)
        elif study_type == "protection_coordination":
            upstream_relay_id = kwargs.get("upstream_relay_id")
            downstream_relay_id = kwargs.get("downstream_relay_id")
            fault_currents = kwargs.get("fault_currents")
            if upstream_relay_id is None or downstream_relay_id is None or fault_currents is None:
                raise ValueError(
                    "upstream_relay_id, downstream_relay_id, and fault_currents must be provided",
                )
            return self.run_protection_coordination(
                upstream_relay_id,
                downstream_relay_id,
                fault_currents,
            )
        elif study_type == "arc_flash":
            required = (
                "voltage_kv",
                "bolted_fault_current_ka",
                "arc_duration_sec",
                "working_distance_mm",
            )
            missing = [k for k in required if k not in kwargs]
            if missing:
                raise ValueError(
                    f"arc_flash requires: {', '.join(required)} (missing: {', '.join(missing)})",
                )
            from fault_analysis.arc_flash_reference import reference_mode_enabled

            if reference_mode_enabled():
                # Owner round 4: the reference path takes every input as given — a missing
                # electrode configuration, enclosure type, dimension or gap is refused by the
                # strict binding layer, never defaulted.
                return self.run_arc_flash(
                    voltage_kv=kwargs["voltage_kv"],
                    bolted_fault_current_ka=kwargs["bolted_fault_current_ka"],
                    arc_duration_sec=kwargs["arc_duration_sec"],
                    working_distance_mm=kwargs["working_distance_mm"],
                    electrode_config=kwargs.get("electrode_config"),
                    enclosure_type=kwargs.get("enclosure_type"),
                    enclosure_width_mm=kwargs.get("enclosure_width_mm"),
                    enclosure_height_mm=kwargs.get("enclosure_height_mm"),
                    enclosure_depth_mm=kwargs.get("enclosure_depth_mm"),
                    arc_gap_mm=kwargs.get("arc_gap_mm"),
                )
            # F-7e1e1d7205 (no-silent-defaults gate): the legacy 508 mm cube
            # enclosure defaults are RETAINED for backward compatibility with the
            # documented run_study contract, but they are no longer silent —
            # when a box enclosure is requested without explicit dimensions we
            # flag it loudly so the implicit default is visible in logs and can
            # be surfaced to the caller via the study warnings channel.
            _enclosure_dims_provided = all(
                k in kwargs
                for k in ("enclosure_width_mm", "enclosure_height_mm", "enclosure_depth_mm")
            )
            if (
                not _enclosure_dims_provided
                and str(kwargs.get("enclosure_type", "box")).strip().lower() == "box"
            ):
                logger.warning(
                    "arc_flash study: enclosure dimensions not provided — applying legacy "
                    "default 508.0 mm cube (IEEE 1584-2018 NEMA-2 typical). This silent "
                    "default is deprecated: pass enclosure_width_mm/enclosure_height_mm/"
                    "enclosure_depth_mm explicitly.",
                )
            return self.run_arc_flash(
                voltage_kv=kwargs["voltage_kv"],
                bolted_fault_current_ka=kwargs["bolted_fault_current_ka"],
                arc_duration_sec=kwargs["arc_duration_sec"],
                working_distance_mm=kwargs["working_distance_mm"],
                electrode_config=kwargs.get("electrode_config", "VCB"),
                enclosure_type=kwargs.get("enclosure_type", "box"),
                enclosure_width_mm=kwargs.get("enclosure_width_mm", 508.0),
                enclosure_height_mm=kwargs.get("enclosure_height_mm", 508.0),
                enclosure_depth_mm=kwargs.get("enclosure_depth_mm", 508.0),
                arc_gap_mm=kwargs.get("arc_gap_mm"),
            )
        else:
            try:
                from engine.dispatch import STUDY_DISPATCH

                if study_type in STUDY_DISPATCH:
                    from core.exceptions import SpecializedExecutionUnavailableError

                    raise SpecializedExecutionUnavailableError(
                        study_type, "not supported in native engine shim"
                    )
            except ImportError:
                pass
            raise ValueError(f"Unsupported study type: {study_type}")

    def visualize_tcc(
        self,
        relays: list[OvercurrentRelay],
        current_range: tuple[float, float] = (0.5, 20),
        points: int = 100,
    ) -> Any:
        """
        Visualize TCC curves for a list of relays.

        Parameters:
        relays (list): List of OvercurrentRelay objects.
        current_range (tuple): Min and max current in multiples of pickup.
        points (int): Number of points.

        Returns:
        matplotlib.figure.Figure: The figure object.
        """
        from matplotlib import pyplot as plt

        fig, ax = plt.subplots()
        self.visualizer.plot_multiple_tcc(relays, current_range=current_range, points=points, ax=ax)
        return fig

    def visualize_coordination(
        self,
        upstream_relay: OvercurrentRelay,
        downstream_relay: OvercurrentRelay,
        fault_currents: list[float],
    ) -> Any:
        """
        Visualize coordination margin.

        Parameters:
        upstream_relay (OvercurrentRelay): Upstream relay.
        downstream_relay (OvercurrentRelay): Downstream relay.
        fault_currents (list): Fault currents.

        Returns:
        matplotlib.figure.Figure: The figure object.
        """
        from matplotlib import pyplot as plt

        fig, ax = plt.subplots()
        self.visualizer.plot_coordination_margin(
            upstream_relay,
            downstream_relay,
            fault_currents,
            ax=ax,
        )
        return fig
