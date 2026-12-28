"""
AhmedETAP - Earth Grid Design Agent
=======================================================
Substation ground grid design and safety verification per IEEE 80.

Capabilities:
- Ground grid design (mesh voltage, step voltage, touch voltage)
- Soil resistivity analysis (two-layer model)
- Safety verification against allowable body current limits
- Grid configuration optimization

Standards:
- IEEE 80-2013: Guide for Safety in AC Substation Grounding
- IEEE 81: Guide for Measuring Earth Resistivity
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, Optional

UTC = timezone.utc  # noqa: UP017

import numpy as np

from .orchestrator import AgentResult, AgentStatus, BaseAgent, EngineeringTask, StudyType

logger = logging.getLogger(__name__)


def evaluate_earth_grid_safety(data: Any) -> Dict[str, Any]:
    """Authoritative, unified IEEE 80-2013 safety evaluator for Earth Grid.

    Mandates all 5 finite, strictly positive operands:
    1. E_mesh_V > 0
    2. E_touch_allowable_V > 0
    3. E_touch_perimeter_V > 0
    4. E_step_V > 0
    5. E_step_allowable_V > 0

    Extracts operands using explicit None checks (never truthiness/or chains).
    Detects and rejects conflicting values between nested and top-level paths.
    Rejects boolean values as numerical operands (True is never 1.0 V).
    During duplicate-source conflict detection, rejects any non-finite candidate value (e.g. NaN/Inf).
    Recalculates all three comparisons:
    - E_mesh_safe: E_mesh_V <= E_touch_allowable_V
    - E_touch_safe: E_touch_perimeter_V <= E_touch_allowable_V
    - E_step_safe: E_step_V <= E_step_allowable_V
    Never trusts caller-supplied comparison booleans or forged statuses.
    """
    if not isinstance(data, dict):
        return {
            "valid": False,
            "reason": f"Expected dict output, got {type(data).__name__}",
            "safety_status": "NOT_EVALUATED",
            "validation_category": "UNVERIFIED",
            "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
            "actual_values": None,
            "actual_comparison_outcomes": None,
        }

    # Helper: float conversion or None (rejecting booleans and non-finites)
    def _to_float_or_none(v: Any) -> Optional[float]:
        if v is None or isinstance(v, bool):
            return None
        try:
            f = float(v)
            return f if math.isfinite(f) else None
        except (ValueError, TypeError):
            return None

    # Helper: extract with explicit None checks, boolean rejection, non-finite rejection, and conflict detection
    def _extract_field(candidates: list[tuple[str, Any]]) -> tuple[Any, Optional[str]]:
        present = [(name, val) for name, val in candidates if val is not None]
        if not present:
            return None, None

        parsed_candidates: list[tuple[str, Any, float]] = []
        for name, val in present:
            if isinstance(val, bool):
                return None, f"Invalid boolean type detected for field {name}: {val}"
            try:
                f = float(val)
            except (ValueError, TypeError):
                return None, f"Malformed non-numeric value for field {name}: {val}"
            if not math.isfinite(f):
                return None, f"Non-finite candidate value ({val}) detected for field {name}"
            parsed_candidates.append((name, val, f))

        if len(parsed_candidates) > 1:
            first_name, first_val, f1 = parsed_candidates[0]
            for other_name, other_val, f2 in parsed_candidates[1:]:
                if abs(f1 - f2) > 1e-3:
                    return None, f"Conflicting values detected for field: {first_name}={first_val} vs {other_name}={other_val}"

        return present[0][1], None

    # Extraction with canonical source paths across all available containers
    gd = data.get("grid_design") if isinstance(data.get("grid_design"), dict) else {}
    top_mv = data.get("mesh_voltage") if isinstance(data.get("mesh_voltage"), dict) else {}
    gd_mv = gd.get("mesh_voltage") if isinstance(gd.get("mesh_voltage"), dict) else {}

    top_tv = data.get("touch_voltage") if isinstance(data.get("touch_voltage"), dict) else {}
    gd_tv = gd.get("touch_voltage") if isinstance(gd.get("touch_voltage"), dict) else {}

    top_sv = data.get("step_voltage") if isinstance(data.get("step_voltage"), dict) else {}
    gd_sv = gd.get("step_voltage") if isinstance(gd.get("step_voltage"), dict) else {}

    top_al = data.get("allowable_limits") if isinstance(data.get("allowable_limits"), dict) else {}
    gd_al = gd.get("allowable_limits") if isinstance(gd.get("allowable_limits"), dict) else {}
    if not top_al and not gd_al and isinstance(data.get("safety_verification"), dict):
        top_al = data["safety_verification"].get("allowable_limits", {})

    mesh_candidates = [
        ("data.mesh_voltage.E_mesh_V", top_mv.get("E_mesh_V")),
        ("data.grid_design.mesh_voltage.E_mesh_V", gd_mv.get("E_mesh_V")),
        ("data.mesh_voltage.mesh_voltage_v", top_mv.get("mesh_voltage_v")),
        ("data.grid_design.mesh_voltage.mesh_voltage_v", gd_mv.get("mesh_voltage_v")),
        ("data.E_mesh_V", data.get("E_mesh_V")),
        ("data.mesh_voltage_v", data.get("mesh_voltage_v")),
    ]
    e_mesh_raw, conflict_mesh = _extract_field(mesh_candidates)

    touch_allow_candidates = [
        ("data.allowable_limits.E_touch_allowable_V", top_al.get("E_touch_allowable_V")),
        ("data.grid_design.allowable_limits.E_touch_allowable_V", gd_al.get("E_touch_allowable_V")),
        ("data.mesh_voltage.E_touch_allowable_V", top_mv.get("E_touch_allowable_V")),
        ("data.grid_design.mesh_voltage.E_touch_allowable_V", gd_mv.get("E_touch_allowable_V")),
        ("data.E_touch_allowable_V", data.get("E_touch_allowable_V")),
        ("data.allowable_touch_voltage_v", data.get("allowable_touch_voltage_v")),
    ]
    touch_allow_raw, conflict_touch_allow = _extract_field(touch_allow_candidates)

    touch_perim_candidates = [
        ("data.touch_voltage.E_touch_perimeter_V", top_tv.get("E_touch_perimeter_V")),
        ("data.grid_design.touch_voltage.E_touch_perimeter_V", gd_tv.get("E_touch_perimeter_V")),
        ("data.touch_voltage.E_touch_V", top_tv.get("E_touch_V")),
        ("data.grid_design.touch_voltage.E_touch_V", gd_tv.get("E_touch_V")),
        ("data.E_touch_perimeter_V", data.get("E_touch_perimeter_V")),
        ("data.E_touch_V", data.get("E_touch_V")),
    ]
    e_touch_raw, conflict_touch = _extract_field(touch_perim_candidates)

    step_candidates = [
        ("data.step_voltage.E_step_V", top_sv.get("E_step_V")),
        ("data.grid_design.step_voltage.E_step_V", gd_sv.get("E_step_V")),
        ("data.step_voltage.step_voltage_v", top_sv.get("step_voltage_v")),
        ("data.grid_design.step_voltage.step_voltage_v", gd_sv.get("step_voltage_v")),
        ("data.E_step_V", data.get("E_step_V")),
        ("data.step_voltage_v", data.get("step_voltage_v")),
    ]
    e_step_raw, conflict_step = _extract_field(step_candidates)

    step_allow_candidates = [
        ("data.allowable_limits.E_step_allowable_V", top_al.get("E_step_allowable_V")),
        ("data.grid_design.allowable_limits.E_step_allowable_V", gd_al.get("E_step_allowable_V")),
        ("data.step_voltage.E_step_allowable_V", top_sv.get("E_step_allowable_V")),
        ("data.grid_design.step_voltage.E_step_allowable_V", gd_sv.get("E_step_allowable_V")),
        ("data.E_step_allowable_V", data.get("E_step_allowable_V")),
        ("data.allowable_step_voltage_v", data.get("allowable_step_voltage_v")),
    ]
    step_allow_raw, conflict_step_allow = _extract_field(step_allow_candidates)

    initial_actual_vals = {
        "e_mesh_v": _to_float_or_none(e_mesh_raw),
        "e_touch_allowable_v": _to_float_or_none(touch_allow_raw),
        "e_touch_perimeter_v": _to_float_or_none(e_touch_raw),
        "e_step_v": _to_float_or_none(e_step_raw),
        "e_step_allowable_v": _to_float_or_none(step_allow_raw),
        "safety_status": "NOT_EVALUATED",
    }

    any_conflict = conflict_mesh or conflict_touch_allow or conflict_touch or conflict_step or conflict_step_allow
    if any_conflict:
        return {
            "valid": False,
            "reason": any_conflict,
            "safety_status": "NOT_EVALUATED",
            "validation_category": "UNVERIFIED",
            "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
            "actual_values": initial_actual_vals,
            "actual_comparison_outcomes": None,
        }

    missing_params = []
    if e_mesh_raw is None:
        missing_params.append("E_mesh_V")
    if touch_allow_raw is None:
        missing_params.append("E_touch_allowable_V")
    if e_touch_raw is None:
        missing_params.append("E_touch_perimeter_V")
    if e_step_raw is None:
        missing_params.append("E_step_V")
    if step_allow_raw is None:
        missing_params.append("E_step_allowable_V")

    if missing_params:
        return {
            "valid": False,
            "reason": f"Missing required safety parameter(s) for IEEE 80 safety verification: {', '.join(missing_params)}",
            "safety_status": "NOT_EVALUATED",
            "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
            "validation_category": "UNVERIFIED",
            "actual_values": initial_actual_vals,
            "actual_comparison_outcomes": None,
        }

    # Explicit None extraction and conflict detection for grounding conductor length
    l_eff_candidates = [
        ("data.mesh_voltage.L_effective_m", top_mv.get("L_effective_m")),
        ("data.grid_design.mesh_voltage.L_effective_m", gd_mv.get("L_effective_m")),
        ("data.grid_design.L_effective_m", gd.get("L_effective_m") if isinstance(gd, dict) else None),
        ("data.L_effective_m", data.get("L_effective_m")),
    ]
    l_eff_raw, conflict_l_eff = _extract_field(l_eff_candidates)
    if conflict_l_eff:
        return {
            "valid": False,
            "reason": conflict_l_eff,
            "safety_status": "NOT_EVALUATED",
            "validation_category": "UNVERIFIED",
            "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
            "actual_values": initial_actual_vals,
            "actual_comparison_outcomes": None,
        }

    l_tot_candidates = [
        ("data.mesh_voltage.L_total_conductor_m", top_mv.get("L_total_conductor_m")),
        ("data.grid_design.mesh_voltage.L_total_conductor_m", gd_mv.get("L_total_conductor_m")),
        ("data.grid_design.L_total_conductor_m", gd.get("L_total_conductor_m") if isinstance(gd, dict) else None),
        ("data.L_total_conductor_m", data.get("L_total_conductor_m")),
    ]
    l_tot_raw, conflict_l_tot = _extract_field(l_tot_candidates)
    if conflict_l_tot:
        return {
            "valid": False,
            "reason": conflict_l_tot,
            "safety_status": "NOT_EVALUATED",
            "validation_category": "UNVERIFIED",
            "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
            "actual_values": initial_actual_vals,
            "actual_comparison_outcomes": None,
        }

    for name, val in [("L_effective_m", l_eff_raw), ("L_total_conductor_m", l_tot_raw)]:
        if val is not None:
            if isinstance(val, bool):
                return {
                    "valid": False,
                    "reason": f"Boolean value forbidden for grounding conductor length ({name}): {val}",
                    "safety_status": "NOT_EVALUATED",
                    "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
                    "validation_category": "UNVERIFIED",
                    "actual_values": initial_actual_vals,
                    "actual_comparison_outcomes": None,
                }
            try:
                l_f = float(val)
                if not math.isfinite(l_f) or l_f <= 0:
                    return {
                        "valid": False,
                        "reason": f"Invalid grounding conductor length ({name}): {val}",
                        "safety_status": "NOT_EVALUATED",
                        "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
                        "validation_category": "UNVERIFIED",
                        "actual_values": initial_actual_vals,
                        "actual_comparison_outcomes": None,
                    }
            except (ValueError, TypeError):
                return {
                    "valid": False,
                    "reason": f"Invalid grounding conductor length ({name}): {val}",
                    "safety_status": "NOT_EVALUATED",
                    "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
                    "validation_category": "UNVERIFIED",
                    "actual_values": initial_actual_vals,
                    "actual_comparison_outcomes": None,
                }

    raw_dict = {
        "E_mesh_V": e_mesh_raw,
        "E_touch_allowable_V": touch_allow_raw,
        "E_touch_perimeter_V": e_touch_raw,
        "E_step_V": e_step_raw,
        "E_step_allowable_V": step_allow_raw,
    }
    float_vals: dict[str, float] = {}
    for name, raw_v in raw_dict.items():
        if isinstance(raw_v, bool):
            return {
                "valid": False,
                "reason": f"Boolean value forbidden as engineering numerical operand for {name}: {raw_v}",
                "safety_status": "NOT_EVALUATED",
                "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
                "validation_category": "UNVERIFIED",
                "actual_values": initial_actual_vals,
                "actual_comparison_outcomes": None,
            }
        try:
            val_f = float(raw_v)
        except (ValueError, TypeError) as exc:
            return {
                "valid": False,
                "reason": f"Malformed non-numeric safety parameter {name} in earth grid output: {exc}",
                "safety_status": "NOT_EVALUATED",
                "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
                "validation_category": "UNVERIFIED",
                "actual_values": initial_actual_vals,
                "actual_comparison_outcomes": None,
            }
        if not math.isfinite(val_f):
            return {
                "valid": False,
                "reason": f"Non-finite safety parameter {name}: {val_f}",
                "safety_status": "NOT_EVALUATED",
                "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
                "validation_category": "UNVERIFIED",
                "actual_values": initial_actual_vals,
                "actual_comparison_outcomes": None,
            }
        if val_f <= 0.0:
            return {
                "valid": False,
                "reason": f"Physically invalid non-positive value for {name}: {val_f:.2f}V (must be > 0.0)",
                "safety_status": "NOT_EVALUATED",
                "compliance": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
                "validation_category": "UNVERIFIED",
                "actual_values": initial_actual_vals,
                "actual_comparison_outcomes": None,
            }
        float_vals[name] = val_f

    e_mesh_f = float_vals["E_mesh_V"]
    touch_allow_f = float_vals["E_touch_allowable_V"]
    e_touch_f = float_vals["E_touch_perimeter_V"]
    e_step_f = float_vals["E_step_V"]
    step_allow_f = float_vals["E_step_allowable_V"]

    mesh_safe = (e_mesh_f <= touch_allow_f)
    touch_safe = (e_touch_f <= touch_allow_f)
    step_safe = (e_step_f <= step_allow_f)

    actual_vals = {
        "e_mesh_v": round(e_mesh_f, 2),
        "e_touch_allowable_v": round(touch_allow_f, 2),
        "e_touch_perimeter_v": round(e_touch_f, 2),
        "e_step_v": round(e_step_f, 2),
        "e_step_allowable_v": round(step_allow_f, 2),
        "actual_comparison_outcomes": {
            "e_mesh_safe": mesh_safe,
            "e_touch_safe": touch_safe,
            "e_step_safe": step_safe,
        },
    }

    violations = []
    if not mesh_safe:
        violations.append(f"Mesh voltage {e_mesh_f:.2f}V exceeds allowable touch voltage {touch_allow_f:.2f}V")
    if not touch_safe:
        violations.append(f"Actual perimeter touch voltage {e_touch_f:.2f}V exceeds allowable touch voltage {touch_allow_f:.2f}V")
    if not step_safe:
        violations.append(f"Actual step voltage {e_step_f:.2f}V exceeds allowable step voltage {step_allow_f:.2f}V")

    if violations:
        actual_vals["safety_status"] = "UNSAFE_LIMITS_EXCEEDED"
        return {
            "valid": False,
            "reason": "; ".join(violations),
            "safety_status": "UNSAFE_LIMITS_EXCEEDED",
            "compliance": "NON_COMPLIANT_SAFETY_VIOLATION",
            "validation_category": "REJECTED_SAFETY_VIOLATION",
            "actual_values": actual_vals,
            "actual_comparison_outcomes": actual_vals["actual_comparison_outcomes"],
            "e_mesh_v": round(e_mesh_f, 2),
            "e_touch_allowable_v": round(touch_allow_f, 2),
            "e_touch_perimeter_v": round(e_touch_f, 2),
            "e_step_v": round(e_step_f, 2),
            "e_step_allowable_v": round(step_allow_f, 2),
        }

    reported_safety_status = data.get("safety_status") or (
        data.get("safety_verification", {}).get("safety_status")
        if isinstance(data.get("safety_verification"), dict)
        else None
    ) or (
        data.get("grid_design", {}).get("safety", {}).get("safety_status")
        if isinstance(data.get("grid_design"), dict)
        else None
    )
    if reported_safety_status == "UNSAFE_LIMITS_EXCEEDED":
        actual_vals["safety_status"] = "UNSAFE_LIMITS_EXCEEDED"
        return {
            "valid": False,
            "reason": "Explicit UNSAFE_LIMITS_EXCEEDED reported by solver/verification engine",
            "safety_status": "UNSAFE_LIMITS_EXCEEDED",
            "compliance": "NON_COMPLIANT_SAFETY_VIOLATION",
            "validation_category": "UNVERIFIED",
            "actual_values": actual_vals,
            "actual_comparison_outcomes": actual_vals["actual_comparison_outcomes"],
            "e_mesh_v": round(e_mesh_f, 2),
            "e_touch_allowable_v": round(touch_allow_f, 2),
            "e_touch_perimeter_v": round(e_touch_f, 2),
            "e_step_v": round(e_step_f, 2),
            "e_step_allowable_v": round(step_allow_f, 2),
        }

    actual_vals["safety_status"] = "SAFETY_LIMITS_CHECK_PASSED"
    return {
        "valid": True,
        "reason": "All 5 safety parameters verified; mesh, touch, and step voltages are within IEEE 80 allowable limits.",
        "safety_status": "SAFETY_LIMITS_CHECK_PASSED",
        "compliance": "SAFETY_LIMITS_CHECK_PASSED",
        "validation_category": "VERIFIED_CANONICAL",
        "evidence_category": "ENGINEERING_INVARIANTS_PASS",
        "actual_values": actual_vals,
        "actual_comparison_outcomes": actual_vals["actual_comparison_outcomes"],
        "e_mesh_v": round(e_mesh_f, 2),
        "e_touch_allowable_v": round(touch_allow_f, 2),
        "e_touch_perimeter_v": round(e_touch_f, 2),
        "e_step_v": round(e_step_f, 2),
        "e_step_allowable_v": round(step_allow_f, 2),
    }


class EarthGridAgent(BaseAgent):
    """
    Earth Grid Design and Safety Verification Agent (IEEE 80).

    Implements the IEEE 80 methodology for substation grounding design,
    including:

    - Mesh voltage calculation (worst-case touch voltage within the grid)
    - Step voltage calculation (worst-case voltage across a person's stride)
    - Touch voltage calculation (hand-to-feet voltage at grid perimeter)
    - Allowable voltage limits based on body weight and fault duration
    - Soil resistivity analysis with two-layer model support
    - Safety verification against IEEE 80 criteria

    Key formulas (IEEE 80-2013):

    Allowable touch voltage:
        E_touch = (1000 + 1.5 ρ_s C_s) × 0.157 / √t_s

    Allowable step voltage:
        E_step = (1000 + 6.0 ρ_s C_s) × 0.157 / √t_s

    where ρ_s is surface layer resistivity, C_s is the surface layer
    derating factor, and t_s is the shock duration in seconds.
    """

    prompt_handle = "earth_grid_agent"

    def __init__(self) -> None:
        super().__init__("EarthGridAgent")
        self.standards = ["IEEE 80-2013", "IEEE 81-2012"]

    # ------------------------------------------------------------------
    # Surface layer derating factor
    # ------------------------------------------------------------------

    @staticmethod
    def _surface_derating_factor(rho_s: float, rho_b: float, hs: float) -> float:
        """
        Compute surface layer derating factor C_s per IEEE 80 Eq. 27.

        Parameters
        ----------
        rho_s : float
            Surface layer resistivity (Ω·m).
        rho_b : float
            Bottom (native soil) resistivity (Ω·m).
        hs : float
            Surface layer thickness (m).

        Returns
        -------
        float
            Derating factor C_s (0 < C_s ≤ 1).
        """
        # IEEE 80 Eq. 27 (surface-layer derating factor, published form):
        #   Cs = 1 - 0.09*(1 - rho_b/rho_s) / (2*hs + 0.09)
        # rho_s = surface-layer material resistivity, rho_b = native soil
        # resistivity beneath the layer, hs = layer thickness (m), b = 0.09 m
        # foot-radius constant. The ratio direction is safety-critical
        # (R6.2 restoration — R6 had it right; the R6.1 commit inverted it):
        #   - rho_s > rho_b (crushed rock over conductive soil — the standard
        #     substation case) MUST earn PARTIAL credit: 2500/100 @ hs=0.15
        #     -> Cs = 0.7785; 3000/100 @ hs=0.1 -> Cs = 0.700. Granting full
        #     Cs=1 credit for any layer thickness (the R6.1 inversion, via
        #     the rho_s/rho_b ratio clipping to 1) inflated tolerable
        #     touch/step voltages ~40% on standard gravel designs —
        #     non-conservative, unsafe.
        #   - rho_s == rho_b -> Cs = 1 exactly (no layer effect).
        #   - rho_s < rho_b (surface more conductive than the native soil):
        #     the published term (1 - rho_b/rho_s) goes negative -> Cs > 1
        #     -> clipped to 1; safe because the tolerable-voltage credit is
        #     proportional to Cs*rho_s <= rho_s (bare-soil behaviour).
        # Verified against published reproductions of IEEE 80 Eq. 27:
        #   rho=75, rho_s=4000, hs=0.2 -> Cs = 0.8198 (windfarmbop worked
        #   example prints ~0.82); rho=50, rho_s=3000, hs=0.2 -> Cs = 0.8194
        #   (Farooq & Farooq 2021 prints 0.819); the repo's own R5
        #   frozen-reference note (scripts/r5_freeze_references.py) records
        #   the same published form. These anchors are asserted numerically
        #   in engine/benchmarks/ieee_cases.py Case 4 (published
        #   reproductions).
        # R5 finding F-EG-2 remediation history: the pre-R6
        # reflection-factor form (Cs = 1 - ((1-0.09)/(2hs+0.09))*(1-K),
        # K=(rho_s-rho_b)/(rho_s+rho_b)) collapsed to the clip floor at
        # rho_s == rho_b, silently dropping the Cs*rho_s term from the
        # tolerable touch/step voltages (164.3 V instead of the published
        # 188.7 V on the frozen 50 kg case); the retired form is also what
        # generated the stale "analytical" Cs constants in
        # engine/benchmarks/ieee_cases.py (0.82051282 / 0.75862069).
        if (
            rho_s is None
            or rho_b is None
            or hs is None
            or not np.isfinite(float(rho_s))
            or not np.isfinite(float(rho_b))
            or not np.isfinite(float(hs))
            or float(rho_s) <= 0
            or float(rho_b) <= 0
            or float(hs) < 0
        ):
            # invalid inputs — deny surface-layer credit entirely
            # (fail-closed: tolerables fall back to the bare-soil floor)
            cs = 0.0
        else:
            cs = 1.0 - (0.09 * (1.0 - float(rho_b) / float(rho_s))) / (
                2.0 * float(hs) + 0.09
            )
        return float(np.clip(cs, 0.0, 1.0))

    # ------------------------------------------------------------------
    # Allowable voltage limits
    # ------------------------------------------------------------------

    def _allowable_voltages(
        self,
        rho_s: float,
        rho_b: float,
        hs: float,
        fault_duration_s: float,
        body_weight_kg: float = 70.0,
    ) -> dict[str, float]:
        """
        Calculate allowable touch and step voltages per IEEE 80.

        Uses the Dalziel formula with appropriate body weight factor.
        For 50 kg body weight: 0.116 / √t_s
        For 70 kg body weight: 0.157 / √t_s

        Parameters
        ----------
        rho_s : float
            Surface layer resistivity (Ω·m).
        rho_b : float
            Native soil resistivity (Ω·m).
        hs : float
            Surface layer thickness (m).
        fault_duration_s : float
            Shock/fault duration in seconds.
        body_weight_kg : float
            Body weight criterion (50 or 70 kg).

        Returns
        -------
        Dict[str, float]
            Allowable touch and step voltages in volts.
        """
        cs = self._surface_derating_factor(rho_s, rho_b, hs)  # NOSONAR

        # Current factor based on body weight
        if body_weight_kg <= 50:
            i_body = (
                0.116 / np.sqrt(fault_duration_s) if fault_duration_s > 0 else float("inf")
            )  # NOSONAR
        else:
            i_body = 0.157 / np.sqrt(fault_duration_s) if fault_duration_s > 0 else float("inf")

        # Body resistance = 1000 Ω (hand-to-feet, IEEE 80)
        R_body = 1000.0  # NOSONAR

        # Allowable touch voltage: E_touch = (R_body + 1.5 ρ_s C_s) × I_body
        e_touch = (R_body + 1.5 * rho_s * cs) * i_body  # NOSONAR

        # Allowable step voltage: E_step = (R_body + 6.0 ρ_s C_s) × I_body
        e_step = (R_body + 6.0 * rho_s * cs) * i_body  # NOSONAR

        return {
            "E_touch_allowable_V": float(e_touch),
            "E_step_allowable_V": float(e_step),
            "Cs_surface_derating": cs,
            "body_current_A": float(i_body),
            "body_weight_kg": body_weight_kg,
        }

    # ------------------------------------------------------------------
    # Mesh voltage
    # ------------------------------------------------------------------

    def calculate_mesh_voltage(
        self,
        rho: float,
        Ig: float,  # NOSONAR
        grid_length_m: float,
        grid_width_m: float,
        n_rods: int,
        rod_length_m: float,
        conductor_diameter_m: float = 0.01,
        depth_m: float = 0.5,
        n_parallel: int = 0,
    ) -> dict[str, Any]:
        """
        Calculate mesh voltage per IEEE 80 Section 16.5.

        The mesh voltage is the worst-case touch voltage expected within
        the grid mesh. It is calculated as:

            E_m = ρ × K_m × K_i × I_g / L_M

        where K_m is the mesh spacing factor, K_i is the irregularity
        factor, and L_M is the effective buried length.

        Parameters
        ----------
        rho : float
            Soil resistivity (Ω·m).
        Ig : float
            Maximum grid current in A.
        grid_length_m : float
            Grid length in metres.
        grid_width_m : float
            Grid width in metres.
        n_rods : int
            Number of ground rods.
        rod_length_m : float
            Length of each ground rod in metres.
        conductor_diameter_m : float
            Grid conductor diameter in metres.
        depth_m : float
            Burial depth in metres.
        n_parallel : int
            Number of parallel conductors (0 = auto-calculate).

        Returns
        -------
        Dict[str, Any]
            Mesh voltage result.
        """
        # Grid geometry
        if n_parallel <= 0:
            n_parallel = max(2, int(grid_width_m / 3.0) + 1)

        n_cross = max(2, int(grid_length_m / 3.0) + 1)

        # Spacing
        D = grid_width_m / (n_parallel - 1) if n_parallel > 1 else grid_width_m
        l_total = n_parallel * grid_length_m + n_cross * grid_width_m  # NOSONAR
        l_rods = n_rods * rod_length_m  # NOSONAR
        L_M = l_total + l_rods  # Effective buried length

        # Mesh spacing factor K_m (IEEE 80 Eq. 67)
        d = conductor_diameter_m
        h = depth_m

        k_m = (1.0 / (2.0 * np.pi)) * (  # NOSONAR
            np.log(D**2 / (16.0 * h * d)) + np.log((3.0 * h + 0.4 * D) / ((2.0 * h) ** 0.5 * d))
        )

        # Irregularity factor K_i (IEEE 80 Eq. 68)
        k_i = 0.644 + 0.148 * n_parallel  # IEEE 80-2013 Eq. (68) coefficients (R5 F-EG-1 remediation)

        # Mesh voltage
        e_mesh = rho * k_m * k_i * Ig / L_M if L_M > 0 else 0.0  # NOSONAR

        return {
            "E_mesh_V": float(e_mesh),
            "K_m": float(k_m),
            "K_i": k_i,
            "L_total_conductor_m": l_total,
            "L_rods_m": l_rods,
            "L_effective_m": L_M,
            "n_parallel_conductors": n_parallel,
            "n_cross_conductors": n_cross,
            "mesh_spacing_D_m": D,
            "grid_length_m": grid_length_m,
            "grid_width_m": grid_width_m,
        }

    # ------------------------------------------------------------------
    # Step voltage
    # ------------------------------------------------------------------

    def calculate_step_voltage(
        self,
        rho: float,
        Ig: float,  # NOSONAR
        grid_length_m: float,
        grid_width_m: float,
        n_rods: int,
        rod_length_m: float,
        conductor_diameter_m: float = 0.01,
        depth_m: float = 0.5,
    ) -> dict[str, Any]:
        """
        Calculate step voltage per IEEE 80 Section 16.6.

        The step voltage is the worst-case voltage difference a person
        would experience when taking a 1-m stride near the grid.

            E_s = ρ × K_s × K_i × I_g / L_S

        Parameters
        ----------
        rho : float
            Soil resistivity (Ω·m).
        Ig : float
            Maximum grid current in A.
        grid_length_m, grid_width_m : float
            Grid dimensions in metres.
        n_rods : int
            Number of ground rods.
        rod_length_m : float
            Rod length in metres.
        conductor_diameter_m : float
            Conductor diameter in metres.
        depth_m : float
            Burial depth in metres.

        Returns
        -------
        Dict[str, Any]
            Step voltage result.
        """
        n_parallel = max(2, int(grid_width_m / 3.0) + 1)
        n_cross = max(2, int(grid_length_m / 3.0) + 1)
        D = grid_width_m / (n_parallel - 1) if n_parallel > 1 else grid_width_m
        h = depth_m

        l_total = n_parallel * grid_length_m + n_cross * grid_width_m  # NOSONAR
        l_rods = n_rods * rod_length_m  # NOSONAR
        L_S = 0.75 * l_total + l_rods  # Effective length for step voltage

        # Step voltage geometric factor K_s (IEEE 80-2013 Eq. 71)
        # K_s = (1/π) * [0.5*ln(1 + (D/(2h))^2) + h/D - sqrt(1 + (2h/D)^2) + 1]
        # Guard against division by zero when h=0 or D=0
        if h <= 0 or D <= 0:
            K_s = 0.0  # NOSONAR
        else:
            two_h_over_d = 2.0 * h / D  # NOSONAR
            K_s = (1.0 / np.pi) * (
                0.5 * np.log(1.0 + (D / (2.0 * h)) ** 2)
                + h / D
                - np.sqrt(1.0 + two_h_over_d**2)
                + 1.0
            )

        # Irregularity factor (same as mesh voltage)
        k_i = 0.644 + 0.148 * n_parallel  # IEEE 80-2013 Eq. (68) coefficients (R5 F-EG-1 remediation)

        e_step = rho * K_s * k_i * Ig / L_S if L_S > 0 else 0.0  # NOSONAR

        return {
            "E_step_V": float(e_step),
            "K_s": float(K_s),
            "K_i": k_i,
            "L_S_effective_m": L_S,
            "n_parallel_conductors": n_parallel,
        }

    # ------------------------------------------------------------------
    # Touch voltage (grid perimeter)
    # ------------------------------------------------------------------

    def calculate_touch_voltage(
        self,
        rho: float,
        Ig: float,  # NOSONAR
        grid_length_m: float,
        grid_width_m: float,
        n_rods: int,
        rod_length_m: float,
        conductor_diameter_m: float = 0.01,
        depth_m: float = 0.5,
    ) -> dict[str, Any]:
        """
        Calculate touch voltage at grid perimeter per IEEE 80.

        The touch voltage at the perimeter is estimated as the GPR
        minus the voltage rise over one mesh from the edge conductor.

            E_touch = GPR × (1 - E_mesh / GPR)

        where GPR = R_grid × I_g.

        Parameters
        ----------
        (Same as calculate_mesh_voltage)

        Returns
        -------
        Dict[str, Any]
            Touch voltage at perimeter and GPR.
        """
        # Grid resistance (Schwarz formula, simplified)
        a_grid = grid_length_m * grid_width_m  # NOSONAR
        _perimeter = 2.0 * (grid_length_m + grid_width_m)
        l_total_buried = (
            2.0 * grid_length_m + 2.0 * grid_width_m
        ) + n_rods * rod_length_m  # NOSONAR

        # Simplified grid resistance (Laurent formula)
        R_grid = (  # NOSONAR
            rho * (1.0 / (2.0 * np.sqrt(np.pi * a_grid)) + 1.0 / l_total_buried)
            if l_total_buried > 0 and a_grid > 0
            else 0.0
        )

        GPR = R_grid * Ig

        # Mesh voltage for reference
        mesh_result = self.calculate_mesh_voltage(
            rho=rho,
            Ig=Ig,
            grid_length_m=grid_length_m,
            grid_width_m=grid_width_m,
            n_rods=n_rods,
            rod_length_m=rod_length_m,
            conductor_diameter_m=conductor_diameter_m,
            depth_m=depth_m,
        )

        e_mesh = mesh_result["E_mesh_V"]  # NOSONAR

        # Touch voltage at perimeter ≈ GPR - E_mesh (conservative)
        e_touch_perimeter = GPR - e_mesh if e_mesh < GPR else e_mesh  # NOSONAR

        return {
            "E_touch_perimeter_V": float(e_touch_perimeter),
            "GPR_V": float(GPR),
            "R_grid_ohm": float(R_grid),
            "grid_area_m2": a_grid,
            "L_total_buried_m": l_total_buried,
            "E_mesh_V": float(e_mesh),
        }

    # ------------------------------------------------------------------
    # Full ground grid design
    # ------------------------------------------------------------------

    def design_ground_grid(
        self,
        rho: float,
        Ig: float,  # NOSONAR
        grid_length_m: float,
        grid_width_m: float,
        n_rods: int = 4,
        rod_length_m: float = 3.0,
        rho_s: float | None = None,
        hs: float | None = None,
        fault_duration_s: float | None = None,
        conductor_diameter_m: float = 0.01,
        depth_m: float = 0.5,
        body_weight_kg: float | None = None,
    ) -> dict[str, Any]:
        """
        Perform complete ground grid design and safety verification.

        Calculates mesh voltage, step voltage, touch voltage, allowable
        limits, and determines whether the design is safe per IEEE 80.
        When safety parameters (rho_s, hs, fault_duration_s, body_weight_kg)
        are omitted, voltages are calculated but safety is marked NOT_EVALUATED
        without using hidden synthetic defaults.

        Parameters
        ----------
        rho : float
            Native soil resistivity (Ω·m).
        Ig : float
            Maximum grid current in A.
        grid_length_m : float
            Grid length (m).
        grid_width_m : float
            Grid width (m).
        n_rods : int
            Number of ground rods.
        rod_length_m : float
            Length of each ground rod (m).
        rho_s : float | None
            Surface layer (crushed rock) resistivity (Ω·m).
        hs : float | None
            Surface layer thickness (m).
        fault_duration_s : float | None
            Fault duration (seconds).
        conductor_diameter_m : float
            Grid conductor diameter (m).
        depth_m : float
            Grid burial depth (m).
        body_weight_kg : float | None
            Body weight criterion (50 or 70 kg).

        Returns
        -------
        Dict[str, Any]
            Complete grid design with safety verification.
        """
        # Compute all voltages
        mesh = self.calculate_mesh_voltage(
            rho=rho,
            Ig=Ig,
            grid_length_m=grid_length_m,
            grid_width_m=grid_width_m,
            n_rods=n_rods,
            rod_length_m=rod_length_m,
            conductor_diameter_m=conductor_diameter_m,
            depth_m=depth_m,
        )

        step = self.calculate_step_voltage(
            rho=rho,
            Ig=Ig,
            grid_length_m=grid_length_m,
            grid_width_m=grid_width_m,
            n_rods=n_rods,
            rod_length_m=rod_length_m,
            conductor_diameter_m=conductor_diameter_m,
            depth_m=depth_m,
        )

        touch = self.calculate_touch_voltage(
            rho=rho,
            Ig=Ig,
            grid_length_m=grid_length_m,
            grid_width_m=grid_width_m,
            n_rods=n_rods,
            rod_length_m=rod_length_m,
            conductor_diameter_m=conductor_diameter_m,
            depth_m=depth_m,
        )

        has_safety_inputs = (
            rho_s is not None
            and hs is not None
            and fault_duration_s is not None
            and body_weight_kg is not None
            and np.isfinite(rho_s)
            and np.isfinite(hs)
            and np.isfinite(fault_duration_s)
            and np.isfinite(body_weight_kg)
            and rho_s > 0
            and hs > 0
            and fault_duration_s > 0
            and body_weight_kg > 0
        )

        if has_safety_inputs:
            # Allowable limits calculated from explicit user inputs
            allowable = self._allowable_voltages(
                rho_s=float(rho_s),
                rho_b=rho,
                hs=float(hs),
                fault_duration_s=float(fault_duration_s),
                body_weight_kg=float(body_weight_kg),
            )

            # Safety checks per IEEE 80: all three must be verified
            e_mesh_safe = mesh["E_mesh_V"] <= allowable["E_touch_allowable_V"]  # NOSONAR
            e_step_safe = step["E_step_V"] <= allowable["E_step_allowable_V"]  # NOSONAR
            e_touch_safe = touch["E_touch_perimeter_V"] <= allowable["E_touch_allowable_V"]  # NOSONAR
            all_safe = bool(e_mesh_safe and e_step_safe and e_touch_safe)

            safety_dict = {
                "E_mesh_safe": bool(e_mesh_safe),
                "E_step_safe": bool(e_step_safe),
                "E_touch_safe": bool(e_touch_safe),
                "all_safe": all_safe,
                "safety_status": "SAFETY_LIMITS_CHECK_PASSED" if all_safe else "UNSAFE_LIMITS_EXCEEDED",
                "compliance_status": "SAFETY_LIMITS_CHECK_PASSED" if all_safe else "NON_COMPLIANT_SAFETY_VIOLATION",
                "mesh_utilization": float(mesh["E_mesh_V"] / allowable["E_touch_allowable_V"])
                if allowable["E_touch_allowable_V"] > 0
                else float("inf"),
                "step_utilization": float(step["E_step_V"] / allowable["E_step_allowable_V"])
                if allowable["E_step_allowable_V"] > 0
                else float("inf"),
                "touch_utilization": float(touch["E_touch_perimeter_V"] / allowable["E_touch_allowable_V"])
                if allowable["E_touch_allowable_V"] > 0
                else float("inf"),
            }
        else:
            allowable = None
            safety_dict = {
                "E_mesh_safe": None,
                "E_step_safe": None,
                "E_touch_safe": None,
                "all_safe": False,
                "safety_status": "NOT_EVALUATED",
                "compliance_status": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
                "reason": (
                    "Safety criteria not evaluated: explicit surface resistivity (rho_surface), "
                    "surface thickness (hs_surface_m), fault duration (fault_duration_s), "
                    "and body weight (body_weight_kg) are required."
                ),
            }

        return {
            "mesh_voltage": mesh,
            "step_voltage": step,
            "touch_voltage": touch,
            "allowable_limits": allowable,
            "safety": safety_dict,
            "design_parameters": {
                "rho_soil_ohm_m": rho,
                "Ig_max_A": Ig,
                "grid_length_m": grid_length_m,
                "grid_width_m": grid_width_m,
                "n_rods": n_rods,
                "rod_length_m": rod_length_m,
                "rho_surface_ohm_m": rho_s,
                "hs_surface_thickness_m": hs,
                "fault_duration_s": fault_duration_s,
                "body_weight_kg": body_weight_kg,
                "depth_m": depth_m,
            },
        }

    # ------------------------------------------------------------------
    # Soil resistivity analysis
    # ------------------------------------------------------------------

    def analyze_soil_resistivity(
        self,
        probe_spacings_m: np.ndarray,
        measured_resistances_ohm: np.ndarray,
    ) -> dict[str, Any]:
        """
        Analyze soil resistivity from Wenner 4-pin test data.

        Computes apparent resistivity and fits a two-layer soil model
        using a simplified least-squares approach.

        The apparent resistivity for Wenner method:
            ρ_a = 2πa × R

        where a is the probe spacing and R is the measured resistance.

        Parameters
        ----------
        probe_spacings_m : np.ndarray
            Probe spacings in metres.
        measured_resistances_ohm : np.ndarray
            Measured resistances in Ω.

        Returns
        -------
        Dict[str, Any]
            Soil resistivity analysis results.
        """
        probe_spacings_m = np.asarray(probe_spacings_m, dtype=float)
        measured_resistances_ohm = np.asarray(measured_resistances_ohm, dtype=float)

        # Apparent resistivity
        rho_apparent = 2.0 * np.pi * probe_spacings_m * measured_resistances_ohm

        # Two-layer model: ρ_a(a) ≈ ρ_1 * [1 + 2 Σ (K^n / sqrt(1 + (2nH/a)²))]
        # Simplified: use log-linear regression to estimate ρ_1, ρ_2, H
        # Fit: ln(ρ_a) = ln(ρ_1) + slope * a (approximate for trending data)

        log_rho = np.log(rho_apparent)
        log_a = np.log(probe_spacings_m)

        # Linear regression in log-log space
        A = np.vstack([np.ones_like(log_a), log_a]).T
        coeffs, _, _, _ = np.linalg.lstsq(A, log_rho, rcond=None)

        rho_1_est = float(np.exp(coeffs[0]))  # Estimated top layer resistivity

        # Estimate bottom layer resistivity from trend
        rho_2_est = float(rho_apparent[-1]) if len(rho_apparent) > 0 else rho_1_est

        # Estimate layer depth from inflection point
        # Simple approach: depth where resistivity changes most
        if len(rho_apparent) > 2:
            gradients = np.diff(log_rho) / np.diff(log_a)
            max_grad_idx = int(np.argmax(np.abs(gradients)))
            h_est = float(probe_spacings_m[max_grad_idx])  # NOSONAR
        else:
            h_est = float(probe_spacings_m[-1]) if len(probe_spacings_m) > 0 else 1.0

        return {
            "probe_spacings_m": probe_spacings_m.tolist(),
            "measured_resistances_ohm": measured_resistances_ohm.tolist(),
            "apparent_resistivity_ohm_m": rho_apparent.tolist(),
            "two_layer_model": {
                "rho_top_ohm_m": rho_1_est,
                "rho_bottom_ohm_m": rho_2_est,
                "layer_depth_H_m": h_est,
                "reflection_coefficient_K": (rho_2_est - rho_1_est) / (rho_2_est + rho_1_est),
            },
            "average_resistivity_ohm_m": float(np.mean(rho_apparent)),
            "min_resistivity_ohm_m": float(np.min(rho_apparent)),
            "max_resistivity_ohm_m": float(np.max(rho_apparent)),
        }

    # ------------------------------------------------------------------
    # Safety verification
    # ------------------------------------------------------------------

    def verify_safety(
        self,
        E_mesh_V: float,  # NOSONAR
        E_step_V: float,  # NOSONAR
        E_touch_V: float,  # NOSONAR
        rho_s: float | None,
        rho_b: float,
        hs: float | None,
        fault_duration_s: float | None,
        body_weight_kg: float | None = None,
    ) -> dict[str, Any]:
        """
        Verify ground grid safety against IEEE 80 allowable limits.

        Parameters
        ----------
        E_mesh_V : float
            Calculated mesh voltage in V.
        E_step_V : float
            Calculated step voltage in V.
        E_touch_V : float
            Calculated touch voltage at perimeter in V.
        rho_s : float | None
            Surface layer resistivity (Ω·m).
        rho_b : float
            Native soil resistivity (Ω·m).
        hs : float | None
            Surface layer thickness (m).
        fault_duration_s : float | None
            Fault duration in seconds.
        body_weight_kg : float | None
            Body weight criterion (50 or 70 kg).

        Returns
        -------
        Dict[str, Any]
            Safety verification result.
        """
        has_inputs = (
            rho_s is not None
            and hs is not None
            and fault_duration_s is not None
            and body_weight_kg is not None
            and np.isfinite(rho_s)
            and np.isfinite(hs)
            and np.isfinite(fault_duration_s)
            and np.isfinite(body_weight_kg)
            and np.isfinite(E_mesh_V)
            and np.isfinite(E_step_V)
            and np.isfinite(E_touch_V)
            and rho_s > 0
            and hs > 0
            and fault_duration_s > 0
            and body_weight_kg > 0
            and E_mesh_V > 0
            and E_step_V >= 0
            and E_touch_V >= 0
        )
        if not has_inputs:
            return {
                "all_safe": False,
                "safety_status": "NOT_EVALUATED",
                "compliance_status": "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED",
                "reason": (
                    "Missing or invalid safety criteria inputs: rho_s, hs, fault_duration_s, "
                    "and body_weight_kg must be explicit positive finite numbers."
                ),
                "allowable_limits": None,
            }

        allowable = self._allowable_voltages(
            rho_s=float(rho_s),
            rho_b=float(rho_b),
            hs=float(hs),
            fault_duration_s=float(fault_duration_s),
            body_weight_kg=float(body_weight_kg),
        )

        e_touch_limit = allowable["E_touch_allowable_V"]  # NOSONAR
        e_step_limit = allowable["E_step_allowable_V"]  # NOSONAR

        mesh_ok = E_mesh_V <= e_touch_limit
        step_ok = E_step_V <= e_step_limit
        touch_ok = E_touch_V <= e_touch_limit
        all_safe = bool(mesh_ok and step_ok and touch_ok)

        return {
            "E_mesh_V": E_mesh_V,
            "E_touch_allowable_V": e_touch_limit,
            "E_mesh_safe": mesh_ok,
            "mesh_utilization": (E_mesh_V / e_touch_limit) if e_touch_limit > 0 else float("inf"),
            "E_step_V": E_step_V,
            "E_step_allowable_V": e_step_limit,
            "E_step_safe": step_ok,
            "step_utilization": (E_step_V / e_step_limit) if e_step_limit > 0 else float("inf"),
            "E_touch_V": E_touch_V,
            "E_touch_safe": touch_ok,
            "touch_utilization": (E_touch_V / e_touch_limit) if e_touch_limit > 0 else float("inf"),
            "all_safe": all_safe,
            "safety_status": "SAFETY_LIMITS_CHECK_PASSED" if all_safe else "UNSAFE_LIMITS_EXCEEDED",
            "compliance_status": "SAFETY_LIMITS_CHECK_PASSED" if all_safe else "NON_COMPLIANT_SAFETY_VIOLATION",
            "allowable_limits": allowable,
        }

    # ------------------------------------------------------------------
    # Agent execute
    # ------------------------------------------------------------------

    async def execute(self, task: EngineeringTask) -> AgentResult:
        """
        Execute ground grid analysis task.

        Dispatches based on ``task.parameters['analysis_type']``:
        - ``'design'``: Full ground grid design with safety verification
        - ``'mesh_voltage'``: Mesh voltage calculation only
        - ``'step_voltage'``: Step voltage calculation only
        - ``'touch_voltage'``: Touch voltage calculation only
        - ``'soil_resistivity'``: Soil resistivity analysis
        - ``'safety_verification'``: Safety check against given voltages
        - ``'full'``: Complete analysis (default)
        """
        start_time = datetime.now(UTC)
        self.status = AgentStatus.RUNNING

        try:
            self.log_execution(f"Starting earth grid analysis for task {task.task_id}")

            if not task.parameters:
                self.status = AgentStatus.FAILED
                err_msg = (
                    "INSUFFICIENT_ENGINEERING_INPUT: Earth grid design requires explicit engineering parameters. "
                    "Synthetic or random defaults are strictly forbidden in production."
                )
                self.log_execution(err_msg, level="ERROR")
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=StudyType.SHORT_CIRCUIT,
                    status=AgentStatus.FAILED,
                    data={
                        "error_code": "INSUFFICIENT_ENGINEERING_INPUT",
                        "message": err_msg,
                    },
                    validation_errors=[err_msg],
                    execution_time=(datetime.now(UTC) - start_time).total_seconds(),
                )

            analysis_type = task.parameters.get("analysis_type", "full")
            results: dict[str, Any] = {}
            p = task.parameters
            missing_inputs: list[str] = []

            # ── Validate mandatory inputs ──
            if analysis_type in ("design", "mesh_voltage", "step_voltage", "touch_voltage", "full"):
                if "rho_soil" not in p and "soil_resistivity_ohm_m" not in p:
                    missing_inputs.append("rho_soil (or soil_resistivity_ohm_m)")
                if "Ig_max" not in p and "fault_current_A" not in p:
                    missing_inputs.append("Ig_max (or fault_current_A)")

            if analysis_type in ("design", "full"):
                if "grid_length_m" not in p:
                    missing_inputs.append("grid_length_m")
                if "grid_width_m" not in p:
                    missing_inputs.append("grid_width_m")

            if analysis_type == "soil_resistivity":
                if "probe_spacings_m" not in p or "measured_resistances_ohm" not in p:
                    missing_inputs.append("probe_spacings_m and measured_resistances_ohm")

            if missing_inputs:
                self.status = AgentStatus.FAILED
                err_msg = (
                    f"INSUFFICIENT_ENGINEERING_INPUT: Earth grid analysis ({analysis_type}) requires explicit "
                    f"engineering parameters: {', '.join(missing_inputs)}. Synthetic or random defaults "
                    "are strictly forbidden in production."
                )
                self.log_execution(err_msg, level="ERROR")
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=StudyType.SHORT_CIRCUIT,
                    status=AgentStatus.FAILED,
                    data={
                        "error_code": "INSUFFICIENT_ENGINEERING_INPUT",
                        "missing_inputs": missing_inputs,
                        "analysis_type": analysis_type,
                        "message": err_msg,
                    },
                    validation_errors=[err_msg],
                    execution_time=(datetime.now(UTC) - start_time).total_seconds(),
                )

            raw_rho = p.get("rho_soil", p.get("soil_resistivity_ohm_m", 100.0))
            raw_ig = p.get("Ig_max", p.get("fault_current_A", 5000.0))
            if isinstance(raw_rho, bool) or isinstance(raw_ig, bool):
                self.status = AgentStatus.FAILED
                err_msg = "INVALID_OPERAND_TYPE: Boolean values are strictly forbidden as engineering numerical operands."
                self.log_execution(err_msg, level="ERROR")
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=StudyType.SHORT_CIRCUIT,
                    status=AgentStatus.FAILED,
                    data={"error_code": "INVALID_OPERAND_TYPE", "message": err_msg},
                    validation_errors=[err_msg],
                    execution_time=(datetime.now(UTC) - start_time).total_seconds(),
                )

            # Reject booleans across all numerical engineering parameters
            for num_k in (
                "grid_length_m",
                "grid_width_m",
                "n_rods",
                "rod_length_m",
                "rho_surface",
                "surface_resistivity",
                "hs_surface_m",
                "surface_layer_thickness",
                "fault_duration_s",
                "fault_duration",
                "body_weight_kg",
                "body_weight",
                "depth_m",
                "conductor_diameter_m",
            ):
                if num_k in p and isinstance(p[num_k], bool):
                    self.status = AgentStatus.FAILED
                    err_msg = f"INVALID_OPERAND_TYPE: Boolean value forbidden for numerical operand '{num_k}'."
                    self.log_execution(err_msg, level="ERROR")
                    return AgentResult(
                        agent_name=self.agent_name,
                        study_type=StudyType.SHORT_CIRCUIT,
                        status=AgentStatus.FAILED,
                        data={"error_code": "INVALID_OPERAND_TYPE", "message": err_msg},
                        validation_errors=[err_msg],
                        execution_time=(datetime.now(UTC) - start_time).total_seconds(),
                    )

            try:
                rho_val = float(raw_rho)
                ig_val = float(raw_ig)
            except (ValueError, TypeError):
                self.status = AgentStatus.FAILED
                err_msg = "INVALID_OPERAND_TYPE: rho_soil and Ig_max must be valid numbers."
                self.log_execution(err_msg, level="ERROR")
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=StudyType.SHORT_CIRCUIT,
                    status=AgentStatus.FAILED,
                    data={"error_code": "INVALID_OPERAND_TYPE", "message": err_msg},
                    validation_errors=[err_msg],
                    execution_time=(datetime.now(UTC) - start_time).total_seconds(),
                )

            if rho_val <= 0 or ig_val <= 0:
                self.status = AgentStatus.FAILED
                err_msg = "INSUFFICIENT_ENGINEERING_INPUT: rho_soil and Ig_max must be > 0."
                self.log_execution(err_msg, level="ERROR")
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=StudyType.SHORT_CIRCUIT,
                    status=AgentStatus.FAILED,
                    data={"error_code": "INSUFFICIENT_ENGINEERING_INPUT", "message": err_msg},
                    validation_errors=[err_msg],
                    execution_time=(datetime.now(UTC) - start_time).total_seconds(),
                )

            # Fail-closed physical-range validation for explicitly provided
            # safety parameters (benchmark RB8 / S16, 2026-12-28): a request
            # that carries a non-physical safety value (negative fault
            # duration, zero body weight, negative surface resistivity …)
            # must be rejected with a structured INSUFFICIENT_ENGINEERING_INPUT
            # error — never silently swallowed into a success result whose
            # safety criteria are quietly NOT_EVALUATED. IEEE 80 life-safety
            # inputs that are present but invalid are a client-caused request
            # problem, not a platform defect.
            _SAFETY_PARAM_ALIAS_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
                ("rho_surface", ("rho_surface", "surface_resistivity", "surface_resistivity_ohm_m", "rho_s")),
                ("hs_surface_m", ("hs_surface_m", "surface_layer_thickness", "surface_layer_thickness_m", "hs")),
                ("fault_duration_s", ("fault_duration_s", "fault_duration", "shock_duration_s", "ts")),
                ("body_weight_kg", ("body_weight_kg", "body_weight")),
            )
            invalid_safety_params: list[str] = []
            for _canonical_safety_name, _safety_aliases in _SAFETY_PARAM_ALIAS_GROUPS:
                _present_key = next((k for k in _safety_aliases if p.get(k) is not None), None)
                if _present_key is None:
                    continue
                _raw_v = p[_present_key]
                if isinstance(_raw_v, bool):
                    invalid_safety_params.append(f"{_present_key} (boolean forbidden as engineering operand)")
                    continue
                try:
                    _fv = float(_raw_v)
                except (TypeError, ValueError):
                    invalid_safety_params.append(f"{_present_key} (not a finite number)")
                    continue
                if not np.isfinite(_fv) or _fv <= 0:
                    invalid_safety_params.append(f"{_present_key} (must be finite and > 0, got {_raw_v!r})")
            if invalid_safety_params:
                self.status = AgentStatus.FAILED
                err_msg = (
                    "INSUFFICIENT_ENGINEERING_INPUT: non-physical safety parameter(s) rejected — "
                    + "; ".join(invalid_safety_params)
                    + ". Safety-critical IEEE 80 inputs must be finite and strictly positive; "
                    "silently ignoring them would fake a success whose safety criteria were never evaluated."
                )
                self.log_execution(err_msg, level="ERROR")
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=StudyType.SHORT_CIRCUIT,
                    status=AgentStatus.FAILED,
                    data={
                        "error_code": "INSUFFICIENT_ENGINEERING_INPUT",
                        "invalid_parameters": invalid_safety_params,
                        "message": err_msg,
                    },
                    validation_errors=[err_msg],
                    execution_time=(datetime.now(UTC) - start_time).total_seconds(),
                )

            # Explicit safety criteria extraction — zero hidden defaults
            def _extract_safety_param(keys: list[str]) -> float | None:
                for k in keys:
                    if k in p and p[k] is not None:
                        if isinstance(p[k], bool):
                            continue
                        try:
                            v = float(p[k])
                            if np.isfinite(v) and v > 0:
                                return v
                        except (ValueError, TypeError):
                            continue
                return None

            rho_surface_in = _extract_safety_param(["rho_surface", "surface_resistivity", "surface_resistivity_ohm_m", "rho_s"])
            hs_surface_in = _extract_safety_param(["hs_surface_m", "surface_layer_thickness", "surface_layer_thickness_m", "hs"])
            fault_duration_in = _extract_safety_param(["fault_duration_s", "fault_duration", "shock_duration_s", "ts"])
            body_weight_in = _extract_safety_param(["body_weight_kg", "body_weight"])

            has_explicit_safety_inputs = (
                rho_surface_in is not None
                and hs_surface_in is not None
                and fault_duration_in is not None
                and body_weight_in is not None
            )

            if analysis_type in ("design", "full"):
                results["grid_design"] = self.design_ground_grid(
                    rho=rho_val,
                    Ig=ig_val,
                    grid_length_m=float(p.get("grid_length_m", 50.0)),
                    grid_width_m=float(p.get("grid_width_m", 40.0)),
                    n_rods=int(p.get("n_rods", 4)),
                    rod_length_m=float(p.get("rod_length_m", 3.0)),
                    rho_s=rho_surface_in,
                    hs=hs_surface_in,
                    fault_duration_s=fault_duration_in,
                    conductor_diameter_m=float(p.get("conductor_diameter_m", 0.01)),
                    depth_m=float(p.get("depth_m", 0.5)),
                    body_weight_kg=body_weight_in,
                )

            if analysis_type in ("mesh_voltage", "full"):
                results["mesh_voltage"] = self.calculate_mesh_voltage(
                    rho=rho_val,
                    Ig=ig_val,
                    grid_length_m=float(p.get("grid_length_m", 50.0)),
                    grid_width_m=float(p.get("grid_width_m", 40.0)),
                    n_rods=int(p.get("n_rods", 4)),
                    rod_length_m=float(p.get("rod_length_m", 3.0)),
                )

            if analysis_type in ("step_voltage", "full"):
                results["step_voltage"] = self.calculate_step_voltage(
                    rho=rho_val,
                    Ig=ig_val,
                    grid_length_m=float(p.get("grid_length_m", 50.0)),
                    grid_width_m=float(p.get("grid_width_m", 40.0)),
                    n_rods=int(p.get("n_rods", 4)),
                    rod_length_m=float(p.get("rod_length_m", 3.0)),
                )

            if analysis_type in ("touch_voltage", "full"):
                results["touch_voltage"] = self.calculate_touch_voltage(
                    rho=rho_val,
                    Ig=ig_val,
                    grid_length_m=float(p.get("grid_length_m", 50.0)),
                    grid_width_m=float(p.get("grid_width_m", 40.0)),
                    n_rods=int(p.get("n_rods", 4)),
                    rod_length_m=float(p.get("rod_length_m", 3.0)),
                )

            if analysis_type in ("soil_resistivity",):
                spacings = np.array(p.get("probe_spacings_m", [1, 2, 5, 10, 20, 40]))
                resistances = np.array(
                    p.get("measured_resistances_ohm", [5.0, 3.0, 1.5, 0.8, 0.4, 0.25]),
                )
                results["soil_resistivity"] = self.analyze_soil_resistivity(spacings, resistances)

            if analysis_type in ("safety_verification", "full"):
                if "grid_design" in results and has_explicit_safety_inputs:
                    gd = results["grid_design"]
                    results["safety_verification"] = self.verify_safety(
                        E_mesh_V=gd["mesh_voltage"]["E_mesh_V"],
                        E_step_V=gd["step_voltage"]["E_step_V"],
                        E_touch_V=gd["touch_voltage"]["E_touch_perimeter_V"],
                        rho_s=rho_surface_in,
                        rho_b=rho_val,
                        hs=hs_surface_in,
                        fault_duration_s=fault_duration_in,
                        body_weight_kg=body_weight_in,
                    )
                elif analysis_type == "safety_verification":
                    e_m = _extract_safety_param(["E_mesh_V", "mesh_voltage_v", "mesh_voltage"])
                    e_s = _extract_safety_param(["E_step_V", "step_voltage_v", "step_voltage"])
                    e_t = _extract_safety_param(["E_touch_V", "touch_voltage_v", "touch_voltage", "E_touch_perimeter_V"])
                    if e_m is not None and e_s is not None and e_t is not None and has_explicit_safety_inputs:
                        results["safety_verification"] = self.verify_safety(
                            E_mesh_V=e_m,
                            E_step_V=e_s,
                            E_touch_V=e_t,
                            rho_s=rho_surface_in,
                            rho_b=rho_val,
                            hs=hs_surface_in,
                            fault_duration_s=fault_duration_in,
                            body_weight_kg=body_weight_in,
                        )

            # Determine safety status and compliance label per IEEE 80
            safety_verif = results.get("safety_verification") or (
                results.get("grid_design", {}).get("safety")
                if isinstance(results.get("grid_design"), dict)
                else None
            )

            if has_explicit_safety_inputs and safety_verif is not None and safety_verif.get("safety_status") in ("SAFETY_LIMITS_CHECK_PASSED", "SAFETY_VERIFIED", "UNSAFE_LIMITS_EXCEEDED"):
                all_safe = bool(safety_verif.get("all_safe", False))
                safety_status = "SAFETY_LIMITS_CHECK_PASSED" if all_safe else "UNSAFE_LIMITS_EXCEEDED"
                compliance_status = "SAFETY_LIMITS_CHECK_PASSED" if all_safe else "NON_COMPLIANT_SAFETY_VIOLATION"
                compliance_disclaimer = (
                    "Earth grid safety limits check passed: calculated mesh, touch, and step voltages comply with IEEE 80-2013 allowable limits for the supplied parameters. This is a mathematical comparison pass and does NOT constitute independent third-party standards certification."
                    if all_safe
                    else "Earth grid safety violation: calculated mesh, touch, or step voltage exceeds IEEE 80-2013 allowable limits."
                )
            else:
                safety_status = "NOT_EVALUATED"
                compliance_status = "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED"
                compliance_disclaimer = (
                    "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED. "
                    "Numerical calculation completed, but tolerable touch and step safety compliance "
                    "requires explicit surface layer parameters (rho_surface, hs_surface_m), fault_duration_s, "
                    "and body_weight_kg (50 kg or 70 kg criterion)."
                )

            payload_data = {
                **results,
                "standards": self.standards,
                "analysis_type": analysis_type,
                "safety_status": safety_status,
                "compliance_status": compliance_status,
                "compliance_disclaimer": compliance_disclaimer,
                "provenance": {
                    "handler": "agents.earth_grid_agent.EarthGridAgent",
                    "agent_key": "earth_grid",
                    "standard": "IEEE 80",
                    "lifecycle": "production",
                },
            }
            eval_res = evaluate_earth_grid_safety(payload_data)
            payload_data["safety_status"] = eval_res["safety_status"]
            payload_data["compliance_status"] = eval_res["compliance"]
            payload_data["actual_comparison_outcomes"] = eval_res.get("actual_comparison_outcomes")
            payload_data["actual_values"] = eval_res.get("actual_values")
            payload_data["safety_eval"] = eval_res

            result = AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.SHORT_CIRCUIT,  # closest available
                status=AgentStatus.COMPLETED,
                data=payload_data,
            )

            result.validation_status = self.validate_result(result)
            execution_time = (datetime.now(UTC) - start_time).total_seconds()
            result.execution_time = execution_time

            self.log_execution(f"Earth grid analysis completed in {execution_time:.2f}s")
            return result

        except Exception as e:
            self.log_execution(f"Earth grid analysis failed: {str(e)}", "ERROR")
            return AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.SHORT_CIRCUIT,
                status=AgentStatus.FAILED,
                data={},
                validation_errors=[str(e)],
            )

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def validate_result(self, result: AgentResult) -> bool:
        """Validate earth grid analysis results per IEEE 80 criteria."""
        errors: list[str] = []

        if isinstance(result.data, dict) and "grid_design" in result.data:
            eval_res = evaluate_earth_grid_safety(result.data)
            if not eval_res["valid"]:
                if eval_res["safety_status"] == "UNSAFE_LIMITS_EXCEEDED":
                    errors.append(f"Safety verification failed: {eval_res['reason']}")
                elif eval_res["safety_status"] == "NOT_EVALUATED" and "Missing" not in eval_res["reason"]:
                    errors.append(f"Safety verification invalid: {eval_res['reason']}")

        result.validation_errors.extend(errors)
        return len(errors) == 0

