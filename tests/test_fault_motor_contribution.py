"""tests/test_fault_motor_contribution.py — IEC 60909-0:2016 §3.8 motor contribution.

Launch remediation P0-B. Every reference value is HAND-COMPUTED below (arithmetic
in comments) — none is derived from the engine output (no circularity).

System (all impedances per-unit on S_base = 100 MVA):
  Bus 1 (HV): slack generator, j0.05 pu, solidly grounded star (x0 = 0.05)
  Line 1-2: z1 = j0.05, explicit z0 = j0.05
  Bus 2 (10 kV): fault point; motor group S_rM = 20 MVA, I_LR/I_rM = 5.0

Hand computation — motor reactance (§3.8, Z_M = (1/(I_LR/I_rM))·(U_rM²/S_rM)):
  X_M = S_base / (S_rM · ratio) = 100 / (20 · 5) = 1.0 pu

Three-phase fault at bus 2:
  Without motor: Z1_th = 0.05 + 0.05 = 0.10 pu → I″k3 = c/Z1 = 1.1/0.10 = 11.0 pu
  With motor:    Z1_th = (0.10 ∥ 1.0) = (0.10·1.0)/(1.10) = 0.0909091 pu
                 I″k3 = 1.1/0.0909091 = 12.10 pu  (motor ADDS current — physics)
  ⇒ I″k3 ratio with/without = 12.10/11.0 = 1.10 exactly.

SLG fault at bus 2 (motor has NO zero-sequence path):
  Z1_th = Z2_th = 0.0909091 (motor X2 ≈ X″M = 1.0 pu per §3.8 subtransient)
  Z0_th = 0.05 + 0.05 = 0.10 (source x0 + line z0; motor contributes NOTHING)
  I1 = c/(Z1+Z2+Z0) = 1.1/(0.0909091+0.0909091+0.10) = 1.1/0.2818182 = 3.90476 pu
  I_f = 3·I1 = 11.71429 pu.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core_model.specs import (
    BusSpec,
    GeneratorSpec,
    LineSpec,
    MotorSpec,
    StudyRequest,
    SystemSpec,
)
from services.execution_request import ExecutionRequest
from services.study_executor import StudyExecutor


def _system_spec(with_motor: bool) -> SystemSpec:
    buses = [
        BusSpec(bus_id=1, bus_type="slack", voltage_magnitude=1.05, voltage_angle=0.0, base_kv=110.0),
        BusSpec(bus_id=2, bus_type="pq", voltage_magnitude=1.0, voltage_angle=0.0, base_kv=10.0),
    ]
    lines = [
        LineSpec(line_id=1, from_bus_id=1, to_bus_id=2, r1=0.0, x1=0.05, r0=0.0, x0=0.05, bshunt1=0.0),
    ]
    generators = [
        GeneratorSpec(generator_id=1, bus_id=1, r1=0.0, x1=0.05, r0=0.0, x0=0.05),
    ]
    motors = []
    if with_motor:
        motors = [MotorSpec(motor_id=1, bus_id=2, rating_mva=20.0, locked_rotor_ratio=5.0)]
    return SystemSpec(base_mva=100.0, buses=buses, lines=lines, generators=generators, motors=motors)


def _run_fault(spec: SystemSpec, fault_type: str, bus_id: int = 2) -> dict:
    from engine.engine import PowerSystemEngine  # noqa: PLC0415 — engine import at use

    executor = StudyExecutor()
    system = executor._build_system_from_spec(spec)
    engine = PowerSystemEngine(system=system)
    return engine.run_fault_analysis(bus_id=bus_id, fault_type=fault_type)


def test_motor_spec_validation_rejects_unphysical_inputs():
    with pytest.raises(ValidationError):
        MotorSpec(motor_id=1, bus_id=2, rating_mva=0.0)
    with pytest.raises(ValidationError):
        MotorSpec(motor_id=1, bus_id=2, rating_mva=20.0, locked_rotor_ratio=0.5)
    # Unknown motor bus is rejected at the SYSTEM level (reference validation
    # raises a plain ValueError — executor pre-construction gate)
    spec = SystemSpec(
        base_mva=100.0,
        buses=[BusSpec(bus_id=1, bus_type="slack", voltage_magnitude=1.05, base_kv=110.0)],
        motors=[MotorSpec(motor_id=1, bus_id=99, rating_mva=20.0)],
    )
    with pytest.raises((ValidationError, ValueError)):
        spec.validate_references()


def test_motor_contribution_increases_three_phase_current_per_hand_calc():
    without = _run_fault(_system_spec(with_motor=False), "three_phase")
    with_m = _run_fault(_system_spec(with_motor=True), "three_phase")

    # Hand: 11.0 pu without, 12.10 pu with (ratio exactly 1.10)
    ratio = with_m["fault_current_magnitude"] / without["fault_current_magnitude"]
    assert ratio == pytest.approx(1.10, rel=1e-6), f"expected ratio 1.10, got {ratio}"
    # Motor contribution metadata present and correct (X_M = 1.0 pu hand value)
    mc = with_m.get("motor_contribution")
    assert mc and mc[0]["reactance_pu"] == pytest.approx(1.0, rel=1e-9)
    assert mc[0]["standard"] == "IEC 60909-0:2016 §3.8"
    # Without motor: no contribution block
    assert "motor_contribution" not in without


def test_motor_contribution_reaches_slg_via_negative_sequence_only():
    with_m = _run_fault(_system_spec(with_motor=True), "line_to_ground")
    # Hand (exact fraction): Z1 = Z2 = 1/11, Z0 = 1/10 → Zsum = 31/110
    # I_f = 3·c/Zsum = 3.3·110/31 = 363/31 = 11.7096774 pu — motor contributes
    # via Z2 ONLY (no zero-sequence path): strictly below I″k3(motor) = 12.10 pu.
    assert with_m["fault_current_magnitude"] == pytest.approx(363.0 / 31.0, rel=1e-6)
    assert with_m["fault_current_magnitude"] < 12.10


def test_motor_zero_sequence_path_is_absent():
    """Direct network check: motor admittance appears in seq 1/2, NEVER in seq 0.

    Sign convention: 1/(jX) = -j/X — an inductive branch contributes NEGATIVE
    imaginary admittance to the diagonal.
    Hand: seq-1/2 diag at bus 2 = 1/(j0.05) [line] + 1/(j1.0) [motor] = -21j.
    seq-0 diag = 1/(j0.05) [line, motor absent] + stray 1e-9 = -20j + 1e-9.
    """
    executor = StudyExecutor()
    system = executor._build_system_from_spec(_system_spec(with_motor=True))
    system.build_sequence_networks(for_fault=True)
    y1 = system.get_ybus("1")
    y2 = system.get_ybus("2")
    y0 = system.get_ybus("0")
    idx = 1  # bus 2 index (sorted ids [1, 2])
    assert y1[idx, idx] == pytest.approx(-21.0j)
    assert y2[idx, idx] == pytest.approx(-21.0j)
    # Zero sequence: only line (source x0 is a shunt at bus 1, not at bus 2) —
    # no motor admittance, plus the documented stray grounding.
    assert y0[idx, idx] == pytest.approx(-20.0j + 1e-9)


def test_study_request_accepts_motors_end_to_end():
    req = StudyRequest(
        study_type="short_circuit",
        system=_system_spec(with_motor=True),
        parameters={"fault_type": "three_phase", "bus_id": 2},
    )
    assert len(req.system.motors) == 1
