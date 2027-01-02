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

Owner round 4 (Arc Flash): the certified calculation now exists — the IEEE 1584-2018
reference path (``fault_analysis/arc_flash_reference.py``: the vendored reference at
``2a4bd82`` through the strict binding layer, incident energy method only, no PPE
category). It is closed: it opens only when the flag ``arc_flash_ieee1584_reference``
is strictly enabled AND a valid approval record of a protection engineer is present.
While it is closed every function below behaves exactly as before. When it is open,
:func:`arc_flash_results_withheld` lets a reference result through and still withholds
every simplified payload.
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


def is_arc_flash_reference_enabled() -> bool:
    """True only when the reference path is strictly enabled and its approval record is valid."""
    from fault_analysis.arc_flash_reference import reference_mode_enabled

    return reference_mode_enabled()


#: The lifecycle the ``arc_flash`` capability runs under while the reference path is open.
REFERENCE_LIFECYCLE = "pilot"


def arc_flash_lifecycle_status(capability_id: Any, status: Any) -> str:
    """The lifecycle a capability is executed under.

    The simplified arc flash model is DISABLED and a feature flag never overrides that. While
    the IEEE 1584-2018 reference path is open (strict flag AND approval record) the
    ``arc_flash`` capability runs as PILOT on that path — the existing pilot rules apply (strict
    flag, pilot role, pilot grant). Every other capability keeps its registered status.
    """
    current = str(getattr(status, "value", status) or "").strip().lower()
    if str(capability_id) == "arc_flash" and current == "disabled" and is_arc_flash_reference_enabled():
        return REFERENCE_LIFECYCLE
    return current


def assert_arc_flash_allowed(study_type: Any, payload: Any = None) -> None:
    """Fail closed when ``study_type`` is the arc flash study and the reference path is closed.

    With the reference path open the study may run; a payload of the simplified model is
    still refused when one is given.
    """
    if not is_arc_flash(study_type):
        return
    if not is_arc_flash_reference_enabled():
        raise ArcFlashSimplifiedBlocked(ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE)
    if payload is not None and arc_flash_results_withheld(study_type, payload):
        raise ArcFlashSimplifiedBlocked(
            f"{ARC_FLASH_SIMPLIFIED_BLOCKED}: the payload is not a result of the IEEE 1584-2018 "
            "reference path and is withheld."
        )


def arc_flash_study_blocked(study_type: Any) -> bool:
    """True when an arc flash study may not be requested at all (the reference path is closed)."""
    return is_arc_flash(study_type) and not is_arc_flash_reference_enabled()


def arc_flash_results_withheld(study_type: Any = None, data: Any = None) -> bool:
    """True when an arc flash result must not reach a user.

    Anything that is not an arc flash study or payload is never withheld. An arc flash
    payload is served only by the open reference path and only when it carries every
    marker of a reference result; everything else — the simplified model, an unknown
    shape, a reference result while the path is closed — is withheld.
    """
    from fault_analysis.arc_flash_reference import is_reference_arc_flash_result

    if not is_arc_flash(study_type) and not is_simplified_arc_flash_payload(data):
        return False
    return not (is_arc_flash_reference_enabled() and is_reference_arc_flash_result(data))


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


def _study_field(study: Any, name: str) -> Any:
    return study.get(name) if isinstance(study, dict) else getattr(study, name, None)


def _study_results(study: Any) -> Any:
    for name in ("results", "result", "results_snapshot", "data"):
        value = _study_field(study, name)
        if isinstance(value, dict):
            return value
    return None


def without_arc_flash(studies: Iterable[Any]) -> List[Any]:
    """Drop every arc flash study whose results are withheld (nothing else changes)."""
    kept: List[Any] = []
    for study in studies or []:
        if arc_flash_results_withheld(_study_field(study, "study_type"), _study_results(study)):
            continue
        kept.append(study)
    return kept
