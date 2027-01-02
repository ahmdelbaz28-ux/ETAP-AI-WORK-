"""fault_analysis/arc_flash_reference.py — the IEEE 1584-2018 reference path and its approval gate.

Owner round 4 (Arc Flash). When this path is enabled, every arc flash calculation of the
platform is the vendored reference (``third_party/arcflash``, github.com/LiaungYip/arcflash at
``2a4bd82``, MIT) through the strict binding layer :mod:`fault_analysis.arc_flash_ieee1584`:
both arcing-current cases, each with its clearing time (device curve or user), the higher
incident energy governs, and only incident energy and arc flash boundary come out — no PPE
category is derived or mixed in.

The path is enabled only when BOTH hold:

* the feature flag ``arc_flash_ieee1584_reference`` is strictly enabled (closed by default), and
* an approval record of a protection engineer is present and valid: cases from the owner's
  projects compared with ETAP.

Without either, every arc flash path keeps its behaviour of today (the simplified model stays
quarantined). The record is never written by the platform: the owner supplies it through
``ARC_FLASH_REFERENCE_APPROVAL_FILE`` (path of a JSON file) or
``ARC_FLASH_REFERENCE_APPROVAL_JSON`` (the JSON itself). Nothing of it is logged; only its
validity is reported.
"""

from __future__ import annotations

import json
import math
import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from fault_analysis.arc_flash_ieee1584 import (
    ELECTRODE_CONFIGURATIONS,
    OPEN_AIR_CONFIGURATIONS,
    REFERENCE_COMMIT,
    REFERENCE_SOURCE,
    ArcFlashInput,
    ArcFlashInputError,
    ArcFlashResult,
    DeviceCurve,
    calculate_arc_flash_ieee1584,
)

#: The strict feature flag of the reference path (closed by default).
ARC_FLASH_REFERENCE_FLAG = "arc_flash_ieee1584_reference"
#: Marks a result payload as output of the reference path.
REFERENCE_MODEL_TYPE = "ieee1584_2018_reference"
REFERENCE_CALCULATION_ENGINE = f"arcflash@{REFERENCE_COMMIT[:7]}"
REFERENCE_METHOD = f"IEEE 1584-2018 incident energy method (arcflash reference {REFERENCE_COMMIT[:7]})"
#: The record says the standard it was approved for.
APPROVAL_STANDARD = "IEEE 1584-2018"

DEFAULT_APPROVAL_FILE = Path("config") / "arc_flash_reference_approval.json"

REFERENCE_SAFETY_WARNING = (
    "Incident energy and arc flash boundary calculated by the IEEE 1584-2018 incident energy "
    "method. No PPE category is assigned: the arc rating of the protective clothing and the "
    "label are decided by a protection engineer. Verify every input (bolted fault current, "
    "clearing time, gap, working distance, electrode configuration, enclosure dimensions) "
    "against the as-built network before use."
)

_ENCLOSED_WORDS = frozenset({"box", "enclosed", "enclosure"})
_OPEN_WORDS = frozenset({"open", "open_air", "openair", "air"})


# ── the approval record ──────────────────────────────────────────────────────


def _record_source() -> Optional[str]:
    inline = os.environ.get("ARC_FLASH_REFERENCE_APPROVAL_JSON", "").strip()
    if inline:
        return inline
    path = os.environ.get("ARC_FLASH_REFERENCE_APPROVAL_FILE", "").strip() or str(DEFAULT_APPROVAL_FILE)
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return None


def _text(container: Any, key: str) -> str:
    value = container.get(key) if isinstance(container, dict) else None
    return str(value).strip() if isinstance(value, str) else ""


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def approval_record_status() -> Dict[str, Any]:
    """Validate the approval record. ``valid`` is True only when every required field is present
    and consistent; ``reasons`` lists what is missing or wrong (never the record's content)."""
    status: Dict[str, Any] = {"present": False, "valid": False, "reasons": []}
    raw = _record_source()
    if raw is None:
        status["reasons"].append("approval record not found")
        return status
    status["present"] = True
    try:
        record = json.loads(raw)
    except ValueError:
        status["reasons"].append("approval record is not valid JSON")
        return status
    if not isinstance(record, dict):
        status["reasons"].append("approval record must be a JSON object")
        return status

    reasons: list[str] = []
    if str(record.get("standard") or "").strip() != APPROVAL_STANDARD:
        reasons.append("standard must be IEEE 1584-2018")
    reference = record.get("reference")
    if not isinstance(reference, dict):
        reasons.append("reference (source and commit) is required")
    else:
        if str(reference.get("source") or "").strip() != REFERENCE_SOURCE:
            reasons.append("reference.source must be github.com/LiaungYip/arcflash")
        if str(reference.get("commit") or "").strip() != REFERENCE_COMMIT:
            reasons.append(f"reference.commit must be {REFERENCE_COMMIT}")

    engineer = record.get("engineer")
    if not isinstance(engineer, dict):
        reasons.append("engineer (name, licence_id, role, jurisdiction) is required")
    else:
        for field in ("name", "licence_id", "role", "jurisdiction"):
            if not _text(engineer, field):
                reasons.append(f"engineer.{field} is required")

    approval = record.get("approval")
    if not isinstance(approval, dict):
        reasons.append("approval (approved_on, etap_version, cases_compared, accepted_tolerance, "
                       "max_relative_difference, statement) is required")
    else:
        approved_on = _text(approval, "approved_on")
        try:
            approved = date.fromisoformat(approved_on)
            if approved > datetime.now(UTC).date():
                reasons.append("approval.approved_on is in the future")
        except ValueError:
            reasons.append("approval.approved_on must be an ISO date (YYYY-MM-DD)")
        if not _text(approval, "etap_version"):
            reasons.append("approval.etap_version is required")
        cases = approval.get("cases_compared")
        if isinstance(cases, bool) or not isinstance(cases, int) or cases < 1:
            reasons.append("approval.cases_compared must be an integer of at least 1")
        tolerance = _number(approval.get("accepted_tolerance"))
        if tolerance is None or tolerance <= 0:
            reasons.append("approval.accepted_tolerance must be a positive number")
        measured = _number(approval.get("max_relative_difference"))
        if measured is None or measured < 0:
            reasons.append("approval.max_relative_difference must be a number of at least 0")
        elif tolerance is not None and measured > tolerance:
            reasons.append("approval.max_relative_difference exceeds approval.accepted_tolerance")
        if not _text(approval, "statement"):
            reasons.append("approval.statement is required")
        expires_on = _text(approval, "expires_on")
        if expires_on:
            try:
                if date.fromisoformat(expires_on) < datetime.now(UTC).date():
                    reasons.append("approval has expired")
            except ValueError:
                reasons.append("approval.expires_on must be an ISO date (YYYY-MM-DD)")

    status["reasons"] = reasons
    status["valid"] = not reasons
    status["approved_on"] = _text(approval, "approved_on") if isinstance(approval, dict) else ""
    status["etap_version"] = _text(approval, "etap_version") if isinstance(approval, dict) else ""
    status["cases_compared"] = approval.get("cases_compared") if isinstance(approval, dict) else None
    return status


def reference_mode_enabled() -> bool:
    """True only when the flag is strictly enabled AND the approval record is valid."""
    try:
        # Imported lazily: this module also runs from the engine layer and from sandboxes where
        # the API package (and its start-up guards) is not loaded.
        from api.feature_flags import is_strict_feature_enabled

        if not is_strict_feature_enabled(ARC_FLASH_REFERENCE_FLAG, default=False):
            return False
    except Exception:  # noqa: BLE001 — a flag store that cannot be evaluated never opens the path
        return False
    return approval_record_status()["valid"] is True


def reference_mode_status() -> Dict[str, Any]:
    """What the API and the logs may say about the gate (no personal data)."""
    record = approval_record_status()
    return {
        "flag": ARC_FLASH_REFERENCE_FLAG,
        "enabled": reference_mode_enabled(),
        "approval_record_present": record["present"],
        "approval_record_valid": record["valid"],
        "approval_record_issues": record["reasons"],
        "reference": {"source": REFERENCE_SOURCE, "commit": REFERENCE_COMMIT},
    }


# ── results ──────────────────────────────────────────────────────────────────


def is_reference_arc_flash_result(data: Any) -> bool:
    """True when ``data`` was produced by the reference path (every marker must match)."""
    if not isinstance(data, dict):
        return False
    reference = data.get("reference")
    return (
        data.get("model_type") == REFERENCE_MODEL_TYPE
        and data.get("calculation_engine") == REFERENCE_CALCULATION_ENGINE
        and isinstance(reference, dict)
        and reference.get("commit") == REFERENCE_COMMIT
        and reference.get("source") == REFERENCE_SOURCE
    )


def reference_result_dict(
    result: ArcFlashResult, clearing_time_full_ms: float, clearing_time_reduced_ms: float
) -> Dict[str, Any]:
    """The reference result in the platform's result vocabulary. No PPE category is derived."""
    return {
        "model_type": REFERENCE_MODEL_TYPE,
        "calculation_engine": REFERENCE_CALCULATION_ENGINE,
        "method": REFERENCE_METHOD,
        "reference": {"source": REFERENCE_SOURCE, "commit": REFERENCE_COMMIT},
        "standard": APPROVAL_STANDARD,
        "incident_energy_cal_cm2": result.incident_energy_cal_cm2,
        "incident_energy_j_cm2": result.incident_energy_j_cm2,
        "incident_energy_at_full_arc_current": result.full.incident_energy_cal_cm2,
        "incident_energy_at_reduced_arc_current": result.reduced.incident_energy_cal_cm2,
        "arc_flash_boundary_mm": result.arc_flash_boundary_mm,
        "arc_current_ka": result.full.i_arc_ka,
        "reduced_arc_current_ka": result.reduced.i_arc_ka,
        "governing_case": result.governing_case,
        "voltage_kv": result.voltage_kv,
        "bolted_fault_current_ka": result.bolted_fault_current_ka,
        "electrode_configuration": result.electrode_config,
        "arc_gap_mm": result.gap_mm,
        "working_distance_mm": result.working_distance_mm,
        "voltage_class": result.voltage_class,
        "variation_correction_factor": result.variation_correction_factor,
        "enclosure_type": result.enclosure_type,
        "equivalent_enclosure_size_in": result.equivalent_enclosure_size_in,
        "enclosure_size_correction_factor": result.enclosure_size_correction_factor,
        "clearing_time_full_ms": clearing_time_full_ms,
        "clearing_time_reduced_ms": clearing_time_reduced_ms,
        # owner item 3c: the time of the case that governs the incident energy
        "clearing_time_governing_ms": (
            clearing_time_full_ms if result.governing_case == "full" else clearing_time_reduced_ms
        ),
        "arc_duration_sec": clearing_time_full_ms / 1000.0,
        "cases": {"full": result.full.as_dict(), "reduced": result.reduced.as_dict()},
        "safety_warning": REFERENCE_SAFETY_WARNING,
    }


# ── the adapter from the request vocabulary to the strict binding layer ──────


def _first_number(parameters: Mapping[str, Any], names: tuple[str, ...], label: str) -> float:
    for name in names:
        if name in parameters and parameters[name] is not None:
            value = parameters[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ArcFlashInputError(f"{name} must be a number (got {value!r})")
            return float(value)
    raise ArcFlashInputError(f"{label} is required ({' or '.join(names)}); no default is applied")


def _clearing_times(parameters: Mapping[str, Any]):
    """The two clearing times in ms, or a device curve — exactly one source."""
    explicit = [
        name
        for name in (
            "arc_duration_sec",
            "arc_duration_s",
            "clearing_time_s",
            "arc_duration_ms",
            "clearing_time_ms",
        )
        if parameters.get(name) is not None
    ]
    reduced = [
        name
        for name in (
            "clearing_time_reduced_s",
            "arc_duration_reduced_s",
            "arc_duration_reduced_sec",
            "clearing_time_reduced_ms",
        )
        if parameters.get(name) is not None
    ]
    curve_raw = parameters.get("device_curve")
    if curve_raw is not None:
        if explicit or reduced:
            raise ArcFlashInputError("give either a device_curve or the clearing times, not both")
        return _device_curve(curve_raw)
    if not explicit:
        raise ArcFlashInputError(
            "clearing time is required: arc_duration_sec (or clearing_time_s) — optionally "
            "clearing_time_reduced_s for the reduced arcing-current case — or a device_curve; "
            "no default clearing time is applied"
        )
    # names ending in _s / _sec carry seconds; names ending in _ms carry milliseconds
    seconds = _first_number(parameters, tuple(explicit), "clearing time")
    full_ms = seconds * 1000.0 if explicit[0].endswith(("_s", "_sec")) else seconds
    reduced_ms = full_ms
    if reduced:
        value = _first_number(parameters, tuple(reduced), "reduced clearing time")
        reduced_ms = value * 1000.0 if reduced[0].endswith(("_s", "_sec")) else value
    return full_ms, reduced_ms


def _device_curve(curve_raw: Any) -> DeviceCurve:
    points = curve_raw.get("points") if isinstance(curve_raw, dict) else curve_raw
    if not isinstance(points, (list, tuple)):
        raise ArcFlashInputError(
            "device_curve must be a list of [current_kA, clearing_time_ms] points "
            "(or an object with a 'points' list)"
        )
    parsed = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ArcFlashInputError("each device_curve point must be [current_kA, clearing_time_ms]")
        parsed.append((_first_number({"c": point[0]}, ("c",), "current"), _first_number({"t": point[1]}, ("t",), "time")))
    return DeviceCurve(tuple(parsed))


def reference_input_from_parameters(parameters: Mapping[str, Any]) -> ArcFlashInput:
    """Build the strict input from the platform's parameter names.

    Every physical input is required and taken as named, in its named unit. Nothing is defaulted,
    converted on a guess or replaced by a fallback configuration. An unrecognised value is refused.
    """
    if not isinstance(parameters, Mapping):
        raise ArcFlashInputError("parameters must be an object")
    voltage_kv = _first_number(parameters, ("voltage_kv", "base_kv"), "voltage_kv")
    bolted = _first_number(
        parameters, ("bolted_fault_current_ka", "fault_current_ka", "bolted_fault_ka"), "bolted_fault_current_ka"
    )
    working_distance = _first_number(parameters, ("working_distance_mm", "working_distance"), "working_distance_mm")
    gap = _first_number(parameters, ("arc_gap_mm", "conductor_gap_mm", "gap_mm"), "arc_gap_mm")

    electrode = parameters.get("electrode_config")
    electrode = str(electrode).strip().upper() if isinstance(electrode, str) else ""
    if electrode not in ELECTRODE_CONFIGURATIONS:
        raise ArcFlashInputError(
            f"electrode_config is required and must be one of {list(ELECTRODE_CONFIGURATIONS)} "
            f"(got {parameters.get('electrode_config')!r}); no default is applied"
        )

    enclosure_raw = parameters.get("enclosure_type")
    enclosure = str(enclosure_raw).strip().lower() if isinstance(enclosure_raw, str) else ""
    dims: Dict[str, Optional[float]] = {
        "enclosure_height_mm": None,
        "enclosure_width_mm": None,
        "enclosure_depth_mm": None,
    }
    if electrode in OPEN_AIR_CONFIGURATIONS:
        if enclosure_raw is not None and enclosure not in _OPEN_WORDS:
            raise ArcFlashInputError(
                f"electrode_config {electrode} is an open-air configuration; enclosure_type "
                f"{enclosure_raw!r} does not apply (use 'open' or omit it)"
            )
    else:
        if enclosure not in _ENCLOSED_WORDS:
            raise ArcFlashInputError(
                "enclosure_type is required and must be 'box' for the enclosed configuration "
                f"{electrode} (got {enclosure_raw!r}); no default is applied"
            )
        for name in dims:
            dims[name] = _first_number(parameters, (name,), name)

    times = _clearing_times(parameters)
    if isinstance(times, DeviceCurve):
        return ArcFlashInput(
            voltage_kv=voltage_kv,
            bolted_fault_current_ka=bolted,
            electrode_config=electrode,
            gap_mm=gap,
            working_distance_mm=working_distance,
            device_curve=times,
            **dims,
        )
    full_ms, reduced_ms = times
    return ArcFlashInput(
        voltage_kv=voltage_kv,
        bolted_fault_current_ka=bolted,
        electrode_config=electrode,
        gap_mm=gap,
        working_distance_mm=working_distance,
        clearing_time_full_ms=full_ms,
        clearing_time_reduced_ms=reduced_ms,
        **dims,
    )


def calculate_reference_arc_flash(parameters: Mapping[str, Any]) -> Dict[str, Any]:
    """IEEE 1584-2018 incident energy and boundary for ``parameters`` (strict, no defaults).

    Raises :class:`ArcFlashInputError` before any calculation when an input is missing,
    unrecognised or outside the model's range.
    """
    inp = reference_input_from_parameters(parameters)
    result = calculate_arc_flash_ieee1584(inp)
    if inp.device_curve is not None:
        full_ms = result.full.clearing_time_ms
        reduced_ms = result.reduced.clearing_time_ms
    else:
        full_ms = float(inp.clearing_time_full_ms)
        reduced_ms = float(inp.clearing_time_reduced_ms)
    return reference_result_dict(result, full_ms, reduced_ms)
