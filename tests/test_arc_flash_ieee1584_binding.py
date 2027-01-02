"""tests/test_arc_flash_ieee1584_binding.py — IEEE 1584-2018 Annex D.1 and D.2, input limits, units.

Owner round 4 (Arc Flash). The expected values are the worked examples of IEEE 1584-2018 Annex D
(equation numbers in the comments); the platform's binding layer must reproduce every
intermediate and final value at the precision the examples print. The calculation is the
vendored reference (third_party/arcflash at 2a4bd82).

On main before this change the platform's own engine gave D.1 = 0.59 cal/cm² and D.2 = 0.24
cal/cm² (expected 2.90 and 2.77 for the full-current case), with arcing currents of 15.0 kA and
38.0 kA (expected 12.98 and 28.79).
"""

from __future__ import annotations

import math

import pytest

import fault_analysis.arc_flash_ieee1584 as af
from fault_analysis.arc_flash_ieee1584 import (
    ArcFlashInput,
    ArcFlashInputError,
    DeviceCurve,
    calculate_arc_flash_ieee1584,
)

D1 = {
    "voltage_kv": 4.16,
    "bolted_fault_current_ka": 15.0,
    "electrode_config": "VCB",
    "gap_mm": 104.0,
    "working_distance_mm": 914.4,
    "enclosure_height_mm": 1143.0,
    "enclosure_width_mm": 762.0,
    "enclosure_depth_mm": 508.0,
    "clearing_time_full_ms": 197.0,
    "clearing_time_reduced_ms": 223.0,
}
D2 = {
    "voltage_kv": 0.48,
    "bolted_fault_current_ka": 45.0,
    "electrode_config": "VCB",
    "gap_mm": 32.0,
    "working_distance_mm": 609.6,
    "enclosure_height_mm": 610.0,
    "enclosure_width_mm": 610.0,
    "enclosure_depth_mm": 254.0,
    "clearing_time_full_ms": 61.3,
    "clearing_time_reduced_ms": 319.0,
}


def _close(actual, expected, digits):
    """unittest.assertAlmostEqual semantics: |actual - expected| < 0.5 × 10^-digits."""
    assert actual is not None
    assert abs(actual - expected) < 0.5 * 10 ** (-digits), (actual, expected, digits)


# ── Annex D.1: medium voltage ─────────────────────────────────────────────────


def test_annex_d1_every_intermediate_and_final_value():
    r = calculate_arc_flash_ieee1584(ArcFlashInput(**D1))
    full, reduced, cub = r.full, r.reduced, r
    # step 1 — Eq. 1 at the three reference voltages
    _close(full.i_arc_600_ka, 11.117, 3)  # D.9
    _close(full.i_arc_2700_ka, 12.816, 3)  # D.11
    _close(full.i_arc_14300_ka, 14.116, 3)  # D.13
    # step 2 — Eq. 16 to 18
    _close(full.i_arc_ka, 12.979, 3)  # D.17
    # step 3 — enclosure size correction factor
    _close(cub.equivalent_enclosure_size_in, 36.316, 3)  # D.21
    _close(cub.enclosure_size_correction_factor, 1.284, 3)  # D.22
    assert cub.enclosure_type == "Typical"
    # step 4 — Eq. 3 to 5
    _close(full.e_600_j_cm2, 8.652, 3)  # D.24
    _close(full.e_2700_j_cm2, 11.977, 3)  # D.26
    _close(full.e_14300_j_cm2, 13.367, 3)  # D.28
    # step 5 — Eq. 19 to 21
    _close(full.incident_energy_j_cm2, 12.152, 3)  # D.32
    # step 6 — Eq. 7 to 10
    _close(full.afb_600_mm, 1285, 0)  # D.34
    _close(full.afb_2700_mm, 1591, 0)  # D.36
    _close(full.afb_14300_mm, 1707, 0)  # D.38
    # step 7
    _close(full.arc_flash_boundary_mm, 1606, 0)  # D.42
    # step 8 — arcing current variation correction factor
    _close(cub.variation_correction_factor, 0.047, 3)  # D.43
    _close(1 - 0.5 * cub.variation_correction_factor, 0.977, 3)  # D.44
    # steps 9 to 14 — the reduced arcing current case
    _close(reduced.i_arc_600_ka, 10.856, 3)  # D.45
    _close(reduced.i_arc_2700_ka, 12.515, 3)  # D.46
    _close(reduced.i_arc_14300_ka, 13.786, 3)  # D.47
    _close(reduced.i_arc_ka, 12.675, 3)  # D.51
    _close(reduced.e_600_j_cm2, 8.980, 3)  # D.54
    _close(reduced.e_2700_j_cm2, 13.018, 3)  # D.56
    _close(reduced.e_14300_j_cm2, 15.602, 3)  # D.58
    _close(reduced.incident_energy_j_cm2, 13.343, 3)  # D.62
    _close(reduced.afb_600_mm, 1316, 0)  # D.64
    _close(reduced.afb_2700_mm, 1678, 0)  # D.66
    _close(reduced.afb_14300_mm, 1884, 0)  # D.68
    _close(reduced.arc_flash_boundary_mm, 1704, 0)  # D.72
    assert r.voltage_class == "HV"
    assert r.governing_case == "reduced"  # 13.343 J/cm² > 12.152 J/cm²
    _close(r.incident_energy_j_cm2, 13.343, 3)
    assert r.incident_energy_cal_cm2 == pytest.approx(13.343 / 4.184, abs=2e-3)


def test_annex_d1_width_and_height_adjustments():
    """D.19 and D.20: the equivalent width and height before averaging (Eq. 11 and Table 6)."""
    cubicle = af._reference_cubicle(ArcFlashInput(**D1), "VCB")
    inch = af._u.inch
    _close(cubicle.width_1.m_as(inch), 27.632, 3)  # D.19
    _close(cubicle.height_1.m_as(inch), 45.0, 3)  # D.20


# ── Annex D.2: low voltage ────────────────────────────────────────────────────


def test_annex_d2_every_intermediate_and_final_value():
    r = calculate_arc_flash_ieee1584(ArcFlashInput(**D2))
    full, reduced, cub = r.full, r.reduced, r
    _close(full.i_arc_600_ka, 32.449, 3)  # D.82
    _close(full.i_arc_ka, 28.793, 3)  # D.84 (Eq. 25)
    _close(cub.equivalent_enclosure_size_in, 24.016, 3)  # D.88
    _close(cub.enclosure_size_correction_factor, 1.085, 3)  # D.89
    _close(full.incident_energy_j_cm2, 11.585, 3)  # D.91 (Eq. 6)
    _close(full.arc_flash_boundary_mm, 1029, 0)  # D.95
    _close(cub.variation_correction_factor, 0.247, 3)  # D.96
    _close(1 - 0.5 * cub.variation_correction_factor, 0.877, 3)  # D.97
    _close(reduced.i_arc_ka, 25.244, 3)  # D.99
    _close(reduced.incident_energy_j_cm2, 53.156, 3)  # D.103
    _close(reduced.arc_flash_boundary_mm, 2669, 0)  # D.106
    assert r.voltage_class == "LV"
    assert full.i_arc_2700_ka is None and full.i_arc_14300_ka is None  # no interpolation below 600 V
    assert r.governing_case == "reduced"
    _close(r.incident_energy_j_cm2, 53.156, 3)


def test_annex_d2_adjusted_dimensions():
    cubicle = af._reference_cubicle(ArcFlashInput(**D2), "VCB")
    inch = af._u.inch
    _close(cubicle.width_1.m_as(inch), 24.016, 3)  # D.86
    _close(cubicle.height_1.m_as(inch), 24.016, 3)  # D.87


# ── the owner's claim about the old engine ────────────────────────────────────


def test_the_full_current_case_is_2_90_and_2_77_cal_cm2():
    """The numbers the owner quoted: 2.90 cal/cm² for D.1 and 2.77 cal/cm² for D.2 (full case)."""
    d1 = calculate_arc_flash_ieee1584(ArcFlashInput(**D1))
    d2 = calculate_arc_flash_ieee1584(ArcFlashInput(**D2))
    assert round(d1.full.incident_energy_cal_cm2, 2) == 2.90
    assert round(d2.full.incident_energy_cal_cm2, 2) == 2.77


# ── units ─────────────────────────────────────────────────────────────────────


def test_a_value_entered_in_the_wrong_unit_is_refused_not_converted():
    """Inputs are named with their unit. A voltage, current or distance entered in another unit
    is outside the model's range and refused; nothing is converted on a guess. (A time cannot be
    checked this way — any positive duration is physically possible — so its unit is part of the
    field name: ``clearing_time_full_ms``.)"""
    volts_instead_of_kv = {**D2, "voltage_kv": 480.0}
    with pytest.raises(ArcFlashInputError, match="voltage_kv = 480 kV"):
        calculate_arc_flash_ieee1584(ArcFlashInput(**volts_instead_of_kv))
    amps_instead_of_ka = {**D1, "bolted_fault_current_ka": 15000.0}
    with pytest.raises(ArcFlashInputError, match="15000 kA"):
        calculate_arc_flash_ieee1584(ArcFlashInput(**amps_instead_of_ka))
    metres_instead_of_mm = {**D1, "working_distance_mm": 0.9144}
    with pytest.raises(ArcFlashInputError, match="working_distance_mm"):
        calculate_arc_flash_ieee1584(ArcFlashInput(**metres_instead_of_mm))


def test_energy_unit_conversion_is_exact():
    r = calculate_arc_flash_ieee1584(ArcFlashInput(**D2))
    assert r.full.incident_energy_cal_cm2 == pytest.approx(r.full.incident_energy_j_cm2 / af.J_PER_CAL)


# ── input limits: every bound is a clear refusal ──────────────────────────────


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"voltage_kv": 0.207}, "voltage_kv"),
        ({"voltage_kv": 15.001}, "voltage_kv"),
        ({"voltage_kv": 0.208, "bolted_fault_current_ka": 0.49}, "bolted_fault_current_ka"),  # LV < 0.5 kA
        ({"bolted_fault_current_ka": 65.001}, "bolted_fault_current_ka"),  # HV > 65 kA
        ({"gap_mm": 19.04}, "gap_mm"),  # HV below 19.05 mm
        ({"gap_mm": 254.1}, "gap_mm"),  # HV above 254 mm
        ({"working_distance_mm": 304.9}, "working_distance_mm"),
        ({"enclosure_width_mm": 415.9}, "four times the gap"),
        ({"enclosure_height_mm": 0}, "positive"),
        ({"electrode_config": "VCBB " * 1}, None),  # whitespace is trimmed: accepted
        ({"electrode_config": "abc"}, "electrode_config"),
        ({"clearing_time_full_ms": 0}, "clearing_time_full_ms"),
        ({"clearing_time_reduced_ms": -1}, "clearing_time_reduced_ms"),
        ({"clearing_time_full_ms": math.inf}, "finite"),
        ({"gap_mm": math.nan}, "finite"),
        ({"voltage_kv": True}, "voltage_kv"),
    ],
)
def test_inputs_outside_the_model_are_refused(change, message):
    inputs = {**D1, **change}
    if message is None:
        assert calculate_arc_flash_ieee1584(ArcFlashInput(**inputs)).electrode_config == "VCBB"
        return
    with pytest.raises(ArcFlashInputError) as exc:
        calculate_arc_flash_ieee1584(ArcFlashInput(**inputs))
    assert message in str(exc.value)


def test_low_voltage_gap_bounds():
    for gap, ok in ((6.35, True), (76.2, True), (6.34, False), (76.21, False), (100.0, False)):
        inputs = {**D2, "gap_mm": gap}
        if ok:
            assert calculate_arc_flash_ieee1584(ArcFlashInput(**inputs)).gap_mm == gap
        else:
            with pytest.raises(ArcFlashInputError, match="gap_mm"):
                calculate_arc_flash_ieee1584(ArcFlashInput(**inputs))


def test_high_voltage_current_bounds():
    for current, ok in ((0.2, True), (65.0, True), (0.199, False), (65.01, False), (106.0, False)):
        inputs = {**D1, "bolted_fault_current_ka": current}
        if ok:
            assert calculate_arc_flash_ieee1584(ArcFlashInput(**inputs)).bolted_fault_current_ka == current
        else:
            with pytest.raises(ArcFlashInputError, match="bolted_fault_current_ka"):
                calculate_arc_flash_ieee1584(ArcFlashInput(**inputs))


def test_the_600_volt_boundary_uses_the_low_voltage_rules():
    """At exactly 600 V the model is LV: the LV gap (6.35 to 76.2 mm) and current ranges apply."""
    at_600 = {
        **D2,
        "voltage_kv": 0.6,
        "gap_mm": 10.0,
        "bolted_fault_current_ka": 100.0,  # allowed below 600 V (to 106 kA), refused above
    }
    assert calculate_arc_flash_ieee1584(ArcFlashInput(**at_600)).voltage_class == "LV"
    above_600 = {**at_600, "voltage_kv": 0.601}
    with pytest.raises(ArcFlashInputError, match="bolted_fault_current_ka"):
        calculate_arc_flash_ieee1584(ArcFlashInput(**above_600))


def test_enclosure_dimensions_are_required_for_enclosed_configurations():
    for config in ("VCB", "VCBB", "HCB"):
        for missing in ("enclosure_height_mm", "enclosure_width_mm", "enclosure_depth_mm"):
            inputs = {**D1, "electrode_config": config, missing: None}
            with pytest.raises(ArcFlashInputError, match=missing):
                calculate_arc_flash_ieee1584(ArcFlashInput(**inputs))


def test_clearing_time_has_no_default():
    for change in (
        {"clearing_time_full_ms": None},
        {"clearing_time_reduced_ms": None},
        {"clearing_time_full_ms": None, "clearing_time_reduced_ms": None},
    ):
        with pytest.raises(ArcFlashInputError, match="clearing"):
            calculate_arc_flash_ieee1584(ArcFlashInput(**{**D1, **change}))


# ── open air: dimensions are not model inputs ─────────────────────────────────


@pytest.mark.parametrize("config", ["VOA", "HOA"])
def test_open_air_needs_no_enclosure_and_its_size_correction_factor_is_one(config):
    inputs = {k: v for k, v in D1.items() if not k.startswith("enclosure")}
    r = calculate_arc_flash_ieee1584(ArcFlashInput(**{**inputs, "electrode_config": config}))
    assert r.enclosure_size_correction_factor == 1.0
    assert r.enclosure_type is None and r.equivalent_enclosure_size_in is None
    # the result does not depend on any enclosure number that satisfies the reference's own
    # validity rule (width >= 4 x gap = 416 mm for D.1; a smaller one is refused, see below)
    for size in (416.0, 500.0, 5000.0):
        other = calculate_arc_flash_ieee1584(
            ArcFlashInput(
                **{
                    **inputs,
                    "electrode_config": config,
                    "enclosure_height_mm": size,
                    "enclosure_width_mm": size,
                    "enclosure_depth_mm": size,
                }
            )
        )
        assert other.incident_energy_j_cm2 == pytest.approx(r.incident_energy_j_cm2)


@pytest.mark.parametrize("config", ["VOA", "HOA"])
def test_open_air_refuses_a_width_below_four_gaps_even_though_it_is_not_a_model_input(config):
    # the reference's validity check (arcflash cubicle.py: width >= 4 x G) holds for every
    # electrode configuration; the owner's matrix target counts exactly these rows as refused
    inputs = {k: v for k, v in D1.items() if not k.startswith("enclosure")}
    with pytest.raises(ArcFlashInputError, match="four times the gap"):
        calculate_arc_flash_ieee1584(
            ArcFlashInput(**{**inputs, "electrode_config": config, "enclosure_width_mm": 415.0})
        )


# ── both arcing-current cases and their clearing times ────────────────────────


def test_both_cases_are_calculated_and_the_higher_energy_governs():
    r = calculate_arc_flash_ieee1584(ArcFlashInput(**D2))
    assert r.full.case == "full" and r.reduced.case == "reduced"
    assert r.full.clearing_time_ms == 61.3 and r.reduced.clearing_time_ms == 319.0
    assert r.reduced.i_arc_ka < r.full.i_arc_ka
    assert r.governing_case == "reduced"
    assert r.incident_energy_j_cm2 == max(r.full.incident_energy_j_cm2, r.reduced.incident_energy_j_cm2)
    assert r.arc_flash_boundary_mm == max(r.full.arc_flash_boundary_mm, r.reduced.arc_flash_boundary_mm)
    # the full case governs when both times are equal
    same = calculate_arc_flash_ieee1584(ArcFlashInput(**{**D2, "clearing_time_reduced_ms": 61.3}))
    assert same.governing_case == "full"


def test_reduced_current_is_the_full_current_times_the_variation_factor():
    for case in (D1, D2):
        r = calculate_arc_flash_ieee1584(ArcFlashInput(**case))
        assert r.reduced.i_arc_ka == pytest.approx(
            r.full.i_arc_ka * (1 - 0.5 * r.variation_correction_factor), rel=1e-12
        )


def test_a_device_curve_gives_each_case_its_own_clearing_time():
    curve = DeviceCurve(((10.0, 500.0), (15.0, 200.0), (30.0, 100.0)))
    inputs = {k: v for k, v in D1.items() if not k.startswith("clearing_time")}
    r = calculate_arc_flash_ieee1584(ArcFlashInput(**inputs, device_curve=curve))
    # log-log interpolation between (10 kA, 500 ms) and (15 kA, 200 ms)
    assert r.full.clearing_time_ms == pytest.approx(277.35, abs=0.01)  # at 12.9795 kA
    assert r.reduced.clearing_time_ms == pytest.approx(292.62, abs=0.01)  # at 12.6753 kA
    assert r.reduced.clearing_time_ms > r.full.clearing_time_ms  # less current, slower device
    assert r.governing_case == "reduced"


def test_a_device_curve_is_never_extrapolated():
    curve = DeviceCurve(((13.0, 200.0), (30.0, 100.0)))  # starts above both arcing currents
    inputs = {k: v for k, v in D1.items() if not k.startswith("clearing_time")}
    with pytest.raises(ArcFlashInputError, match="does not cover 12.9"):
        calculate_arc_flash_ieee1584(ArcFlashInput(**inputs, device_curve=curve))


def test_a_device_curve_interpolates_exactly_on_its_points():
    curve = DeviceCurve(((1.0, 1000.0), (10.0, 100.0), (100.0, 10.0)))
    assert curve.time_ms(1.0) == 1000.0
    assert curve.time_ms(10.0) == 100.0
    assert curve.time_ms(100.0) == 10.0
    assert curve.time_ms(3.1622776601683795) == pytest.approx(316.2277660168379)  # sqrt(10) kA


@pytest.mark.parametrize(
    "points",
    [
        ((10.0, 100.0),),
        ((10.0, 100.0), (10.0, 50.0)),  # currents must increase strictly
        ((20.0, 100.0), (10.0, 50.0)),  # decreasing
        ((10.0, 0.0), (20.0, 50.0)),  # time must be positive
        ((-1.0, 100.0), (20.0, 50.0)),  # current must be positive
        ((10.0, math.nan), (20.0, 50.0)),
    ],
)
def test_an_invalid_device_curve_is_refused(points):
    with pytest.raises(ArcFlashInputError):
        DeviceCurve(points)


def test_the_two_clearing_time_sources_cannot_be_mixed():
    curve = DeviceCurve(((10.0, 500.0), (30.0, 100.0)))
    with pytest.raises(ArcFlashInputError, match="not both"):
        calculate_arc_flash_ieee1584(ArcFlashInput(**{**D1, "device_curve": curve}))


# ── what the result contains ──────────────────────────────────────────────────


def test_the_result_carries_both_cases_and_the_reference_identity():
    r = calculate_arc_flash_ieee1584(ArcFlashInput(**D1))
    data = r.as_dict()
    assert data["reference"] == {
        "source": "github.com/LiaungYip/arcflash",
        "commit": "2a4bd82c6cbbef533f6d7e8f120e212e91a4f7cf",
    }
    assert set(data["full"]) == set(data["reduced"])
    assert data["full"]["clearing_time_ms"] == 197.0
    assert data["reduced"]["clearing_time_ms"] == 223.0
    assert "ppe" not in {k.lower() for k in data}  # no PPE category is derived here
    assert r.governing is r.reduced


def test_no_silent_default_exists_on_the_input():
    import dataclasses

    physical = [
        f.name
        for f in dataclasses.fields(ArcFlashInput)
        if f.name
        not in {
            "enclosure_height_mm",
            "enclosure_width_mm",
            "enclosure_depth_mm",
            "clearing_time_full_ms",
            "clearing_time_reduced_ms",
            "device_curve",
        }
    ]
    assert physical == [
        "voltage_kv",
        "bolted_fault_current_ka",
        "electrode_config",
        "gap_mm",
        "working_distance_mm",
    ]
    for f in dataclasses.fields(ArcFlashInput):
        if f.name in physical:
            assert f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
