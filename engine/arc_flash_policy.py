"""engine/arc_flash_policy.py — quarantine of the simplified Arc Flash engine.

Review item 2 (AI-layer remediation). The arc flash engine shipped today is the
simplified, NON-COMPLIANT educational screening model
(``NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL`` — ``engine/engine.py::run_arc_flash``,
``agents/arc_flash_agent.py``, ``fault_analysis/arc_flash_engine.py``). Until the
certified IEEE 1584-2018 model is implemented (reference cases + review by a human
engineer), NONE of its results may reach a user through chat, reports or the API.

Every consumer path asks this module (capability registry, canonical orchestrator,
ArcFlashAgent, DesignAgent cross-check, chat tools, study APIs, PDF/Excel export,
PE stamp). The pure engine functions stay untouched so the regression anchors of
the model keep running (``tests/test_arc_flash_*``, engine benchmarks).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

ARC_FLASH_SIMPLIFIED_BLOCKED = "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED"

ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE = (
    f"{ARC_FLASH_SIMPLIFIED_BLOCKED}: arc flash results are withheld. The platform's arc flash engine is a "
    "simplified educational screening model (NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL) that is not certified for "
    "IEEE 1584-2018 incident-energy, arc-flash-boundary or PPE results. No arc flash value is calculated, "
    "returned, printed or stamped until the certified model is implemented and reviewed by a qualified engineer."
)

_ARC_FLASH_STUDY_TYPES = frozenset(
    {
        "arc flash",
        "arcflash",
        "arc flash analysis",
        "arc flash hazard",
        "arc flash hazard analysis",
    }
)

#: Values that identify a result payload as output of the simplified engine.
_SIMPLIFIED_MODEL_VALUES = frozenset(
    {"simplified_empirical", "non_compliant_simplified_educational"}
)
#: Result keys that only the simplified arc flash engine produces (top level of a result payload).
_ARC_FLASH_RESULT_KEYS = frozenset(
    {
        "incident_energy_cal_per_cm2",
        "incident_energy_cal_cm2",
        "arc_flash_boundary_mm",
        "arc_flash_boundary_in",
    }
)


class ArcFlashSimplifiedBlocked(ValueError):
    """Raised when a path tries to produce or consume simplified arc flash results."""

    code = ARC_FLASH_SIMPLIFIED_BLOCKED


def is_arc_flash(study_type: Any) -> bool:
    """True for every spelling of the arc flash study type (enum, snake_case, free text)."""
    raw = getattr(study_type, "value", study_type)
    key = " ".join(str(raw or "").strip().lower().replace("_", " ").replace("-", " ").split())
    return key in _ARC_FLASH_STUDY_TYPES


def is_simplified_arc_flash_payload(data: Any) -> bool:
    """True when ``data`` is an arc flash result payload produced by the simplified engine."""
    if not isinstance(data, dict):
        return False
    for marker_key in ("model_type", "compliance", "compliance_status"):
        if str(data.get(marker_key) or "").strip().lower() in _SIMPLIFIED_MODEL_VALUES:
            return True
    if _ARC_FLASH_RESULT_KEYS & set(data.keys()):
        return True
    return is_arc_flash(data.get("study_type"))


def assert_arc_flash_allowed(study_type: Any) -> None:
    """Fail closed when ``study_type`` is the arc flash study (nothing is executed)."""
    if is_arc_flash(study_type):
        raise ArcFlashSimplifiedBlocked(ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE)


def arc_flash_blocked_result(**extra: Any) -> Dict[str, Any]:
    """Standard fail-closed payload for chat tools and agent consumers."""
    return {
        "status": "ERROR",
        "code": ARC_FLASH_SIMPLIFIED_BLOCKED,
        "study_type": "arc_flash",
        "message": ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE,
        "results_withheld": True,
        **extra,
    }


def withheld_arc_flash_results() -> Dict[str, Any]:
    """What a persisted arc flash row exposes instead of its numbers (API / reports)."""
    return {
        "blocked": ARC_FLASH_SIMPLIFIED_BLOCKED,
        "results_withheld": True,
        "message": ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE,
    }


def without_arc_flash(studies: Iterable[Any]) -> List[Any]:
    """Drop every arc flash study from a report / export payload (nothing else changes)."""
    kept: List[Any] = []
    for study in studies or []:
        study_type = (
            study.get("study_type")
            if isinstance(study, dict)
            else getattr(study, "study_type", None)
        )
        if is_arc_flash(study_type):
            continue
        kept.append(study)
    return kept
