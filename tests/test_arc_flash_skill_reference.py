"""tests/test_arc_flash_skill_reference.py — the ETAP-expert skill's arc flash example.

Owner round 4 (Arc Flash). The skill script ``internal_simulation_engine.simulate_arc_flash``
carries its own simplified illustration with a category table. While the IEEE 1584-2018 reference
path is closed the example is unchanged (now labelled as what it is); when the path is open the
example returns the reference result — incident energy and boundary, no PPE category — or says
what input is missing instead of assuming it.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from tests.test_arc_flash_reference_path import FLAG_ENV, RECORD_ENV, _record

_SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "etap-expert" / "scripts" / "internal_simulation_engine.py"


def _simulate(**kwargs):
    import sys

    name = "skill_internal_simulation_engine"
    spec = importlib.util.spec_from_file_location(name, _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module.simulate_arc_flash(**kwargs)


@pytest.fixture
def reference_open(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.setenv(RECORD_ENV, json.dumps(_record()))
    monkeypatch.delenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", raising=False)


@pytest.fixture
def reference_closed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(FLAG_ENV, raising=False)
    monkeypatch.delenv(RECORD_ENV, raising=False)
    monkeypatch.setenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", str(Path(__file__).parent / "no-such-record.json"))


#: Annex D.2 through the skill's parameter names.
D2 = {
    "bolted_fault_current_ka": 45.0,
    "voltage_v": 480.0,
    "arcing_time_s": 0.0613,
    "working_distance_mm": 609.6,
    "conductor_gap_mm": 32.0,
    "electrode_config": "VCB",
    "enclosure_width_mm": 610.0,
    "enclosure_height_mm": 610.0,
    "enclosure_depth_mm": 254.0,
}


def test_open_the_example_returns_the_reference_without_a_ppe_category(reference_open):
    result = _simulate(**D2)
    assert result.incident_energy_cal_cm2 == pytest.approx(2.7689, abs=2e-3)  # Annex D.2, full case
    assert result.arcing_current_ka == pytest.approx(28.7933, abs=5e-4)
    # one arcing time for both cases: the full-current case governs (Annex D.2 full-case boundary 1029 mm)
    assert result.arc_flash_boundary_ft == pytest.approx(1029 / 304.8, abs=0.01)
    assert result.ppe_category is None and result.ppe_min_rating_cal_cm2 is None
    assert result.method.startswith("IEEE 1584-2018 incident energy method")
    assert any("No PPE category" in w for w in result.warnings)


def test_open_a_missing_input_is_reported_not_assumed(reference_open):
    no_electrode = {k: v for k, v in D2.items() if k != "electrode_config"}
    result = _simulate(**no_electrode)
    assert result.incident_energy_cal_cm2 is None
    assert any("electrode_config is required" in w for w in result.warnings)
    no_width = {k: v for k, v in D2.items() if k != "enclosure_width_mm"}
    result = _simulate(**no_width)
    assert result.incident_energy_cal_cm2 is None
    assert any("enclosure_" in w for w in result.warnings)


def test_closed_the_example_is_unchanged_and_labelled(reference_closed):
    result = _simulate(bolted_fault_current_ka=50.0, voltage_v=480.0, arcing_time_s=0.1)
    assert result.incident_energy_cal_cm2 is not None and result.incident_energy_cal_cm2 > 0
    assert result.ppe_category in (0, 1, 2, 3, 4)
    assert "not IEEE 1584-2018" in result.method
    assert any("Simplified illustration" in a for a in result.assumptions)
