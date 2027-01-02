"""tests/test_arcflash_1584_st_cases.py — IEEE 1584-2018 Annex D and the regression cases.

Owner round 4 (Arc Flash). The expected values are the printed values of Annex D.1 and D.2 (the
external truth) and, for the regression cases, the gold file written by the reference path
(``scripts/arc_flash_reference_gold.py``). This replaces the old snapshot, whose "published"
numbers were the output of the simplified model (ST-1: 0.67 cal/cm² where the standard gives
3.79). The simplified model stays quarantined; its label behaviour is tested below unchanged.
"""

from __future__ import annotations

import json
import os

import pytest

from fault_analysis.arc_flash_engine import ArcFlashEngine, ArcFlashResult
from fault_analysis.arc_flash_labels import ArcFlashLabelSpec

GOLD_CASES_DIR = os.path.join(os.path.dirname(__file__), "gold_cases")
GOLD_FILE = os.path.join(GOLD_CASES_DIR, "ieee1584_reference_cases.json")

with open(GOLD_FILE, encoding="utf-8") as _f:
    GOLD = json.load(_f)


@pytest.fixture
def reference_path(monkeypatch: pytest.MonkeyPatch):
    import json as _json

    from tests.test_arc_flash_reference_path import FLAG_ENV, RECORD_ENV, _record

    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.setenv(RECORD_ENV, _json.dumps(_record()))
    monkeypatch.delenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", raising=False)


class TestIEEE1584AnnexD:
    """The reference reproduces every printed value of Annex D.1 and D.2."""

    @pytest.mark.parametrize("case", GOLD["annex_d"], ids=lambda c: c["case_id"])
    def test_printed_values_of_the_standard(self, case):
        from fault_analysis.arc_flash_ieee1584 import J_PER_CAL

        r = case["reference"]
        assert abs(r["arc_current_ka"] - case["published_arc_current_ka"]) < 5e-4
        assert abs(r["reduced_arc_current_ka"] - case["published_reduced_arc_current_ka"]) < 5e-4
        assert abs(r["cases"]["full"]["incident_energy_j_cm2"] - case["published_energy_j_cm2"]) < 5e-4
        assert (
            abs(r["cases"]["reduced"]["incident_energy_j_cm2"] - case["published_reduced_energy_j_cm2"])
            < 5e-4
        )
        assert abs(r["cases"]["full"]["arc_flash_boundary_mm"] - case["published_afb_mm"]) < 0.5
        assert abs(r["cases"]["reduced"]["arc_flash_boundary_mm"] - case["published_reduced_afb_mm"]) < 0.5
        assert abs(r["variation_correction_factor"] - case["published_variation_correction_factor"]) < 5e-4
        assert (
            abs(r["enclosure_size_correction_factor"] - case["published_enclosure_size_correction_factor"])
            < 5e-4
        )
        # the reduced case governs both examples
        assert r["governing_case"] == "reduced"
        assert r["incident_energy_at_full_arc_current"] == pytest.approx(
            case["published_energy_j_cm2"] / J_PER_CAL, abs=5e-4
        )


class TestRegressionCases:
    """The gold file is the reference path's own output, regenerated on demand and checked."""

    def test_the_gold_file_is_current(self):
        import subprocess
        import sys

        proc = subprocess.run(
            [sys.executable, "scripts/arc_flash_reference_gold.py", "--check"],
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr

    @pytest.mark.parametrize("case", GOLD["regression_cases"], ids=lambda c: c["case_id"])
    def test_reference_path_reproduces_the_gold_file(self, case, reference_path):
        from engine.engine import PowerSystemEngine

        if "refused" in case["reference"]:
            with pytest.raises(ValueError, match="four times the gap"):
                PowerSystemEngine().run_arc_flash(
                    voltage_kv=case["voltage_kv"],
                    bolted_fault_current_ka=case["bolted_fault_current_ka"],
                    arc_duration_sec=case["arc_duration_sec"],
                    working_distance_mm=case["working_distance_mm"],
                    electrode_config=case["electrode_config"],
                    enclosure_type=case["enclosure_type"],
                    enclosure_width_mm=case.get("enclosure_width_mm"),
                    enclosure_height_mm=case.get("enclosure_height_mm"),
                    enclosure_depth_mm=case.get("enclosure_depth_mm"),
                    arc_gap_mm=case["arc_gap_mm"],
                )
            return
        res = PowerSystemEngine().run_arc_flash(
            voltage_kv=case["voltage_kv"],
            bolted_fault_current_ka=case["bolted_fault_current_ka"],
            arc_duration_sec=case["arc_duration_sec"],
            working_distance_mm=case["working_distance_mm"],
            electrode_config=case["electrode_config"],
            enclosure_type=case["enclosure_type"],
            enclosure_width_mm=case.get("enclosure_width_mm"),
            enclosure_height_mm=case.get("enclosure_height_mm"),
            enclosure_depth_mm=case.get("enclosure_depth_mm"),
            arc_gap_mm=case["arc_gap_mm"],
        )
        r = case["reference"]
        assert res["model_type"] == "ieee1584_2018_reference"
        assert res["arc_current_ka"] == pytest.approx(r["arc_current_ka"], rel=1e-9)
        assert res["reduced_arc_current_ka"] == pytest.approx(r["reduced_arc_current_ka"], rel=1e-9)
        assert res["incident_energy_at_full_arc_current"] == pytest.approx(
            r["incident_energy_at_full_arc_current"], rel=1e-9
        )
        assert res["incident_energy_at_reduced_arc_current"] == pytest.approx(
            r["incident_energy_at_reduced_arc_current"], rel=1e-9
        )
        assert res["arc_flash_boundary_mm"] == pytest.approx(r["arc_flash_boundary_mm"], rel=1e-9)
        assert res["governing_case"] == r["governing_case"]
        for key in ("ppe_level", "ppe_description", "ppe_category"):
            assert key not in res

    def test_the_old_numbers_of_the_simplified_model_are_not_the_standard(self):
        """For the record: the simplified model's values for ST-1 differ from the standard by a
        factor of about 5.7 on incident energy — which is why its snapshot was replaced."""
        from fault_analysis.arc_flash_engine import ArcFlashEngine

        legacy = ArcFlashEngine().calculate(
            voltage_kv=0.48,
            bolted_fault_current_ka=20.0,
            arc_duration_sec=0.1,
            working_distance_mm=457.0,
            electrode_config="VCB",
            enclosure_type="box",
            arc_gap_mm=32.0,
        )
        st1 = next(c for c in GOLD["regression_cases"] if c["case_id"] == "ST-1")["reference"]
        assert legacy.incident_energy_cal_cm2 == pytest.approx(0.67, abs=0.02)
        assert st1["incident_energy_at_full_arc_current"] == pytest.approx(3.79, abs=0.01)
        assert legacy.model_type == "simplified_empirical"


class TestArcFlashLabels:
    """Verify NFPA 70E Arc Flash Label generation."""

    def test_label_creation_warning(self):
        engine = ArcFlashEngine()
        calc_res = engine.calculate(
            voltage_kv=0.48,
            bolted_fault_current_ka=20.0,
            arc_duration_sec=0.1,
            working_distance_mm=457.0,
            arc_gap_mm=25.0,
        )
        # Safety Gate: Default simplified engine is NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL
        with pytest.raises(ValueError, match="NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"):
            ArcFlashLabelSpec.from_calculation_result(
                equipment_name="MCC-01 Main Bus",
                result=calc_res,
                upstream_device="CB-101",
            )

        # Anti-forgery check: Modifying compliance or model_type attribute on educational result is BLOCKED
        with pytest.raises(ValueError, match="Modification of compliance"):
            calc_res.compliance = "COMPLIANT_IEEE_1584_2018"

        with pytest.raises(ValueError, match="Modification of model_type"):
            calc_res.model_type = "certified_ieee_1584_2018"

        # Certified IEEE 1584-2018 result creation is PERMANENTLY DISABLED on educational solver
        with pytest.raises(NotImplementedError, match="create_certified_result is permanently disabled"):
            ArcFlashResult.create_certified_result(
                incident_energy_cal_cm2=3.85,
                incident_energy_at_full_arc_current=3.85,
                incident_energy_at_reduced_arc_current=3.20,
                arc_flash_boundary_mm=1250.0,
                arc_flash_boundary_in=49.2,
                arc_current_ka=14.5,
                reduced_arc_current_ka=12.2,
                voltage_kv=0.48,
                bolted_fault_current_ka=20.0,
                arc_duration_sec=0.1,
                working_distance_mm=457.0,
                ppe_level="Category 1",
                ppe_description="4 cal/cm² AR shirt and pants",
            )

        # Educational display label generation succeeds with prominent non-compliant warning
        ed_label = ArcFlashLabelSpec.create_educational_screening_display(
            equipment_name="MCC-01 Main Bus",
            result=calc_res,
            upstream_device="CB-101",
        )
        assert ed_label.equipment_name == "MCC-01 Main Bus"
        assert "EDUCATIONAL" in ed_label.standard
        assert ed_label.is_danger is False

    def test_label_creation_danger(self):
        engine = ArcFlashEngine()
        # High duration -> >40 cal/cm2
        calc_res = engine.calculate(
            voltage_kv=0.48,
            bolted_fault_current_ka=40.0,
            arc_duration_sec=8.0,
            working_distance_mm=457.0,
            arc_gap_mm=25.0,
        )
        # Safety Gate: Default simplified engine is NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL
        with pytest.raises(ValueError, match="NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"):
            ArcFlashLabelSpec.from_calculation_result(
                equipment_name="SWG-480V Bus A",
                result=calc_res,
            )

        # Educational display with high incident energy (>40 cal/cm2) shows danger
        ed_danger_label = ArcFlashLabelSpec.create_educational_screening_display(
            equipment_name="SWG-480V Bus A",
            result=calc_res,
        )
        assert ed_danger_label.is_danger is True
        svg = ed_danger_label.to_svg()
        assert "DANGER" in svg

    def test_arbitrary_dict_cannot_generate_certified_label(self):
        """Verify that forged dictionaries claiming compliance are strictly rejected."""
        forged_dict = {
            "compliance": "COMPLIANT_IEEE_1584_2018",
            "model_type": "certified_ieee_1584_2018",
            "incident_energy_cal_cm2": 3.85,
            "arc_flash_boundary_mm": 1250.0,
            "voltage_kv": 0.48,
            "bolted_fault_current_ka": 20.0,
            "arc_duration_sec": 0.1,
            "working_distance_mm": 457.0,
            "ppe_level": "Category 1",
            "provenance_hash": "forged_sha256_signature",
        }
        with pytest.raises(ValueError, match="arbitrary dictionary data cannot prove engineering certification"):
            ArcFlashLabelSpec.from_calculation_result(
                equipment_name="MCC-01 Main Bus",
                result=forged_dict,
            )

    def test_arc_duration_sec_validation_rules(self):
        """Verify that missing, zero, negative, NaN, or infinite arc_duration_sec is rejected."""
        engine = ArcFlashEngine()

        # Non-positive duration rejected in engine
        for bad_dur in (0.0, -0.1, float("nan"), float("inf")):
            with pytest.raises(ValueError):
                engine.calculate(
                    voltage_kv=0.48,
                    bolted_fault_current_ka=20.0,
                    arc_duration_sec=bad_dur,
                    working_distance_mm=457.0,
                    arc_gap_mm=25.0,
                )

        # Missing or non-positive duration rejected in educational label
        with pytest.raises(ValueError, match="arc_duration_sec"):
            ArcFlashLabelSpec.create_educational_screening_display(
                equipment_name="MCC-01",
                result={
                    "incident_energy_cal_cm2": 3.85,
                    "arc_flash_boundary_mm": 1250.0,
                    "voltage_kv": 0.48,
                    "bolted_fault_current_ka": 20.0,
                    "working_distance_mm": 457.0,
                    # missing arc_duration_sec
                },
            )

        with pytest.raises(ValueError, match="arc_duration_sec"):
            ArcFlashLabelSpec.create_educational_screening_display(
                equipment_name="MCC-01",
                result={
                    "incident_energy_cal_cm2": 3.85,
                    "arc_flash_boundary_mm": 1250.0,
                    "voltage_kv": 0.48,
                    "bolted_fault_current_ka": 20.0,
                    "working_distance_mm": 457.0,
                    "arc_duration_sec": 0.0,
                },
            )
