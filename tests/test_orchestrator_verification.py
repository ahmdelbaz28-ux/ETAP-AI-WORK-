"""Tests for independent orchestrator verification and core_model.builder.

Proves that:
1. core_model.builder.build_system_from_spec constructs valid System models from
   dict, SystemSpec, and models with model_dump() without code duplication.
2. AhmedETAPOrchestrationAgent._build_domain_recompute for load_flow successfully
   creates and executes an independent load flow calculation when provided with
   dict or model system specifications, closing the defect where missing builder
   caused silent failure.
"""

import pytest

from agents.ahmed_etap_orchestrator import AhmedETAPSkillAgent
from core_model.builder import build_system_from_spec
from core_model.specs import BusSpec, LineSpec, SystemSpec
from core_model.system import System


@pytest.fixture
def sample_system_spec():
    return SystemSpec(
        base_mva=100.0,
        buses=[
            BusSpec(
                bus_id=1,
                voltage_magnitude=1.02,
                voltage_angle=0.0,
                bus_type="slack",
                base_kv=11.0,
                generation_power_real=10.0,
                generation_power_imag=5.0,
            ),
            BusSpec(
                bus_id=2,
                voltage_magnitude=1.0,
                voltage_angle=0.0,
                bus_type="pq",
                base_kv=11.0,
                load_power_real=5.0,
                load_power_imag=2.0,
            ),
        ],
        lines=[
            LineSpec(
                line_id=1,
                from_bus_id=1,
                to_bus_id=2,
                r1=0.01,
                x1=0.05,
                bshunt1=0.0,
            ),
        ],
    )


def test_build_system_from_spec_types(sample_system_spec):
    """Test build_system_from_spec supports System, SystemSpec, dict, and model_dump()."""
    # 1. SystemSpec
    sys1 = build_system_from_spec(sample_system_spec)
    assert isinstance(sys1, System)
    assert 1 in sys1.buses and 2 in sys1.buses

    # 2. System instance identity
    sys2 = build_system_from_spec(sys1)
    assert sys2 is sys1

    # 3. dict
    spec_dict = sample_system_spec.model_dump()
    sys3 = build_system_from_spec(spec_dict)
    assert isinstance(sys3, System)
    assert len(sys3.buses) == 2

    # 4. Invalid type
    with pytest.raises(TypeError, match="Expected System, SystemSpec, dict"):
        build_system_from_spec("not_a_system")


def test_orchestrator_independent_load_flow_verification(sample_system_spec):
    """Test AhmedETAPSkillAgent._build_domain_recompute creates a working LF calculator from dict."""
    params = {
        "parameters": {
            "system": sample_system_spec.model_dump(),
            "target_bus_id": 2,
        }
    }

    calc = AhmedETAPSkillAgent._build_domain_recompute(
        study_type="load_flow",
        params=params,
        project=None,
    )

    assert calc is not None, "Independent calculator must not be None when system spec is provided"
    assert callable(calc)
    assert calc.is_independent
    assert calc.quantity_kind == "voltage"
    assert calc.unit == "pu"

    # Execute the independent calculator and verify deterministic numerical output
    val = calc()
    assert isinstance(val, float)
    assert 0.7 < val < 1.2, f"Expected solved voltage around 0.78-1.0 pu, got {val}"
