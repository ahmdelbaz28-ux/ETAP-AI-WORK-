"""
tests/test_arc_flash_remediation_p0.py
---------------------------------------
P0 Arc Flash Remediation Tests (REV7 Forensic Release Gate).

Validates:
1. Removal of hardcoded development signing key fallback from all environments.
2. Missing ARC_FLASH_SIGNING_KEY prevents trusted signature without breaking educational calculation.
3. ArcFlashResult.create_certified_result() is permanently disabled.
4. Mutation of compliance or model_type to certified status is blocked.
5. Forged dictionaries and educational results cannot generate certified industrial labels.
6. arc_duration_sec is mandatory and strictly verified (rejects missing, 0.0, negative, NaN, Inf).
7. Preservation of existing educational numerical calculations.
8. Educational display labels require prominent non-compliant warning.
"""

from __future__ import annotations

import math
import os

import pytest

from fault_analysis.arc_flash_engine import (
    ArcFlashEngine,
    ArcFlashResult,
    _get_signing_key,
    compute_arc_flash_provenance,
)
from fault_analysis.arc_flash_labels import ArcFlashLabelSpec


class TestArcFlashSigningFallbackRemoved:
    """Requirement 1.1: Complete eradication of development signing key fallback."""

    @pytest.mark.parametrize("env_name", ["development", "testing", "staging", "production"])
    def test_no_signing_key_fallback_in_any_environment(self, monkeypatch, env_name):
        monkeypatch.setenv("ENVIRONMENT", env_name)
        monkeypatch.setenv("ENV", env_name)
        monkeypatch.setenv("APP_ENV", env_name)
        monkeypatch.delenv("ARC_FLASH_SIGNING_KEY", raising=False)

        # Must raise ValueError and NEVER return b"ahmedetap-dev-testing-ephemeral-key"
        with pytest.raises(ValueError, match="ARC_FLASH_SIGNING_KEY must be configured"):
            _get_signing_key()

        with pytest.raises(ValueError, match="ARC_FLASH_SIGNING_KEY must be configured"):
            compute_arc_flash_provenance(
                model_type="simplified_empirical",
                compliance="NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
                incident_energy=2.5,
                voltage_kv=0.48,
                bolted_fault_ka=20.0,
                working_distance_mm=457.0,
                ppe_level="Category 1",
                arc_duration_sec=0.1,
            )

    def test_missing_key_allows_educational_calculation_without_signature(self, monkeypatch):
        """When ARC_FLASH_SIGNING_KEY is absent, educational calculation proceeds but has empty provenance_hash."""
        monkeypatch.delenv("ARC_FLASH_SIGNING_KEY", raising=False)
        engine = ArcFlashEngine()
        res = engine.calculate(
            voltage_kv=0.48,
            bolted_fault_current_ka=20.0,
            arc_duration_sec=0.1,
            working_distance_mm=457.0,
            arc_gap_mm=25.0,
        )
        assert isinstance(res, ArcFlashResult)
        assert res.incident_energy_cal_cm2 > 0.0
        assert res.provenance_hash == ""
        assert res.verify_provenance() is False

    def test_explicit_test_secret_allows_provenance_signing(self, monkeypatch):
        """HMAC tests must inject an explicit test secret, never relying on a shared fallback."""
        monkeypatch.setenv("ARC_FLASH_SIGNING_KEY", "injected-explicit-test-secret-key-12345")
        sig = compute_arc_flash_provenance(
            model_type="simplified_empirical",
            compliance="NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
            incident_energy=2.5,
            voltage_kv=0.48,
            bolted_fault_ka=20.0,
            working_distance_mm=457.0,
            ppe_level="Category 1",
            arc_duration_sec=0.1,
        )
        assert isinstance(sig, str)
        assert len(sig) == 64  # SHA256 hex


class TestArcFlashCertificationClosure:
    """Requirement 1.2: Close create_certified_result and block caller elevation to certified."""

    def test_create_certified_result_permanently_disabled(self):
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

    def test_instantiating_arc_flash_result_with_certified_compliance_blocked(self):
        with pytest.raises(ValueError, match="strictly prohibited"):
            ArcFlashResult(
                incident_energy_cal_cm2=3.85,
                incident_energy_at_full_arc_current=3.85,
                incident_energy_at_reduced_arc_current=3.20,
                arc_flash_boundary_mm=1250.0,
                arc_flash_boundary_in=49.2,
                arc_current_ka=14.5,
                reduced_arc_current_ka=12.2,
                method="IEEE 1584-2018",
                electrode_configuration="VCB",
                enclosure_type="box",
                ppe_level="Category 1",
                ppe_description="4 cal/cm²",
                voltage_kv=0.48,
                bolted_fault_current_ka=20.0,
                arc_duration_sec=0.1,
                working_distance_mm=457.0,
                compliance="COMPLIANT_IEEE_1584_2018",
                model_type="simplified_empirical",
            )

    def test_instantiating_arc_flash_result_with_certified_model_type_blocked(self):
        with pytest.raises(ValueError, match="strictly prohibited"):
            ArcFlashResult(
                incident_energy_cal_cm2=3.85,
                incident_energy_at_full_arc_current=3.85,
                incident_energy_at_reduced_arc_current=3.20,
                arc_flash_boundary_mm=1250.0,
                arc_flash_boundary_in=49.2,
                arc_current_ka=14.5,
                reduced_arc_current_ka=12.2,
                method="IEEE 1584-2018",
                electrode_configuration="VCB",
                enclosure_type="box",
                ppe_level="Category 1",
                ppe_description="4 cal/cm²",
                voltage_kv=0.48,
                bolted_fault_current_ka=20.0,
                arc_duration_sec=0.1,
                working_distance_mm=457.0,
                compliance="NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
                model_type="certified_ieee_1584_2018",
            )

    def test_mutating_arc_flash_result_compliance_blocked(self):
        engine = ArcFlashEngine()
        res = engine.calculate(
            voltage_kv=0.48,
            bolted_fault_current_ka=20.0,
            arc_duration_sec=0.1,
            working_distance_mm=457.0,
            arc_gap_mm=25.0,
        )
        with pytest.raises(ValueError, match="Modification of compliance"):
            res.compliance = "COMPLIANT_IEEE_1584_2018"

        with pytest.raises(ValueError, match="Modification of model_type"):
            res.model_type = "certified_ieee_1584_2018"


class TestArcFlashCertifiedLabelClosure:
    """Requirement 1.3: Closure of Dict-based and educational certified labels."""

    def test_arbitrary_dict_rejected_for_certified_label(self):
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
            "provenance_hash": "a" * 64,
        }
        with pytest.raises(ValueError, match="arbitrary dictionary data cannot prove engineering certification"):
            ArcFlashLabelSpec.from_calculation_result("MCC-01", forged_dict)

    def test_educational_engine_result_rejected_for_certified_label(self):
        engine = ArcFlashEngine()
        calc_res = engine.calculate(
            voltage_kv=0.48,
            bolted_fault_current_ka=20.0,
            arc_duration_sec=0.1,
            working_distance_mm=457.0,
            arc_gap_mm=25.0,
        )
        with pytest.raises(ValueError, match="NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"):
            ArcFlashLabelSpec.from_calculation_result("MCC-01", calc_res)

    def test_educational_display_label_generates_with_warning(self):
        engine = ArcFlashEngine()
        calc_res = engine.calculate(
            voltage_kv=0.48,
            bolted_fault_current_ka=20.0,
            arc_duration_sec=0.1,
            working_distance_mm=457.0,
            arc_gap_mm=25.0,
        )
        ed_label = ArcFlashLabelSpec.create_educational_screening_display("MCC-01", calc_res)
        assert ed_label.equipment_name == "MCC-01"
        assert "EDUCATIONAL" in ed_label.standard
        svg = ed_label.to_svg()
        assert "WARNING" in svg


class TestArcDurationValidation:
    """Requirement 1.4: Strict physical validation of arc_duration_sec."""

    @pytest.mark.parametrize("bad_dur", [0.0, -0.05, -1.0, float("nan"), float("inf"), float("-inf")])
    def test_engine_rejects_non_positive_and_non_finite_duration(self, bad_dur):
        engine = ArcFlashEngine()
        with pytest.raises(ValueError):
            engine.calculate(
                voltage_kv=0.48,
                bolted_fault_current_ka=20.0,
                arc_duration_sec=bad_dur,
                working_distance_mm=457.0,
                arc_gap_mm=25.0,
            )

    def test_arc_flash_result_rejects_non_positive_duration(self):
        with pytest.raises(ValueError, match="arc_duration_sec must be strictly positive"):
            ArcFlashResult(
                incident_energy_cal_cm2=3.85,
                incident_energy_at_full_arc_current=3.85,
                incident_energy_at_reduced_arc_current=3.20,
                arc_flash_boundary_mm=1250.0,
                arc_flash_boundary_in=49.2,
                arc_current_ka=14.5,
                reduced_arc_current_ka=12.2,
                method="Simplified",
                electrode_configuration="VCB",
                enclosure_type="box",
                ppe_level="Category 1",
                ppe_description="4 cal/cm²",
                voltage_kv=0.48,
                bolted_fault_current_ka=20.0,
                arc_duration_sec=0.0,  # 0.0 must be rejected
                working_distance_mm=457.0,
            )

    def test_arc_flash_result_rejects_nan_duration(self):
        with pytest.raises(ValueError, match="arc_duration_sec must be a finite number"):
            ArcFlashResult(
                incident_energy_cal_cm2=3.85,
                incident_energy_at_full_arc_current=3.85,
                incident_energy_at_reduced_arc_current=3.20,
                arc_flash_boundary_mm=1250.0,
                arc_flash_boundary_in=49.2,
                arc_current_ka=14.5,
                reduced_arc_current_ka=12.2,
                method="Simplified",
                electrode_configuration="VCB",
                enclosure_type="box",
                ppe_level="Category 1",
                ppe_description="4 cal/cm²",
                voltage_kv=0.48,
                bolted_fault_current_ka=20.0,
                arc_duration_sec=float("nan"),
                working_distance_mm=457.0,
            )

    def test_educational_label_rejects_missing_or_non_positive_duration(self):
        with pytest.raises(ValueError, match="arc_duration_sec"):
            ArcFlashLabelSpec.create_educational_screening_display(
                "MCC-01",
                {
                    "incident_energy_cal_cm2": 3.85,
                    "arc_flash_boundary_mm": 1250.0,
                    "voltage_kv": 0.48,
                    "bolted_fault_current_ka": 20.0,
                    "working_distance_mm": 457.0,
                },
            )

        with pytest.raises(ValueError, match="arc_duration_sec"):
            ArcFlashLabelSpec.create_educational_screening_display(
                "MCC-01",
                {
                    "incident_energy_cal_cm2": 3.85,
                    "arc_flash_boundary_mm": 1250.0,
                    "voltage_kv": 0.48,
                    "bolted_fault_current_ka": 20.0,
                    "working_distance_mm": 457.0,
                    "arc_duration_sec": 0.0,
                },
            )
