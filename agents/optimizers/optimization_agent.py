"""
agents/optimizers/optimization_agent.py — Optimization Specialist Agent for AhmedETAP.

Integrates Particle Swarm Optimization (PSO), multi-objective Pareto exploration,
optimal reactive power and DER placement, and harmonic filter design into the
AhmedETAP multi-agent ecosystem.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

import numpy as np

from agents.orchestrator import (
    AgentResult,
    AgentStatus,
    BaseAgent,
    EngineeringTask,
    StudyType,
)
from coordination.optimizers.pso_coordinator import PSOCoordinationEngine
from engine.optimizers.filter_design_pso import HarmonicFilterOptimizer
from engine.optimizers.multi_objective import MultiObjectivePSO
from engine.optimizers.placement_pso import OptimalPlacementPSO
from load_flow.optimizers.pso_opf import PSOOptimalPowerFlow

logger = logging.getLogger(__name__)


class OptimizationAgent(BaseAgent):
    """Specialist agent delivering swarm and metaheuristic optimizations."""

    prompt_handle = "optimization_agent"

    def __init__(self) -> None:
        super().__init__("OptimizationAgent")
        self.standards = ["IEEE 1547", "IEEE 519", "IEC 60255", "IEEE 3002.7"]

    @property
    def name(self) -> str:
        return self.agent_name

    async def execute(self, task: EngineeringTask) -> AgentResult:
        """Execute an optimization study requested by the orchestrator."""
        study_type = task.parameters.get("optimization_type", "placement")
        logger.info("OptimizationAgent executing study: %s", study_type)

        study_type_enum = getattr(StudyType, "OPTIMIZATION", StudyType.OPTIMAL_POWER_FLOW)
        if task.study_types:
            for st in task.study_types:
                if isinstance(st, StudyType):
                    study_type_enum = st
                    break

        seed = int(task.parameters.get("seed", 42))
        objectives_param = task.parameters.get("objectives")
        use_multi_objective = (
            study_type in ("multi_objective", "pareto", "mopso")
            or (isinstance(objectives_param, (list, tuple)) and len(objectives_param) >= 2)
        )

        try:
            violations: list[str] = []
            if use_multi_objective:
                res = self._run_multi_objective(task.parameters, seed=seed)
                if not res.get("converged", False) or int(res.get("n_points", 0)) <= 0:
                    violations.append("MultiObjectivePSO failed to find non-dominated Pareto solutions")
            elif study_type in ("capacitor_placement", "placement"):
                res = self._run_placement(task.parameters, seed=seed)
                if not res.get("converged", False):
                    violations.append("Capacitor placement optimization failed to converge")
                if res.get("min_voltage_after", 1.0) < 0.90:
                    violations.append(
                        f"Voltage constraint violated: min voltage {res.get('min_voltage_after'):.3f} < 0.90 pu"
                    )
            elif study_type in ("harmonic_filter", "filter_design"):
                res = self._run_filter_design(task.parameters, seed=seed)
                if not res.get("ieee_519_compliant", False) or res.get("thd_v_after_pct", 100.0) > 5.0:
                    violations.append(
                        f"IEEE 519 compliance failed: THD after filter is {res.get('thd_v_after_pct', 0.0):.2f}% (exceeds 5.0% limit)"
                    )
                if not res.get("power_balance_passed", True):
                    violations.append("Harmonic filter power balance failed: active losses exceed allowable limits")
            elif study_type in ("protection_coordination", "pso_coordination"):
                res = self._run_coordination(task.parameters, seed=seed)
                if not res.get("coordinated", False) and not res.get("success", False):
                    violations.append("Relay coordination failed: time margin below selectivity threshold")
            elif study_type in ("ac_opf", "pso_opf"):
                res = self._run_opf(task.parameters, seed=seed)
                if not res.get("success", False):
                    violations.append("AC-OPF constraints violated or failed to converge")
            else:
                err_msg = f"Unsupported optimization type: {study_type}"
                return AgentResult(
                    agent_name=self.name,
                    study_type=study_type_enum,
                    status=AgentStatus.FAILED,
                    data={"error": err_msg},
                    validation_errors=[err_msg],
                )

            res["seed"] = seed
            res["violations"] = violations

            if violations:
                return AgentResult(
                    agent_name=self.name,
                    study_type=study_type_enum,
                    status=AgentStatus.REJECTED,
                    data=res,
                    validation_status=False,
                    validation_errors=violations,
                )

            return AgentResult(
                agent_name=self.name,
                study_type=study_type_enum,
                status=AgentStatus.COMPLETED,
                data=res,
                validation_status=True,
            )
        except Exception as exc:
            logger.exception("OptimizationAgent failed: %s", exc)
            err_msg = str(exc)
            return AgentResult(
                agent_name=self.name,
                study_type=study_type_enum,
                status=AgentStatus.FAILED,
                data={"error": err_msg, "seed": seed, "violations": [err_msg]},
                validation_errors=[err_msg],
            )

    def _run_placement(self, params: Dict[str, Any], seed: int = 42) -> Dict[str, Any]:
        ybus = params.get("ybus")
        bus_ids = params.get("bus_ids", [])
        load_data = params.get("load_data", {})
        cand_buses = params.get("candidate_buses")
        max_q = float(params.get("max_total_q_mvar", 15.0))

        opt = OptimalPlacementPSO(
            ybus=ybus,
            bus_ids=bus_ids,
            load_data=load_data,
            candidate_buses=cand_buses,
            max_total_q_mvar=max_q,
            seed=seed,
        )
        res = opt.optimize_capacitor_placement()
        return {
            "converged": bool(res.converged),
            "optimal_allocations_mvar": res.optimal_allocations,
            "initial_losses_mw": res.initial_losses_mw,
            "optimized_losses_mw": res.optimized_losses_mw,
            "loss_reduction_pct": res.loss_reduction_pct,
            "min_voltage_before": res.min_voltage_before,
            "min_voltage_after": res.min_voltage_after,
            "investment_cost_usd": res.estimated_investment_cost,
        }

    def _run_filter_design(self, params: Dict[str, Any], seed: int = 42) -> Dict[str, Any]:
        v_kv = float(params.get("nominal_voltage_kv", 13.8))
        f0 = float(params.get("frequency_hz", 60.0))
        s_sc = float(params.get("short_circuit_mva", 200.0))
        target_h = int(params.get("target_harmonic", 5))
        harmonics = params.get("harmonic_currents_a", {5: 40.0, 7: 20.0})

        opt = HarmonicFilterOptimizer(
            nominal_voltage_kv=v_kv,
            system_frequency_hz=f0,
            short_circuit_mva=s_sc,
            harmonic_currents_a=harmonics,
            seed=seed,
        )
        res = opt.design_filter_for_harmonic(target_harmonic=target_h)
        return {
            "tuned_harmonic": res.harmonic_order,
            "tuned_frequency_hz": res.tuned_frequency_hz,
            "resistance_ohms": res.resistance_ohms,
            "inductance_mh": res.inductance_mh,
            "capacitance_uf": res.capacitance_uf,
            "thd_v_before_pct": res.thd_v_before_pct,
            "thd_v_after_pct": res.thd_v_after_pct,
            "ieee_519_compliant": res.ieee_519_compliant,
            "filter_cost_usd": res.estimated_filter_cost_usd,
            "q_reactive_kvar": res.q_reactive_kvar,
            "p_loss_kw": res.p_loss_kw,
            "power_balance_passed": res.power_balance_passed,
        }

    def _run_coordination(self, params: Dict[str, Any], seed: int = 42) -> Dict[str, Any]:
        r_up = params.get("upstream_relay")
        r_down = params.get("downstream_relay")
        faults = params.get("fault_currents", [5.0, 10.0])
        margin = float(params.get("target_margin", 0.2))

        opt = PSOCoordinationEngine(seed=seed)
        return opt.optimize_coordination_2d(r_up, r_down, faults, target_margin=margin)

    def _run_opf(self, params: Dict[str, Any], seed: int = 42) -> Dict[str, Any]:
        ybus = params.get("ybus")
        bus_ids = params.get("bus_ids")
        costs = params.get("generator_costs")
        gen_buses = params.get("gen_buses")
        load_data = params.get("load_data")

        opt = PSOOptimalPowerFlow(ybus, bus_ids, costs, gen_buses, load_data, seed=seed)
        res = opt.solve()
        return {
            "total_cost_usd": res.objective_value,
            "total_generation_mw": res.total_generation,
            "total_losses_mw": res.total_losses,
            "generator_dispatch": {g: str(v) for g, v in res.generator_dispatch.items()},
            "success": res.success,
        }

    def _run_multi_objective(self, params: Dict[str, Any], seed: int = 42) -> Dict[str, Any]:
        """Run MultiObjectivePSO Pareto exploration without fabricating system parameters."""
        raw_objs = params.get("objectives")
        objective_names = (
            [str(o) for o in raw_objs]
            if isinstance(raw_objs, (list, tuple)) and len(raw_objs) >= 2
            else ["losses_mw", "investment_cost_usd"]
        )
        archive_size = int(params.get("archive_size", 30))
        swarm_size = int(params.get("swarm_size", 24))
        max_iter = int(params.get("max_iter", 25))

        vector_fn = params.get("vector_fitness_fn")
        lb = params.get("lower_bounds", params.get("lb"))
        ub = params.get("upper_bounds", params.get("ub"))

        if callable(vector_fn) and lb is not None and ub is not None:
            mopso = MultiObjectivePSO(
                n_objectives=len(objective_names),
                objective_names=objective_names,
                archive_size=archive_size,
                swarm_size=swarm_size,
                max_iter=max_iter,
                seed=seed,
            )
            pareto_res = mopso.optimize(vector_fn, lb, ub)
        else:
            ybus = params.get("ybus")
            bus_ids = params.get("bus_ids")
            load_data = params.get("load_data")
            if ybus is None or not bus_ids or load_data is None:
                raise ValueError(
                    "Multi-objective optimization requires either (vector_fitness_fn, lb, ub) "
                    "or explicit network data (ybus, bus_ids, load_data)."
                )
            max_per_bus = float(params.get("max_per_bus_q_mvar", 5.0))
            cost_per_kvar = float(params.get("cost_per_kvar", 30.0))
            placement_helper = OptimalPlacementPSO(
                ybus=ybus,
                bus_ids=list(bus_ids),
                load_data=load_data,
                candidate_buses=params.get("candidate_buses"),
                max_per_bus_q_mvar=max_per_bus,
                cost_per_kvar=cost_per_kvar,
                seed=seed,
            )
            n_dim = placement_helper.n_candidates
            if n_dim <= 0:
                raise ValueError("Multi-objective placement requires at least 1 candidate bus")
            lb_arr = np.zeros(n_dim, dtype=np.float64)
            ub_arr = np.full(n_dim, max_per_bus, dtype=np.float64)

            def _network_objectives(vec: np.ndarray) -> np.ndarray:
                q_map = {
                    bid: float(vec[idx])
                    for idx, bid in enumerate(placement_helper.candidate_buses)
                }
                v_bus, p_loss_mw, conv = placement_helper._solve_power_flow(q_map)
                loss_val = float(p_loss_mw) if conv else 1e6
                cost_val = float(np.sum(vec)) * 1000.0 * cost_per_kvar
                v_dev = float(np.max(np.abs(np.abs(v_bus) - 1.0))) if conv else 1.0
                vals: list[float] = []
                for name in objective_names:
                    key = name.lower()
                    if "cost" in key or "capex" in key:
                        vals.append(cost_val)
                    elif "volt" in key:
                        vals.append(v_dev)
                    else:
                        vals.append(loss_val)
                return np.asarray(vals, dtype=np.float64)

            mopso = MultiObjectivePSO(
                n_objectives=len(objective_names),
                objective_names=objective_names,
                archive_size=archive_size,
                swarm_size=swarm_size,
                max_iter=max_iter,
                seed=seed,
            )
            pareto_res = mopso.optimize(_network_objectives, lb_arr, ub_arr)

        frontier = [
            {
                "decision_vector": [float(v) for v in pt.decision_vector.tolist()],
                "objectives": [float(v) for v in pt.objectives.tolist()],
                "crowding_distance": (
                    None
                    if np.isinf(pt.crowding_distance)
                    else float(pt.crowding_distance)
                ),
            }
            for pt in pareto_res.pareto_points
        ]
        return {
            "converged": pareto_res.n_points > 0,
            "optimization_mode": "multi_objective_pareto",
            "objective_names": list(pareto_res.objective_names),
            "n_points": int(pareto_res.n_points),
            "pareto_optimal_count": int(pareto_res.n_points),
            "n_evaluations": int(pareto_res.n_evaluations),
            "trade_off_summary": pareto_res.trade_off_summary,
            "pareto_frontier": frontier,
        }
