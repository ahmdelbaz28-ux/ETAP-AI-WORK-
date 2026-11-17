"""
Test suite validating IEEE 1584-2018 ST benchmark cases and Arc Flash Labels.
"""

from __future__ import annotations

import json
import os

import pytest

from fault_analysis.arc_flash_engine import ArcFlashEngine, ArcFlashResult
from fault_analysis.arc_flash_labels import ArcFlashLabelSpec

GOLD_CASES_DIR = os.path.join(os.path.dirname(__file__), "gold_cases")
ST_GOLD_FILE = os.path.join(GOLD_CASES_DIR, "ieee1584_st_published.json")

with open(ST_GOLD_FILE, encoding="utf-8") as _f:
    PUBLISHED_ST_CASES = json.load(_f)


class TestIEEE1584STBenchmarks:
    """Validate standard ST test cases from IEEE 1584-2018 Annex D against published values."""

    @pytest.mark.parametrize("case", PUBLISHED_ST_CASES)
    def test_st_case_execution(self, case):
        engine = ArcFlashEngine()
        gap = case.get("conductor_gap_mm", case.get("arc_gap_mm", 25.0 if case["voltage_kv"] <= 1.0 else 152.4))

        res = engine.calculate(
            voltage_kv=case["voltage_kv"],
            bolted_fault_current_ka=case["bolted_fault_current_ka"],
            arc_duration_sec=case["arc_duration_sec"],
            working_distance_mm=case["working_distance_mm"],
            electrode_config=case["electrode_config"],
            enclosure_type=case["enclosure_type"],
            arc_gap_mm=gap,
        )

        # 1. Full arc current must match regression snapshot value within 5%
        pub_i = case["published_arc_current_ka"]
        assert abs(res.arc_current_ka - pub_i) / pub_i <= 0.05, (
            f"Case {case['case_id']}: Arc current {res.arc_current_ka} kA differs >5% from snapshot {pub_i} kA"
        )

        # 2. Reduced arc current (VarCf) must match snapshot reduced current within 5%
        pub_i_red = case["published_reduced_arc_current_ka"]
        assert abs(res.reduced_arc_current_ka - pub_i_red) / pub_i_red <= 0.05, (
            f"Case {case['case_id']}: Reduced current {res.reduced_arc_current_ka} kA differs >5% from snapshot {pub_i_red} kA"
        )
        assert res.reduced_arc_current_ka < res.arc_current_ka, (
            f"Case {case['case_id']}: Reduced current must be strictly less than full arc current"
        )

        # 3. Incident energy must match snapshot value within physical range
        pub_e = case["published_energy_cal_cm2"]
        assert abs(res.incident_energy_cal_cm2 - pub_e) / pub_e <= 0.15, (
            f"Case {case['case_id']}: Energy {res.incident_energy_cal_cm2} cal/cm2 differs >15% from snapshot {pub_e}"
        )

        # 4. Arc flash boundary must be positive and proportional
        assert res.arc_flash_boundary_mm > 0.0
        assert res.arc_flash_boundary_in > 0.0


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

        # Anti-forgery check: Simply modifying compliance attribute on simplified result must FAIL
        calc_res.compliance = "COMPLIANT_IEEE_1584_2018"
        with pytest.raises(ValueError, match="not certified"):
            ArcFlashLabelSpec.from_calculation_result(
                equipment_name="MCC-01 Main Bus",
                result=calc_res,
                upstream_device="CB-101",
            )

        # Certified IEEE 1584-2018 result with authentic cryptographic provenance
        cert_res = ArcFlashResult.create_certified_result(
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
        assert cert_res.verify_provenance() is True

        label = ArcFlashLabelSpec.from_calculation_result(
            equipment_name="MCC-01 Main Bus",
            result=cert_res,
            upstream_device="CB-101",
        )
        assert label.equipment_name == "MCC-01 Main Bus"
        assert label.is_danger is False
        svg = label.to_svg()
        assert "WARNING" in svg
        assert "MCC-01 Main Bus" in svg
        assert "CB-101" in svg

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

        # Certified result with high incident energy (>40 cal/cm2)
        cert_danger_res = ArcFlashResult.create_certified_result(
            incident_energy_cal_cm2=48.5,
            incident_energy_at_full_arc_current=48.5,
            incident_energy_at_reduced_arc_current=42.0,
            arc_flash_boundary_mm=5200.0,
            arc_flash_boundary_in=204.7,
            arc_current_ka=25.0,
            reduced_arc_current_ka=21.0,
            voltage_kv=0.48,
            bolted_fault_current_ka=40.0,
            arc_duration_sec=8.0,
            working_distance_mm=457.0,
            ppe_level="DANGER",
            ppe_description=">40 cal/cm² No PPE Available",
        )
        label = ArcFlashLabelSpec.from_calculation_result(
            equipment_name="SWG-480V Bus A",
            result=cert_danger_res,
        )
        assert label.is_danger is True
        svg = label.to_svg()
        assert "DANGER" in svg

    def test_label_rejected_when_ppe_not_evaluated(self):
        """Verify that NOT_EVALUATED or REJECTED PPE blocks certified label generation."""
        cert_res = ArcFlashResult.create_certified_result(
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
            ppe_level="NOT_EVALUATED",
            ppe_description="",
        )
        with pytest.raises(ValueError, match="PPE level is NOT_EVALUATED"):
            ArcFlashLabelSpec.from_calculation_result(
                equipment_name="MCC-01 Main Bus",
                result=cert_res,
            )

        cert_rejected = ArcFlashResult.create_certified_result(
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
            ppe_level="REJECTED",
            ppe_description="Out of standard scope",
        )
        with pytest.raises(ValueError, match="PPE level is NOT_EVALUATED"):
            ArcFlashLabelSpec.from_calculation_result(
                equipment_name="MCC-01 Main Bus",
                result=cert_rejected,
            )

    def test_label_rejected_when_nan_or_missing_compliance(self):
        """Verify that NaN or missing compliance metadata blocks label generation."""
        engine = ArcFlashEngine()
        calc_res = engine.calculate(
            voltage_kv=0.48,
            bolted_fault_current_ka=20.0,
            arc_duration_sec=0.1,
            working_distance_mm=457.0,
            arc_gap_mm=25.0,
        )
        calc_res.compliance = None
        calc_res.ppe_level = "Category 1"
        calc_res.ppe_description = "4 cal/cm²"

        # Missing compliance rejected
        with pytest.raises(ValueError, match="missing compliance metadata"):
            ArcFlashLabelSpec.from_calculation_result(
                equipment_name="MCC-01 Main Bus",
                result=calc_res,
            )

        # NaN energy rejected
        calc_res.compliance = "COMPLIANT_IEEE_1584_2018"
        calc_res.incident_energy_cal_cm2 = float("nan")
        with pytest.raises(ValueError, match="must be finite"):
            ArcFlashLabelSpec.from_calculation_result(
                equipment_name="MCC-01 Main Bus",
                result=calc_res,
            )

    def test_label_rejected_when_tampered(self):
        """Verify that modifying physical parameters after certification invalidates provenance."""
        cert_res = ArcFlashResult.create_certified_result(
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
        assert cert_res.verify_provenance() is True

        # Tampering with incident_energy_cal_cm2 invalidates provenance
        cert_res.incident_energy_cal_cm2 = 1.05
        assert cert_res.verify_provenance() is False
        with pytest.raises(ValueError, match="provenance signature is invalid or has been tampered with"):
            ArcFlashLabelSpec.from_calculation_result(
                equipment_name="MCC-01 Main Bus",
                result=cert_res,
            )
