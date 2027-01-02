"""tests/test_arc_flash_etap_package.py — the ETAP comparison package of the reference path.

Owner item 3e (2027-01-02): a package for the protection engineer with at least ten cases,
the platform's values and — for the Annex D cases — the published values of IEEE 1584-2018.
The package is not an approval record: it names no engineer and approves nothing.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "docs" / "arc_flash" / "etap_comparison" / "cases.json"
CAL = 4.184  # J/cm² per cal/cm²

REQUIRED_INPUTS = (
    "voltage_kv",
    "bolted_fault_current_ka",
    "electrode_config",
    "arc_gap_mm",
    "working_distance_mm",
    "arc_duration_sec",
    "clearing_time_reduced_s",
)


def _module():
    spec = importlib.util.spec_from_file_location(
        "arc_flash_etap_package", ROOT / "scripts" / "arc_flash_etap_package.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def package():
    return _module().build()


def test_at_least_ten_cases_can_be_compared(package):
    assert package["comparable_cases"] >= 10
    assert package["comparable_cases"] == sum(1 for c in package["cases"] if c["platform"] is not None)


@pytest.mark.parametrize("case_id", ["D.1", "D.2"])
def test_annex_d_values_equal_the_published_values(package, case_id):
    case = next(c for c in package["cases"] if c["case_id"] == case_id)
    platform, published = case["platform"], case["published"]
    assert platform["incident_energy_at_full_arc_current_cal_cm2"] * CAL == pytest.approx(
        published["incident_energy_at_full_arc_current_j_cm2"], abs=2e-3
    )
    assert platform["incident_energy_at_reduced_arc_current_cal_cm2"] * CAL == pytest.approx(
        published["incident_energy_at_reduced_arc_current_j_cm2"], abs=2e-3
    )
    assert platform["arc_current_ka"] == pytest.approx(published["arc_current_ka"], abs=1e-3)
    assert platform["reduced_arc_current_ka"] == pytest.approx(published["reduced_arc_current_ka"], abs=1e-3)
    assert platform["arc_flash_boundary_mm"] == pytest.approx(published["arc_flash_boundary_reduced_case_mm"], abs=1)
    assert platform["governing_case"] == "reduced"
    assert platform["clearing_time_governing_ms"] == platform["clearing_time_reduced_ms"]


def test_every_comparable_case_gives_all_the_inputs_and_the_three_times(package):
    for case in package["cases"]:
        if case["platform"] is None:
            continue
        for name in REQUIRED_INPUTS:
            assert case["inputs"].get(name) is not None, f"{case['case_id']}: {name}"
        platform = case["platform"]
        assert platform["clearing_time_governing_ms"] in (
            platform["clearing_time_full_ms"],
            platform["clearing_time_reduced_ms"],
        )
        assert platform["clearing_time_full_ms"] == pytest.approx(case["inputs"]["arc_duration_sec"] * 1000)
        assert platform["clearing_time_reduced_ms"] == pytest.approx(case["inputs"]["clearing_time_reduced_s"] * 1000)
        assert platform["incident_energy_governing_cal_cm2"] == max(
            platform["incident_energy_at_full_arc_current_cal_cm2"],
            platform["incident_energy_at_reduced_arc_current_cal_cm2"],
        )


def test_a_case_outside_the_standard_is_refused_and_not_compared(package):
    case = next(c for c in package["cases"] if c["case_id"] == "R-01")
    assert case["platform"] is None
    assert "four times the gap" in case["platform_refusal"]


def test_the_package_is_not_an_approval_record(package):
    text = json.dumps(package, ensure_ascii=False)
    assert package["not_an_approval"] is True
    for forbidden in ('"engineer"', '"licence_id"', '"approved_on"', '"statement"', '"etap_version"'):
        assert forbidden not in text


def test_the_committed_package_is_what_the_code_computes():
    assert PACKAGE.exists()
    expected = json.dumps(_module().build(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert PACKAGE.read_text(encoding="utf-8") == expected, "run scripts/arc_flash_etap_package.py"
