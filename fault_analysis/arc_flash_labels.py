"""
Arc Flash Warning Label Generator per NFPA 70E and ANSI Z535
============================================================

Generates industrial-grade arc flash warning label specifications and layouts:
- Header: DANGER / WARNING based on incident energy (>40 cal/cm² or <=40 cal/cm²)
- Hazard & Risk Assessment details (Voltage, Incident Energy, Working Distance)
- Arc Flash Boundary (mm & inches)
- Limited & Restricted Approach Boundaries
- Required PPE Category and Description
- Upstream Protective Device Identification & Clearing Time
- PDF, SVG, and HTML label export formats
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict


@dataclass
class ArcFlashLabelSpec:
    """Specification of an Arc Flash Warning Label."""
    equipment_name: str
    voltage_kv: float
    bolted_fault_ka: float
    arc_flash_boundary_mm: float
    arc_flash_boundary_in: float
    incident_energy_cal_cm2: float
    working_distance_mm: float
    working_distance_in: float
    ppe_level: str
    ppe_description: str
    upstream_device: str = "Main Circuit Breaker"
    standard: str = "NFPA 70E / IEEE 1584-2018"
    is_danger: bool = False
    #: Owner round 4: set only for a result of the IEEE 1584-2018 reference path (incident energy
    #: method): the label then names the method and the governing case and prints no PPE category.
    reference: Dict[str, Any] | None = None
    governing_case: str | None = None

    @classmethod
    def from_reference_result(
        cls,
        equipment_name: str,
        result: Any,
        upstream_device: str = "",
    ) -> ArcFlashLabelSpec:
        """Label specification from a result of the IEEE 1584-2018 reference path.

        Incident energy and arc flash boundary only (incident energy method): no PPE category is
        printed. Refused while the reference path is closed and for anything that is not a
        reference result.
        """
        import math

        from engine.arc_flash_policy import (
            ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE,
            ArcFlashSimplifiedBlocked,
        )
        from fault_analysis.arc_flash_reference import (
            REFERENCE_METHOD,
            is_reference_arc_flash_result,
        )

        if not is_reference_arc_flash_result(result):
            raise ValueError(
                "Cannot generate an arc flash label: the result is not a result of the IEEE 1584-2018 "
                "reference path."
            )
        from engine.arc_flash_policy import arc_flash_results_withheld

        if arc_flash_results_withheld("arc_flash", result):
            raise ArcFlashSimplifiedBlocked(ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE)

        values = {
            "incident_energy": result["incident_energy_cal_cm2"],
            "arc_flash_boundary_mm": result["arc_flash_boundary_mm"],
            "voltage_kv": result["voltage_kv"],
            "bolted_fault_current_ka": result["bolted_fault_current_ka"],
            "working_distance_mm": result["working_distance_mm"],
            "arc_gap_mm": result["arc_gap_mm"],
        }
        for name, val in values.items():
            if val is None or not math.isfinite(float(val)) or float(val) <= 0.0:
                raise ValueError(f"Label generation blocked: {name} must be finite and positive (got {val}).")
        energy = float(values["incident_energy"])
        boundary_mm = float(values["arc_flash_boundary_mm"])
        reference = dict(result["reference"])
        return cls(
            equipment_name=equipment_name,
            voltage_kv=float(values["voltage_kv"]),
            bolted_fault_ka=float(values["bolted_fault_current_ka"]),
            arc_flash_boundary_mm=boundary_mm,
            arc_flash_boundary_in=boundary_mm / 25.4,
            incident_energy_cal_cm2=energy,
            working_distance_mm=float(values["working_distance_mm"]),
            working_distance_in=float(values["working_distance_mm"]) / 25.4,
            ppe_level="",
            ppe_description="",
            upstream_device=upstream_device,
            standard=REFERENCE_METHOD,
            is_danger=energy > 40.0,
            reference=reference,
            governing_case=str(result.get("governing_case") or ""),
        )

    @classmethod
    def from_calculation_result(
        cls,
        equipment_name: str,
        result: Dict[str, Any] | Any,
        upstream_device: str = "Main Circuit Breaker",
    ) -> ArcFlashLabelSpec:
        """Create a certified industrial label specification from an accredited certified result."""
        import math

        from fault_analysis.arc_flash_engine import CertifiedArcFlashResult

        # 1. Arbitrary dictionary data is strictly rejected as proof of certification
        if isinstance(result, dict):
            raise ValueError(
                "Cannot generate certified Arc Flash label: arbitrary dictionary data cannot prove "
                "engineering certification. An accredited certified solver result object is strictly required."
            )

        # 2. Check for missing or uncertified result object
        if not isinstance(result, CertifiedArcFlashResult):
            compliance = getattr(result, "compliance", "UNKNOWN")
            raise ValueError(
                f"Cannot generate certified Arc Flash label: calculation is marked {compliance}. "
                "Current solver is a simplified screening model (NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL) "
                "and cannot issue certified industrial labels or PPE selection."
            )

        # 3. Physical operands validation including mandatory arc_duration_sec
        energy = float(result.incident_energy_cal_cm2)
        boundary_mm = float(result.arc_flash_boundary_mm)
        voltage = float(result.voltage_kv)
        fault_ka = float(result.bolted_fault_current_ka)
        wd_mm = float(result.working_distance_mm)
        dur_val = getattr(result, "arc_duration_sec", None)
        if dur_val is None:
            raise ValueError("Label generation blocked: missing arc_duration_sec parameter.")
        duration_sec = float(dur_val)

        ppe = str(result.ppe_level)
        ppe_desc = str(result.ppe_description)
        standard = getattr(result, "standard", "NFPA 70E / IEEE 1584-2018")

        for name, val in [
            ("incident_energy", energy),
            ("arc_flash_boundary_mm", boundary_mm),
            ("voltage_kv", voltage),
            ("bolted_fault_ka", fault_ka),
            ("working_distance_mm", wd_mm),
            ("arc_duration_sec", duration_sec),
        ]:
            if val is None or not math.isfinite(val):
                raise ValueError(f"Label generation blocked: {name} must be finite (got {val}).")
            if val <= 0.0:
                raise ValueError(f"Label generation blocked: {name} must be strictly positive (got {val}).")

        if ppe.upper() in ("NOT_EVALUATED", "REJECTED", "NONE", "") or not ppe:
            raise ValueError("Cannot generate certified Arc Flash label: PPE level is NOT_EVALUATED.")

        if hasattr(result, "verify_provenance") and not result.verify_provenance():
            raise ValueError(
                "Cannot generate certified Arc Flash label: result provenance signature is invalid or has been tampered with."
            )

        is_danger = energy > 40.0 or ppe.upper() == "DANGER"
        return cls(
            equipment_name=equipment_name,
            voltage_kv=voltage,
            bolted_fault_ka=fault_ka,
            arc_flash_boundary_mm=boundary_mm,
            arc_flash_boundary_in=boundary_mm / 25.4,
            incident_energy_cal_cm2=energy,
            working_distance_mm=wd_mm,
            working_distance_in=wd_mm / 25.4,
            ppe_level=ppe,
            ppe_description=ppe_desc,
            upstream_device=upstream_device,
            standard=standard,
            is_danger=is_danger,
        )

    @classmethod
    def create_educational_screening_display(
        cls,
        equipment_name: str,
        result: Any,
        upstream_device: str = "Educational Demonstration",
    ) -> ArcFlashLabelSpec:
        """Create an educational-only display label with explicit non-compliant safety warnings."""
        import math

        if isinstance(result, dict):
            energy_val = result.get("incident_energy_cal_cm2", result.get("incident_energy_cal_per_cm2"))
            boundary_val = result.get("arc_flash_boundary_mm")
            volt_val = result.get("voltage_kv")
            fault_val = result.get("bolted_fault_current_ka")
            wd_val = result.get("working_distance_mm")
            dur_val = result.get("arc_duration_sec")
            ppe_val = result.get("ppe_level", "EDUCATIONAL")
            ppe_desc = str(result.get("ppe_description", "Educational screening only"))
        else:
            energy_val = getattr(result, "incident_energy_cal_cm2", None)
            boundary_val = getattr(result, "arc_flash_boundary_mm", None)
            volt_val = getattr(result, "voltage_kv", None)
            fault_val = getattr(result, "bolted_fault_current_ka", None)
            wd_val = getattr(result, "working_distance_mm", None)
            dur_val = getattr(result, "arc_duration_sec", None)
            ppe_val = getattr(result, "ppe_level", "EDUCATIONAL")
            ppe_desc = str(getattr(result, "ppe_description", "Educational screening only"))

        if dur_val is None:
            raise ValueError("Educational label blocked: missing arc_duration_sec parameter.")

        for name, raw_v in [
            ("incident_energy", energy_val),
            ("arc_flash_boundary_mm", boundary_val),
            ("voltage_kv", volt_val),
            ("bolted_fault_ka", fault_val),
            ("working_distance_mm", wd_val),
            ("arc_duration_sec", dur_val),
        ]:
            if raw_v is None:
                raise ValueError(f"Educational label blocked: missing required parameter '{name}'.")
            val = float(raw_v)
            if not math.isfinite(val):
                raise ValueError(f"Educational label blocked: {name} must be finite (got {val}).")
            if val <= 0.0:
                raise ValueError(f"Educational label blocked: {name} must be strictly positive (got {val}).")

        energy = float(energy_val)
        boundary_mm = float(boundary_val)
        voltage = float(volt_val)
        fault_ka = float(fault_val)
        wd_mm = float(wd_val)

        return cls(
            equipment_name=equipment_name,
            voltage_kv=voltage,
            bolted_fault_ka=fault_ka,
            arc_flash_boundary_mm=boundary_mm,
            arc_flash_boundary_in=boundary_mm / 25.4,
            incident_energy_cal_cm2=energy,
            working_distance_mm=wd_mm,
            working_distance_in=wd_mm / 25.4,
            ppe_level=str(ppe_val),
            ppe_description=ppe_desc,
            upstream_device=upstream_device,
            standard="EDUCATIONAL SCREENING (NON-COMPLIANT) — NOT FOR PPE SELECTION OR INDUSTRIAL USE",
            is_danger=energy > 40.0,
        )

    def to_svg(self) -> str:
        """Generate ANSI Z535 compliant SVG label markup."""
        header_color = "#D32F2F" if self.is_danger else "#F57C00"
        header_text = "DANGER" if self.is_danger else "WARNING"
        if self.reference is not None:
            commit = str(self.reference.get("commit") or "")[:7]
            ppe_line = (
                f'  <text x="20" y="178" font-size="12">IEEE 1584-2018 incident energy method (reference {commit}) — '
                f"governing case: {self.governing_case}; no PPE category assigned</text>"
            )
        else:
            ppe_line = f'  <text x="20" y="178" font-size="12">PPE Category: <tspan font-weight="bold">{self.ppe_level}</tspan> ({self.ppe_description})</text>'

        return f"""<svg width="400" height="260" viewBox="0 0 400 260" xmlns="http://www.w3.org/2000/svg" font-family="Arial, sans-serif">
  <!-- Border and Background -->
  <rect x="2" y="2" width="396" height="256" rx="8" fill="#FFFFFF" stroke="#000000" stroke-width="3"/>
  <!-- Header Bar -->
  <rect x="2" y="2" width="396" height="50" rx="6" fill="{header_color}"/>
  <text x="200" y="36" font-size="28" font-weight="bold" fill="#FFFFFF" text-anchor="middle">{header_text}</text>
  <text x="200" y="68" font-size="14" font-weight="bold" fill="#000000" text-anchor="middle">ARC FLASH &amp; SHOCK HAZARD</text>

  <!-- Hazard Parameters -->
  <line x1="10" y1="75" x2="390" y2="75" stroke="#CCCCCC" stroke-width="1.5"/>
  <text x="20" y="98" font-size="13" font-weight="bold">Equipment: {self.equipment_name}</text>
  <text x="20" y="118" font-size="12">Nominal Voltage: {self.voltage_kv:.2f} kV | Fault: {self.bolted_fault_ka:.1f} kA</text>
  <text x="20" y="138" font-size="12">Incident Energy: <tspan font-weight="bold" fill="{header_color}">{self.incident_energy_cal_cm2:.2f} cal/cm²</tspan> at {self.working_distance_in:.1f} in</text>
  <text x="20" y="158" font-size="12">Arc Flash Boundary: <tspan font-weight="bold">{self.arc_flash_boundary_in:.1f} in</tspan> ({self.arc_flash_boundary_mm:.0f} mm)</text>
  {ppe_line}

  <!-- Protection and Standard Footnote -->
  <line x1="10" y1="195" x2="390" y2="195" stroke="#CCCCCC" stroke-width="1.5"/>
  <text x="20" y="215" font-size="11" fill="#555555">Upstream Device: {self.upstream_device}</text>
  <text x="20" y="235" font-size="10" fill="#777777">Standard: {self.standard} | Generated by AhmedETAP</text>
</svg>"""

    def to_dict(self) -> Dict[str, Any]:
        """Convert label specification to dictionary."""
        return {
            "equipment_name": self.equipment_name,
            "header": "DANGER" if self.is_danger else "WARNING",
            "voltage_kv": self.voltage_kv,
            "bolted_fault_ka": self.bolted_fault_ka,
            "incident_energy_cal_cm2": self.incident_energy_cal_cm2,
            "working_distance_mm": self.working_distance_mm,
            "working_distance_in": self.working_distance_in,
            "arc_flash_boundary_mm": self.arc_flash_boundary_mm,
            "arc_flash_boundary_in": self.arc_flash_boundary_in,
            "ppe_level": self.ppe_level,
            "ppe_description": self.ppe_description,
            "upstream_device": self.upstream_device,
            "standard": self.standard,
            "reference": self.reference,
            "governing_case": self.governing_case,
        }
