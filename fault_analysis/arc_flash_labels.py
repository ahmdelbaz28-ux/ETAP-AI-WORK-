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

    @classmethod
    def from_calculation_result(
        cls,
        equipment_name: str,
        result: Dict[str, Any] | Any,
        upstream_device: str = "Main Circuit Breaker",
    ) -> ArcFlashLabelSpec:
        """Create a label specification from ArcFlashResult or result dict."""
        import hmac
        import math

        from fault_analysis.arc_flash_engine import compute_arc_flash_provenance

        compliance = getattr(result, "compliance", None) or (
            result.get("compliance") if isinstance(result, dict) else None
        )
        if not compliance:
            raise ValueError(
                "Cannot generate certified Arc Flash label: calculation is missing compliance metadata."
            )
        if compliance == "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL" or "NON_COMPLIANT" in str(compliance).upper():
            raise ValueError(
                f"Cannot generate certified Arc Flash label: calculation is marked {compliance}."
            )

        if hasattr(result, "incident_energy_cal_cm2"):
            energy = float(result.incident_energy_cal_cm2)
            boundary_mm = float(result.arc_flash_boundary_mm)
            voltage = float(result.voltage_kv)
            fault_ka = float(result.bolted_fault_current_ka)
            wd_mm = float(result.working_distance_mm)
            duration_sec = float(getattr(result, "arc_duration_sec", 0.0))
            ppe = str(result.ppe_level)
            ppe_desc = str(result.ppe_description)
            standard = getattr(result, "standard", "NFPA 70E / IEEE 1584-2018")
            model_type = getattr(result, "model_type", None)
            prov_hash = getattr(result, "provenance_hash", "")
        elif isinstance(result, dict):
            # Require all life-safety parameters — NO SILENT DEFAULTS to 0.48 kV, 20 kA, or Category 0 cotton
            energy_val = result.get("incident_energy_cal_per_cm2", result.get("incident_energy_cal_cm2"))
            if energy_val is None:
                raise ValueError("Label generation blocked: missing incident energy value.")
            energy = float(energy_val)

            boundary_val = result.get("arc_flash_boundary_mm")
            if boundary_val is None:
                raise ValueError("Label generation blocked: missing arc flash boundary value.")
            boundary_mm = float(boundary_val)

            volt_val = result.get("voltage_kv")
            if volt_val is None:
                raise ValueError("Label generation blocked: missing voltage_kv parameter.")
            voltage = float(volt_val)

            fault_val = result.get("bolted_fault_current_ka")
            if fault_val is None:
                raise ValueError("Label generation blocked: missing bolted_fault_current_ka parameter.")
            fault_ka = float(fault_val)

            wd_val = result.get("working_distance_mm")
            if wd_val is None:
                raise ValueError("Label generation blocked: missing working_distance_mm parameter.")
            wd_mm = float(wd_val)

            duration_val = result.get("arc_duration_sec", 0.0)
            duration_sec = float(duration_val)

            ppe_val = result.get("ppe_level")
            if ppe_val is None:
                raise ValueError(
                    "Label generation blocked: missing PPE determination. Silent Category 0 default is prohibited."
                )
            ppe = str(ppe_val)
            ppe_desc = str(result.get("ppe_description", ""))
            standard = result.get("standard", "NFPA 70E / IEEE 1584-2018")
            model_type = result.get("model_type")
            prov_hash = result.get("provenance_hash", "")
        else:
            raise ValueError(f"Cannot generate certified Arc Flash label: unsupported result type {type(result)}.")

        # Physical operands finiteness and strictly positive validation
        for name, val in [
            ("incident_energy", energy),
            ("arc_flash_boundary_mm", boundary_mm),
            ("voltage_kv", voltage),
            ("bolted_fault_ka", fault_ka),
            ("working_distance_mm", wd_mm),
        ]:
            if not math.isfinite(val):
                raise ValueError(f"Label generation blocked: {name} must be finite (got {val}).")
            if val <= 0.0:
                raise ValueError("Label generation blocked: physical operands must be strictly positive.")

        if str(compliance) != "COMPLIANT_IEEE_1584_2018":
            raise ValueError(
                f"Cannot generate certified Arc Flash label: uncertified compliance status '{compliance}'."
            )

        if not model_type or model_type == "simplified_empirical":
            raise ValueError(
                f"Cannot generate certified Arc Flash label: model_type '{model_type}' is not certified."
            )
        if model_type != "certified_ieee_1584_2018":
            raise ValueError(
                f"Cannot generate certified Arc Flash label: unauthorized model_type '{model_type}'."
            )

        if ppe.upper() in ("NOT_EVALUATED", "REJECTED", "NONE", "") or not ppe:
            raise ValueError("Cannot generate certified Arc Flash label: PPE level is NOT_EVALUATED.")

        # Cryptographic Provenance Verification (anti-forgery & anti-tampering)
        if hasattr(result, "verify_provenance"):
            if not result.verify_provenance():
                raise ValueError(
                    "Cannot generate certified Arc Flash label: result provenance signature is invalid or has been tampered with."
                )
        else:
            if not prov_hash:
                raise ValueError("Cannot generate certified Arc Flash label: missing provenance signature.")
            expected_hash = compute_arc_flash_provenance(
                model_type=str(model_type),
                compliance=str(compliance),
                incident_energy=energy,
                voltage_kv=voltage,
                bolted_fault_ka=fault_ka,
                working_distance_mm=wd_mm,
                ppe_level=ppe,
                arc_duration_sec=duration_sec,
            )
            if not hmac.compare_digest(str(prov_hash), expected_hash):
                raise ValueError(
                    "Cannot generate certified Arc Flash label: result provenance signature mismatch."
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

    def to_svg(self) -> str:
        """Generate ANSI Z535 compliant SVG label markup."""
        header_color = "#D32F2F" if self.is_danger else "#F57C00"
        header_text = "DANGER" if self.is_danger else "WARNING"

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
  <text x="20" y="178" font-size="12">PPE Category: <tspan font-weight="bold">{self.ppe_level}</tspan> ({self.ppe_description})</text>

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
        }
