"""
Arc Flash honesty & anti-regression gates (M1-A / M1-B / M1-D, updated by the
AI-layer remediation review item 2 on 2026-12-29).

Verifies that:
1. ``arc_flash`` is QUARANTINED: ``LifecycleStatus.DISABLED``, not production
   eligible, with the ``ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED`` reason and the
   ``NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL`` disclosure. (GA Phase 3, which ran
   the simplified model under PRODUCTION with a disclaimer, was superseded by
   the owner's instruction to block every simplified result until the certified
   IEEE 1584-2018 model exists.)
2. Engine ``run_arc_flash`` results never emit PPE recommendations or
   certified equipment labels (``ppe_level == 'REJECTED'`` fail-closed).
3. No "simplified screening with a disclaimer" path remains in the API or the
   report exporter: they must not claim ``strictly per IEEE`` and must carry the
   quarantine notice instead of the educational disclaimer.
"""

from __future__ import annotations

from pathlib import Path

from engine.capability_registry import LifecycleStatus, get_capability_registry
from engine.engine import PowerSystemEngine

SUPERSEDED_DISCLAIMER = "SAFETY WARNING: Simplified educational screening based on IEEE 1584-2018 Annex D"
QUARANTINE_CODE = "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED"


def test_arc_flash_capability_quarantined() -> None:
    """Review item 2 (2026-12-29): arc_flash is DISABLED — no flag or pilot grant can
    re-enable the simplified model — and the disclosure stays in the description."""
    reg = get_capability_registry()
    cap = reg.get_capability_definition("arc_flash")
    assert cap.lifecycle_status == LifecycleStatus.DISABLED
    assert cap.production_supported is False
    assert cap.is_production_eligible() is False
    assert cap.blocked_reason.startswith(QUARANTINE_CODE)
    assert "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL" in cap.description


def test_no_ppe_fields_in_arc_flash_results() -> None:
    """M1-D: Engine arc_flash output must refuse PPE determination and omit certified labels."""
    engine = PowerSystemEngine()
    res = engine.run_arc_flash(
        voltage_kv=13.8,
        bolted_fault_current_ka=20.0,
        arc_duration_sec=0.5,
        working_distance_mm=610.0,
        electrode_config="VCB",
        enclosure_type="open",
        arc_gap_mm=152.0,
    )
    assert res["compliance"] == "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL"
    assert res["ppe_level"] == "REJECTED"
    assert "Cannot determine PPE level" in res["ppe_description"]
    forbidden_keys = (
        "ppe_category",
        "recommended_ppe",
        "certified_label",
        "ansi_z535_label",
        "label_svg",
        "arc_flash_label",
    )
    for key in forbidden_keys:
        assert key not in res, f"Forbidden PPE/label recommendation key present: {key}"


def test_no_disclaimer_path_remains_for_simplified_results() -> None:
    """Review item 2: the API never attaches the educational disclaimer to a simplified result
    (it rejects arc_flash instead) and the exporter carries the quarantine notice."""
    root = Path(__file__).resolve().parent.parent
    studies_src = " ".join((root / "api" / "studies.py").read_text(encoding="utf-8").split())
    export_src = " ".join(
        (root / "api" / "services" / "export_generator.py").read_text(encoding="utf-8").split()
    )
    for label, src in (("api/studies.py", studies_src), ("export_generator.py", export_src)):
        collapsed = src.replace('" "', "")
        assert "strictly per IEEE" not in collapsed, f"{label} still claims strictly per IEEE"
    assert "_apply_arc_flash_study_disclaimer" not in studies_src, "disclaimer path must be gone"
    assert SUPERSEDED_DISCLAIMER not in export_src, "exporter must not print the screening disclaimer"
    assert "ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE" in export_src, "exporter must state the quarantine"
    assert "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED" in studies_src, "API must name the quarantine"
