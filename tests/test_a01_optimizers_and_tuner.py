"""Tests for A-01: MultiObjectivePSO + SolverParameterTuner (suggestion-only) + StudyExecutor E2E."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from agents.models import AgentStatus, EngineeringTask, StudyType
from agents.optimizers.optimization_agent import OptimizationAgent
from engine.benchmarks.ieee_cases import build_ieee_14bus_system
from engine.optimizers.solver_tuner import NetworkCategory, SolverParameterTuner
from services.execution_request import ExecutionRequest
from services.study_executor import StudyExecutor


def _sample_3bus_network():
    ybus = np.array(
        [
            [2.0 - 10.0j, -1.0 + 5.0j, -1.0 + 5.0j],
            [-1.0 + 5.0j, 2.0 - 10.0j, -1.0 + 5.0j],
            [-1.0 + 5.0j, -1.0 + 5.0j, 2.0 - 10.0j],
        ],
        dtype=complex,
    )
    bus_ids = [1, 2, 3]
    load_data = {1: 0.0 + 0.0j, 2: 20.0 + 15.0j, 3: 30.0 + 20.0j}
    return ybus, bus_ids, load_data


@pytest.mark.asyncio
async def test_multi_objective_pso_callable_pareto_frontier():
    """MultiObjectivePSO wired via OptimizationAgent returns non-dominated Pareto frontier."""
    agent = OptimizationAgent()

    # Convex 2-objective bi-criterion benchmark: f1(x)=x[0]^2 + x[1]^2, f2(x)=(x[0]-2)^2 + (x[1]-1)^2
    def _fitness(x: np.ndarray) -> np.ndarray:
        f1 = float(x[0] ** 2 + x[1] ** 2)
        f2 = float((x[0] - 2.0) ** 2 + (x[1] - 1.0) ** 2)
        return np.array([f1, f2], dtype=np.float64)

    task = EngineeringTask(
        task_id="mopso_callable_1",
        description="Pareto bi-objective test",
        study_types=[StudyType.OPTIMAL_POWER_FLOW],
        parameters={
            "optimization_type": "multi_objective",
            "objectives": ["losses_mw", "investment_cost_usd"],
            "vector_fitness_fn": _fitness,
            "lower_bounds": [0.0, 0.0],
            "upper_bounds": [2.0, 1.0],
            "swarm_size": 20,
            "max_iter": 20,
            "seed": 42,
        },
    )
    res = await agent.execute(task)
    assert res.status == AgentStatus.COMPLETED
    assert res.data["optimization_mode"] == "multi_objective_pareto"
    assert res.data["n_points"] >= 2
    assert res.data["objective_names"] == ["losses_mw", "investment_cost_usd"]

    # Verify non-dominance across every pair in returned frontier
    pts = [np.array(p["objectives"]) for p in res.data["pareto_frontier"]]
    for i, a in enumerate(pts):
        for j, b in enumerate(pts):
            if i != j:
                dominates = bool(np.all(a <= b) and np.any(a < b))
                assert not dominates, f"Point {i}={a} dominates {j}={b} in Pareto frontier"


@pytest.mark.asyncio
async def test_multi_objective_pso_network_capacitor_tradeoff():
    """MultiObjectivePSO with network ybus/bus_ids/load_data produces non-dominated trade-offs."""
    ybus, bus_ids, load_data = _sample_3bus_network()
    agent = OptimizationAgent()
    task = EngineeringTask(
        task_id="mopso_network_1",
        description="Pareto capacitor placement losses vs capex",
        study_types=[StudyType.OPTIMAL_POWER_FLOW],
        parameters={
            "optimization_type": "multi_objective",
            "objectives": ["losses_mw", "investment_cost_usd"],
            "ybus": ybus,
            "bus_ids": bus_ids,
            "load_data": load_data,
            "max_per_bus_q_mvar": 3.0,
            "swarm_size": 16,
            "max_iter": 15,
            "seed": 7,
        },
    )
    res = await agent.execute(task)
    assert res.status == AgentStatus.COMPLETED
    assert res.data["converged"] is True
    assert res.data["n_points"] >= 1
    assert len(res.data["pareto_frontier"]) == res.data["n_points"]


@pytest.mark.asyncio
async def test_multi_objective_missing_inputs_fails_closed():
    """Never fabricates parameters when ybus/bounds are absent."""
    agent = OptimizationAgent()
    task = EngineeringTask(
        task_id="mopso_missing_1",
        description="Empty multi-objective request",
        study_types=[StudyType.OPTIMAL_POWER_FLOW],
        parameters={
            "optimization_type": "multi_objective",
            "objectives": ["losses_mw", "investment_cost_usd"],
        },
    )
    res = await agent.execute(task)
    assert res.status == AgentStatus.FAILED
    assert "Multi-objective optimization requires" in res.data["error"]


def test_study_executor_e2e_optimization_and_ieee14_solver_tuner(
    monkeypatch: pytest.MonkeyPatch,
):
    """E2E: StudyExecutor runs optimization study + load_flow attaches non-mutating solver_tuning_suggestion."""
    import api.feature_flags as feature_flags_mod
    from engine.capability_registry import get_capability_registry
    from services import execution_policy

    ybus, bus_ids, load_data = _sample_3bus_network()
    executor = StudyExecutor()

    # Enable 'optimization' pilot flag + capability grant strictly for this test
    orig_strict = feature_flags_mod.is_strict_feature_enabled
    monkeypatch.setattr(
        feature_flags_mod,
        "is_strict_feature_enabled",
        lambda key, default=False: True if key == "optimization" else orig_strict(key, default=default),
    )

    class _FakeGrantStore:
        def verify_grant(self, *, user_id: str, tenant_id: str, capability_id: str):
            return True, "granted_for_a01_test", None

    monkeypatch.setattr(execution_policy, "get_pilot_store", lambda: _FakeGrantStore())
    reg = get_capability_registry()
    orig_get = reg.get
    orig_get_def = reg.get_capability_definition
    cap_def = orig_get("optimization")
    if cap_def is not None:
        unlocked_cap = dataclasses.replace(cap_def, approval_policy="none")
        monkeypatch.setattr(
            reg,
            "get",
            lambda cid, default=None: unlocked_cap if cid == "optimization" else orig_get(cid, default),
        )
        monkeypatch.setattr(
            reg,
            "get_capability_definition",
            lambda cid: unlocked_cap if cid == "optimization" else orig_get_def(cid),
        )

    # 1. End-to-end optimization via StudyExecutor.execute_native
    opt_req = ExecutionRequest(
        capability_id="optimization",
        tenant_id="tenant-a01",
        user_id="u-a01",
        user_role="lead_engineer",
        input={
            "parameters": {
                "optimization_type": "multi_objective",
                "objectives": ["losses_mw", "investment_cost_usd"],
                "ybus": ybus,
                "bus_ids": bus_ids,
                "load_data": load_data,
                "swarm_size": 14,
                "max_iter": 10,
                "seed": 42,
            }
        },
    )
    opt_res = executor.execute_native(opt_req)
    assert opt_res.status == "completed"
    assert opt_res.data["optimization_mode"] == "multi_objective_pareto"
    assert opt_res.data["n_points"] >= 1

    # 2. IEEE-14 Load Flow attaches SolverParameterTuner recommendation WITHOUT overriding explicit user params
    ieee14 = build_ieee_14bus_system()
    expected_category = SolverParameterTuner.classify_system(ieee14)
    assert expected_category == NetworkCategory.SMALL

    lf_req = ExecutionRequest(
        capability_id="load_flow",
        tenant_id="tenant-a01",
        user_id="u-a01",
        user_role="engineer",
        input={
            "system": ieee14,
            "parameters": {"tolerance": 1e-4, "max_iterations": 45},
        },
    )
    lf_res = executor.execute_native(lf_req)
    assert lf_res.status == "completed"
    assert "solver_tuning_suggestion" in lf_res.data
    sugg = lf_res.data["solver_tuning_suggestion"]
    assert sugg["category"] == NetworkCategory.SMALL.value
    assert sugg["auto_applied"] is False
    assert sugg["requires_user_approval"] is True
    assert sugg["recommended"]["max_iterations"] == 35
    assert sugg["recommended"]["tolerance"] == pytest.approx(1e-6)
    # Explicit parameters were NOT mutated by tuner
    assert sugg["current"]["tolerance"] == pytest.approx(1e-4)
    assert sugg["current"]["max_iterations"] == 45
