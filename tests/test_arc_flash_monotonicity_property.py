"""tests/test_arc_flash_monotonicity_property.py — MANDATORY property test (P0-D).

Launch remediation P0-D: at fixed V, G, t, D the arcing current AND the incident
energy must be MONOTONICALLY NON-DECREASING with the bolted-fault current across
a 1–80 kA sweep, for EVERY electrode configuration.

This test exists regardless of which remediation path (PRIMARY full-model vs
FALLBACK guard-lock) is taken:

* The ARC-CURRENT part is asserted live: the simplified arc-current model is
  monotonic in Ibf today and must stay so.
* The INCIDENT-ENERGY part is a STRICT xfail tripwire: the simplified empirical
  coefficient table is PHYSICALLY INVERTED (E decreases as Ibf rises — reproduced
  in docs/audits/launch_remediation_evidence.md: 5 kA → 0.93, 20 kA → 0.65,
  80 kA → 0.46 cal/cm² at 480 V / 0.1 s / 455 mm / VCB-box). strict=True means:
  the suite FAILS the moment the inversion silently changes state (either the
  model is "fixed" without the real standard — invalidating the guard rationale —
  or the guard is loosened). When the TRUE IEEE 1584-2018 model is implemented
  with licensed coefficients, this marker is removed and the assertion becomes a
  live PASS with Annex D reference values.

Never loosen, never remove the xfail without implementing the real model.
"""

from __future__ import annotations

import pytest

from fault_analysis.arc_flash_engine import ArcFlashEngine, ElectrodeConfig, EnclosureType
from fault_analysis.ieee1584_database import IEEE1584Database

CONFIGS = ["VCB", "VCBB", "HCB", "VOA", "HOA"]
SWEEP = [1.0, 2.0, 5.0, 10.0, 20.0, 40.0, 80.0]


def test_arc_current_monotonic_in_bolted_fault_current_all_configs():
    """Live assert: arcing current must be non-decreasing in Ibf for all configs."""
    db = IEEE1584Database()
    for cfg in CONFIGS:
        prev = None
        for ibf in SWEEP:
            iarc, _iarc_min = db.calculate_arc_current(
                voltage_kv=0.48,
                bolted_fault_current_ka=ibf,
                electrode_config=cfg,
                conductor_gap_mm=25.0,
            )
            assert iarc > 0, f"{cfg}: non-physical arc current at {ibf} kA"
            if prev is not None:
                assert iarc >= prev - 1e-9, (
                    f"{cfg}: arcing current DECREASED with bolted fault current "
                    f"({prev:.4f} -> {iarc:.4f} kA at Ibf={ibf} kA)"
                )
            prev = iarc


@pytest.mark.xfail(
    strict=True,
    reason=(
        "P0-D: the simplified empirical incident-energy model is physically "
        "INVERTED (E decreases as Ibf rises). Documented in "
        "docs/audits/launch_remediation_evidence.md. Remove this marker ONLY "
        "when the true IEEE 1584-2018 model (licensed coefficient tables, "
        "cross-checked against two independent published sources) is implemented."
    ),
)
def test_incident_energy_monotonic_in_bolted_fault_current_all_configs():
    """Tripwire: E must be non-decreasing in Ibf — currently inverted (known defect)."""
    eng = ArcFlashEngine()
    for cfg in CONFIGS:
        prev = None
        for ibf in SWEEP:
            e_final, _e_full, _e_reduced = eng.calculate_incident_energy(
                voltage_kv=0.48,
                bolted_fault_current_ka=ibf,
                arc_duration_sec=0.1,
                working_distance_mm=455.0,
                electrode_config=ElectrodeConfig(cfg),
                enclosure_type=EnclosureType.BOX,
                arc_gap_mm=25.0,
            )
            if prev is not None:
                assert e_final >= prev - 1e-9, (
                    f"{cfg}: incident energy DECREASED with bolted fault current "
                    f"({prev:.4f} -> {e_final:.4f} cal/cm2 at Ibf={ibf} kA) — "
                    "physically impossible: arc power rises with current"
                )
            prev = e_final


def test_output_label_honestly_declares_non_standard_model():
    """P0-D fallback: the payload method field must NOT claim the standard."""
    from engine.engine import PowerSystemEngine  # noqa: PLC0415

    eng = ArcFlashEngine()
    eng.calculate_incident_energy(
        voltage_kv=0.48,
        bolted_fault_current_ka=20.0,
        arc_duration_sec=0.1,
        working_distance_mm=455.0,
        electrode_config=ElectrodeConfig.VCB,
        enclosure_type=EnclosureType.BOX,
        arc_gap_mm=25.0,
    )
    # Numeric output still produced for the educational path (guard above it),
    # but the method label must state exactly what it is.
    pse = PowerSystemEngine()
    res = pse.run_arc_flash(
        voltage_kv=0.48,
        bolted_fault_current_ka=20.0,
        arc_duration_sec=0.1,
        working_distance_mm=455.0,
        electrode_config="VCB",
        enclosure_type="box",
        enclosure_width_mm=508.0,
        enclosure_height_mm=508.0,
        enclosure_depth_mm=508.0,
        arc_gap_mm=25.0,
    )
    assert res["method"] == "SIMPLIFIED_EDUCATIONAL_NOT_STANDARD"
    assert res["compliance"] == "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"
