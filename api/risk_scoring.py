"""
Risk scoring for study results.
Evaluates study outputs against engineering thresholds and assigns
a risk level: low | medium | high | critical.
"""
# ─── Module status ────────────────────────────────────────────────────────
# INTERNAL — this module is NOT registered as an ``APIRouter`` in routes.py.
# It is consumed indirectly by middleware, websocket handlers, CLI tools, or
# other services. Do not add ``app.include_router`` for this module without a
# corresponding audit of the consumers below.

from __future__ import annotations

import math
from typing import Any

from api._log_sanitize import sanitize_for_log

RISK_LEVELS = ("low", "medium", "high", "critical")


def _finite_float(value: Any) -> float | None:
    """Return a finite float, or None when the value is non-numeric/NaN/inf.

    F-dedb492df3 (false-safe risk scoring): non-numeric and non-finite values
    must never be silently skipped — comparisons with NaN are always False, so
    a NaN incident energy or voltage previously scored 'low' (false-safe).
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def score_load_flow(result: dict[str, Any]) -> dict[str, Any]:
    """Score a load flow study result."""
    buses = result.get("buses", {})
    violations = []
    max_risk = "low"

    for bus_id, bus in buses.items():
        v = _finite_float(bus.get("voltage_magnitude", 1.0))
        if v is None:
            # F-dedb492df3: non-numeric/NaN voltage is a violation, not a skip.
            if max_risk == "low":
                max_risk = "high"
            violations.append(
                f"Bus {bus_id}: voltage={sanitize_for_log(bus.get('voltage_magnitude'), max_len=32)} "
                "pu - INVALID VALUE (non-numeric or non-finite) — treated as violation"
            )
            continue
        if v < 0.85 or v > 1.15:
            max_risk = "critical"
            violations.append(f"Bus {bus_id}: voltage={v:.3f} pu - OUT OF RANGE (<0.85 or >1.15)")
        elif v < 0.90 or v > 1.10:
            if max_risk in ("low", "medium"):
                max_risk = "high"
            violations.append(f"Bus {bus_id}: voltage={v:.3f} pu - ALARM (<0.90 or >1.10)")
        elif v < 0.95 or v > 1.05:
            if max_risk == "low":
                max_risk = "medium"
            violations.append(f"Bus {bus_id}: voltage={v:.3f} pu - CAUTION (<0.95 or >1.05)")

    return {
        "risk_score": max_risk,
        "risk_violations": violations,
    }


def _score_fault_current(
    bus_id: str, fault_type: str, ka: float, max_risk: str
) -> tuple[str, list[str]]:
    """Score a single fault current against 40/50 kA thresholds.

    Returns the (possibly upgraded) max_risk and a list of new violations.
    """
    new_violations: list[str] = []
    if ka > 50:
        new_violations.append(f"Bus {bus_id} {fault_type}: {ka:.1f} kA - EXCEEDS 50 kA rating")
        return "critical", new_violations
    if ka > 40:
        if max_risk in ("low", "medium"):
            max_risk = "high"
        new_violations.append(f"Bus {bus_id} {fault_type}: {ka:.1f} kA - EXCEEDS 40 kA")
    return max_risk, new_violations


def score_short_circuit(result: dict[str, Any]) -> dict[str, Any]:
    """Score a short circuit study result."""
    faults = result.get("fault_currents", {})
    violations = []
    max_risk = "low"

    for bus_id, currents in faults.items():
        for fault_type, ka in currents.items():
            ka_val = _finite_float(ka)
            if ka_val is None:
                # F-dedb492df3: previously `continue`-ed (skipped) — a non-numeric
                # or NaN fault current must score as a violation (false-safe).
                if max_risk == "low":
                    max_risk = "high"
                violations.append(
                    f"Bus {bus_id} {fault_type}: fault_current="
                    f"{sanitize_for_log(ka, max_len=32)} - INVALID VALUE "
                    "(non-numeric or non-finite) — treated as violation"
                )
                continue
            max_risk, new_v = _score_fault_current(bus_id, fault_type, ka_val, max_risk)
            violations.extend(new_v)

    return {
        "risk_score": max_risk,
        "risk_violations": violations,
    }


def score_arc_flash(result: dict[str, Any]) -> dict[str, Any]:
    """Score an arc flash study result."""
    equip = result.get("equipment_results", {})
    violations = []
    max_risk = "low"

    for equip_id, data in equip.items():
        ie = _finite_float(data.get("incident_energy_cal_cm2", 0))
        if ie is None:
            # F-dedb492df3: NaN/non-numeric incident energy is treated as a
            # violation (PPE decisions must not silently ignore bad data).
            if max_risk == "low":
                max_risk = "high"
            violations.append(
                f"{equip_id}: IE={sanitize_for_log(data.get('incident_energy_cal_cm2'), max_len=32)} "
                "cal/cm² - INVALID VALUE (non-numeric or non-finite) — treated as violation"
            )
            continue
        if ie > 40:
            max_risk = "critical"
            violations.append(f"{equip_id}: IE={ie:.1f} cal/cm² - >40 DANGEROUS (NFPA 70E HRC 4+)")
        elif ie > 25:
            if max_risk in ("low", "medium"):
                max_risk = "high"
            violations.append(f"{equip_id}: IE={ie:.1f} cal/cm² - >25 (NFPA 70E HRC 3)")
        elif ie > 8:
            if max_risk == "low":
                max_risk = "medium"
            violations.append(f"{equip_id}: IE={ie:.1f} cal/cm² - >8 (NFPA 70E HRC 2)")

    return {
        "risk_score": max_risk,
        "risk_violations": violations,
    }


def score_harmonic(result: dict[str, Any]) -> dict[str, Any]:
    """Score a harmonic analysis result against IEEE 519."""
    buses = result.get("buses", {})
    violations = []
    max_risk = "low"
    limit = _finite_float(result.get("total_harmonic_distortion_limit_percent", 5.0))
    if limit is None or limit <= 0:
        limit = 5.0

    for bus_id, bus in buses.items():
        vthd = _finite_float(bus.get("voltage_thd_percent", 0))
        if vthd is None:
            # F-dedb492df3: non-numeric/NaN THD is a violation, not a skip.
            if max_risk == "low":
                max_risk = "high"
            violations.append(
                f"Bus {bus_id}: VTHD={sanitize_for_log(bus.get('voltage_thd_percent'), max_len=32)}% "
                "- INVALID VALUE (non-numeric or non-finite) — treated as violation"
            )
            continue
        if vthd > limit * 1.2:
            max_risk = "critical"
            violations.append(f"Bus {bus_id}: VTHD={vthd:.1f}% - EXCEEDS {limit}% limit")
        elif vthd > limit:
            if max_risk in ("low", "medium"):
                max_risk = "high"
            violations.append(f"Bus {bus_id}: VTHD={vthd:.1f}% - exceeds {limit}% limit")

    return {
        "risk_score": max_risk,
        "risk_violations": violations,
    }


def score_protection_coordination(result: dict[str, Any]) -> dict[str, Any]:
    """Score a protection coordination result."""
    coordinated = result.get("all_coordinated", False)
    if not coordinated:
        return {
            "risk_score": "critical",
            "risk_violations": ["Protection coordination FAILED - relays are NOT coordinated"],
        }
    return {
        "risk_score": "low",
        "risk_violations": [],
    }


STUDY_SCORERS = {
    "load_flow": score_load_flow,
    "short_circuit": score_short_circuit,
    "arc_flash": score_arc_flash,
    "harmonic_analysis": score_harmonic,
    "protection_coordination": score_protection_coordination,
}


def compute_risk(study_type: str, result: dict[str, Any]) -> dict[str, Any]:
    """Compute risk score for a study result.

    F-dedb492df3: a scorer crash must never yield a silent 'low' (false-safe)
    score — scorer failures are reported as a HIGH-risk violation entry with a
    sanitized message.
    """
    scorer = STUDY_SCORERS.get(study_type)
    if scorer is None:
        return {"risk_score": "low", "risk_violations": []}
    try:
        return scorer(result)
    except Exception as exc:  # noqa: BLE001 — fail safe: treat scorer failure as HIGH risk
        return {
            "risk_score": "high",
            "risk_violations": [
                f"risk scorer '{study_type}' failed: "
                f"{sanitize_for_log(exc, max_len=200)} — result scored HIGH (fail-safe)"
            ],
        }
