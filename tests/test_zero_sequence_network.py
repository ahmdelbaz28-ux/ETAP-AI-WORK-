"""tests/test_zero_sequence_network.py — real zero-sequence network per declared topology.

Launch remediation P0-C. Every reference value is HAND-COMPUTED below (arithmetic
in comments) — none is derived from the engine output (no circularity).

Canonical case (S_base = 100 MVA):
  Bus 1 (110 kV, slack): generator j0.15, grounded star x0 = j0.15
  Line 1-2: z1 = j0.05, explicit z0 = j0.05
  Bus 2 (110 kV): intermediate
  Transformer 2-3: Dyn11, ZT = j0.25 (40 MVA, uk=10% on 100 MVA base)
  Bus 3 (10 kV): LV fault point

Three-phase at bus 3 (Z0-independent — regression guard):
  Z1 = 0.15 + 0.05 + 0.25 = 0.45 pu → I″k3 = c/Z1 = 1.1/0.45 = 2.444444 pu

SLG at bus 3 (the P0-C physics):
  Zero-sequence topology: delta (HV, 'D') BLOCKS the source side; LV 'yn'
  grounded star provides the path → Z0 at bus 3 = ZT0 (estimated 1.0·ZT = 0.25
  with a warning when not declared; 0.25 exactly when r0/x0 declared).
  Z2 = 0.45 (source Z2 ≈ Z1, transformer ZT2 = ZT).
  I1 = c/(Z1+Z2+Z0) = 1.1/(0.45+0.45+0.25) = 1.1/1.15 = 0.956522 pu
  I_SLG = 3·I1 = 2.869565 pu  ≠  I″k3 = 2.444444 pu  (SLG > 3φ: Z0 < Z1+Z2 —
  the classic near-transformer Dyn behavior; the OLD silent Z0=Z1 code produced
  I_SLG = 3·1.1/(0.45+0.45+0.45) = 2.444444 = I″k3, i.e. always equal — wrong).
"""

from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from core_model.specs import (
    BusSpec,
    GeneratorSpec,
    LineSpec,
    StudyRequest,
    SystemSpec,
    TransformerSpec,
)
from services.execution_request import ExecutionRequest
from services.study_executor import StudyExecutor


def _dyn11_spec(vector_group: str = "Dyn11", neutral_grounding: str | None = None,
                r0: float | None = None, x0: float | None = None) -> SystemSpec:
    buses = [
        BusSpec(bus_id=1, bus_type="slack", voltage_magnitude=1.05, voltage_angle=0.0, base_kv=110.0),
        BusSpec(bus_id=2, bus_type="pq", voltage_magnitude=1.0, voltage_angle=0.0, base_kv=110.0),
        BusSpec(bus_id=3, bus_type="pq", voltage_magnitude=1.0, voltage_angle=0.0, base_kv=10.0),
    ]
    lines = [
        LineSpec(line_id=1, from_bus_id=1, to_bus_id=2, r1=0.0, x1=0.05, r0=0.0, x0=0.05, bshunt1=0.0),
    ]
    transformers = [
        TransformerSpec(
            transformer_id=1, from_bus_id=2, to_bus_id=3,
            r1=0.0, x1=0.25, vector_group=vector_group,
            neutral_grounding=neutral_grounding, r0=r0, x0=x0,
        ),
    ]
    generators = [
        GeneratorSpec(generator_id=1, bus_id=1, r1=0.0, x1=0.15, r0=0.0, x0=0.15),
    ]
    return SystemSpec(base_mva=100.0, buses=buses, lines=lines, transformers=transformers, generators=generators)


def _run_fault(spec: SystemSpec, fault_type: str, bus_id: int) -> dict:
    from engine.engine import PowerSystemEngine  # noqa: PLC0415

    executor = StudyExecutor()
    system = executor._build_system_from_spec(spec)
    engine = PowerSystemEngine(system=system)
    return engine.run_fault_analysis(fault_type=fault_type, bus_id=bus_id)


def test_dyn11_three_phase_matches_hand_value_regression_guard():
    """Three-phase currents are Z0-independent — the P0-C change must not move them."""
    res = _run_fault(_dyn11_spec(), "three_phase", bus_id=3)
    # Hand: I″k3 = 1.1/0.45 = 2.444444 pu
    assert res["fault_current_magnitude"] == pytest.approx(2.444444, rel=1e-5)


def test_dyn11_slg_uses_real_zero_sequence_path_not_z1():
    res = _run_fault(_dyn11_spec(), "line_to_ground", bus_id=3)
    # Hand: I_SLG = 3·1.1/1.15 = 2.869565 pu (Z0 = 0.25 = ZT0 estimate)
    assert res["fault_current_magnitude"] == pytest.approx(2.869565, rel=1e-4)
    # The old silent Z0=Z1 code produced exactly I″k3 (2.444444) — assert the fix.
    assert res["fault_current_magnitude"] != pytest.approx(2.444444, rel=1e-3)
    # The ZT0 estimate assumption is WARNED, never silent.
    zsw = res.get("zero_sequence_warnings", [])
    assert any("ZT0" in w and "1.0" in w for w in zsw)


def test_dyn11_explicit_z0_honored_without_estimate_warning():
    res = _run_fault(_dyn11_spec(r0=0.0, x0=0.30), "line_to_ground", bus_id=3)
    # Hand: I1 = 1.1/(0.45+0.45+0.30) = 1.1/1.20 = 0.916667 → I_SLG = 2.75 pu
    assert res["fault_current_magnitude"] == pytest.approx(2.75, rel=1e-4)
    assert not any("estimated ZT0" in w for w in res.get("zero_sequence_warnings", []))


def test_yd_blocks_zero_sequence_slg_near_zero():
    """Yd1: delta on the LV side blocks every external Z0 path → SLG ≈ 0."""
    spec = _dyn11_spec(vector_group="Yd1")
    res = _run_fault(spec, "line_to_ground", bus_id=3)
    # Hand: Z0 at bus 3 = 1/1e-9 (stray capacitance only) → I_SLG ≈ 0
    assert res["fault_current_magnitude"] < 1e-6


def test_ungrounded_star_blocks_zero_sequence_slg():
    """Yyn0 declared ungrounded: no Z0 path on either side → SLG ≈ 0 at the LV bus."""
    spec = _dyn11_spec(vector_group="Yyn0", neutral_grounding="ungrounded")
    res = _run_fault(spec, "line_to_ground", bus_id=3)
    assert res["fault_current_magnitude"] < 1e-6


def test_vector_group_validation_rejects_malformed():
    with pytest.raises(ValidationError):
        TransformerSpec(transformer_id=1, from_bus_id=2, to_bus_id=3, x1=0.25, vector_group="Xyn0")
    with pytest.raises(ValidationError):
        TransformerSpec(transformer_id=1, from_bus_id=2, to_bus_id=3, x1=0.25, neutral_grounding="floating")


def test_zero_impedance_branch_rejected_fail_closed():
    """P0-C-d: a zero-impedance branch must raise a CLEAR error — never a silent open circuit."""
    spec_dict = {
        "base_mva": 100.0,
        "buses": [
            {"bus_id": 1, "bus_type": "slack", "voltage_magnitude": 1.05, "base_kv": 110.0},
            {"bus_id": 2, "bus_type": "pq", "voltage_magnitude": 1.0, "base_kv": 110.0},
        ],
        "lines": [
            {"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.0, "x1": 0.0, "bshunt1": 0.0},
        ],
        "generators": [{"generator_id": 1, "bus_id": 1, "x1": 0.15}],
    }
    executor = StudyExecutor()
    with pytest.raises(ValueError, match="near-zero impedance|fail-closed"):
        system = executor._build_system_from_spec(spec_dict)
        system.build_sequence_networks(for_fault=True)
        system.get_ybus("1")


def test_line_missing_z0_gets_conservative_default_with_warning():
    """P0-C-c: line without r0/x0 → Z0 = 3·Z1 with an explicit warning (never silent Z0=Z1)."""
    spec_dict = {
        "base_mva": 100.0,
        "buses": [
            {"bus_id": 1, "bus_type": "slack", "voltage_magnitude": 1.05, "base_kv": 110.0},
            {"bus_id": 2, "bus_type": "pq", "voltage_magnitude": 1.0, "base_kv": 110.0},
        ],
        "lines": [
            {"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.0, "x1": 0.05, "bshunt1": 0.0},
        ],
        "generators": [{"generator_id": 1, "bus_id": 1, "r1": 0.0, "x1": 0.15, "r0": 0.0, "x0": 0.15}],
    }
    executor = StudyExecutor()
    system = executor._build_system_from_spec(spec_dict)
    system.build_sequence_networks(for_fault=True)
    y0 = system.get_ybus("0")
    # Hand: the series Z0 between buses 1-2 is the LINE alone: Z0 = 3·Z1 = 0.15 pu
    # (the generator x0=0.15 is a SHUNT at bus 1, not in series). Off-diagonal
    # sign: ybus[i,j] = -1/z = -1/(j0.15) = +j6.6667.
    assert abs(y0[0, 1]) == pytest.approx(1.0 / 0.15, rel=1e-6)
    assert y0[0, 1].imag > 0
    assert any("3·Z1" in w for w in system.zero_seq_warnings)
