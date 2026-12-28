"""Launch audit R16 (2026-12-28): OPF missing generator cost curves must be an
honest 422, never an internal 500.

Defect observed on the live HF Space: POST /api/v1/studies/run with
``study_type=optimal_power_flow`` and an empty ``parameters`` object reached
``solve_dc_opf`` with zero cost curves; scipy's linprog raised
``Invalid input for linprog: c must be a 1-D array ...`` and the canonical
executor surfaced it as HTTP 500 "Calculation failed during 'optimal_power_flow'
execution. Reference error ID: err_…", reading like a platform defect.

Missing economic inputs are a client-side request problem: the OPF agent now
fails fast with ``INSUFFICIENT_ENGINEERING_INPUT`` (matches the R15 honest-422
classifier) and never silently injects default cost curves (fail-closed).
"""

from __future__ import annotations

import asyncio

import pytest

from agents.registry import OptimalPowerFlowAgent
from agents.workflow import EngineeringTask


def _make_task(params: dict) -> EngineeringTask:
    """Build an agent task mirroring the orchestration contract (executable
    System model + validated cost curve shapes). Uses the proven 3-bus
    triangle fixture from the OPF acceptance suite."""
    from agents.registry import OptimalPowerFlowAgent  # noqa: F401 (import parity)
    from core_model.builder import build_system_from_spec
    from core_model.specs import BusSpec, LineSpec, SystemSpec
    from services.study_executor import StudyExecutor

    spec = SystemSpec(
        base_mva=100.0,
        buses=[
            BusSpec(bus_id=1, voltage_magnitude=1.0, voltage_angle=0.0, bus_type="slack", base_kv=11.0),
            BusSpec(bus_id=2, voltage_magnitude=1.0, voltage_angle=0.0, bus_type="pv", base_kv=11.0),
            BusSpec(bus_id=3, voltage_magnitude=1.0, voltage_angle=0.0, bus_type="pq", base_kv=11.0),
        ],
        lines=[
            LineSpec(line_id=1, from_bus_id=1, to_bus_id=2, r1=0.01, x1=0.1, bshunt1=0.0),
            LineSpec(line_id=2, from_bus_id=2, to_bus_id=3, r1=0.01, x1=0.1, bshunt1=0.0),
            LineSpec(line_id=3, from_bus_id=1, to_bus_id=3, r1=0.02, x1=0.2, bshunt1=0.0),
        ],
        transformers=[],
        generators=[],
        loads=[],
    )
    system = StudyExecutor(cache=None)._build_system_from_spec(spec)
    # 80 MW load at bus 3 (0.8 pu on 100 MVA base) — same as the acceptance suite.
    system.buses[3].load_power = complex(80.0 / 100.0, 0.0)

    return EngineeringTask(
        task_id="opf-regression-r16",
        description="OPF R16 regression: missing cost curves must fail honestly",
        study_types=["optimal_power_flow"],
        parameters={"system": system, **params},
    )


def test_opf_missing_cost_curves_is_honest_input_error_not_internal():
    """Empty generator_costs must fail fast with the honest engineering-input
    message (422 classifier match) — never reach scipy/linprog."""
    agent = OptimalPowerFlowAgent()
    result = asyncio.run(agent.execute(_make_task({})))

    assert result.status.value in ("failed", "error")
    joined = " ".join(result.validation_errors).lower()
    assert "insufficient_engineering_input" in joined
    assert "generator cost" in joined
    # The degenerate-LP internal failure must NOT be what the caller sees.
    assert "did not converge" not in joined
    assert "linprog" not in joined


def test_opf_with_explicit_costs_still_solves():
    """The guard must not block the fully specified DC-OPF path (same fixture
    and cost shapes as the OPF acceptance suite's positive test)."""
    agent = OptimalPowerFlowAgent()
    result = asyncio.run(
        agent.execute(
            _make_task(
                {
                    "method": "dc",
                    "generator_costs": [
                        {
                            "generator_id": 1,
                            "cost_coefficients": [0.0, 15.0, 0.0],
                            "p_min": 0.0,
                            "p_max": 100.0,
                            "q_min": -50.0,
                            "q_max": 50.0,
                        },
                        {
                            "generator_id": 2,
                            "cost_coefficients": [0.0, 40.0, 0.0],
                            "p_min": 0.0,
                            "p_max": 100.0,
                            "q_min": -50.0,
                            "q_max": 50.0,
                        },
                    ],
                    "generator_locations": {"1": 1, "2": 2},
                }
            )
        )
    )
    assert result.status.value == "completed"
    assert result.data.get("success") is True


def test_opf_error_message_matches_422_classifier():
    """The raised message must be classified as client-input error (422) by the
    shared canonical-response formatter — pin the API-boundary contract."""
    from api.shared_handlers import _format_canonical_study_response

    class _CanonicalRes:
        success = False
        status = "failed"
        warnings: list = []
        errors = [
            "INSUFFICIENT_ENGINEERING_INPUT: optimal_power_flow requires explicit "
            "generator cost data — provide generator_costs: [{generator_id, "
            "cost_coefficients: [c0, c1, c2], p_min, p_max}]"
        ]
        data: dict = {}
        provenance: dict = {}

    response = _format_canonical_study_response("optimal_power_flow", _CanonicalRes())
    assert response["_status"] == 422, response
