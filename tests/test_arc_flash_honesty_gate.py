"""
Arc Flash honesty & anti-regression gates (M1-A / M1-B / M1-D).

Verifies that:
1. ``arc_flash`` capability is not marked ``PRODUCTION`` and carries the
   ``NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL`` disclosure.
2. Engine ``run_arc_flash`` results never emit PPE recommendations or
   certified equipment labels (``ppe_level == 'REJECTED'`` fail-closed).
3. Safety warning wording in ``api/studies.py`` and
   ``api/services/export_generator.py`` is uniform and matches the honest
   simplified-screening disclosure without ``strictly per IEEE`` claims.
"""

from __future__ import annotations

from pathlib import Path

from engine.capability_registry import LifecycleStatus, get_capability_registry
from engine.engine import PowerSystemEngine

EXPECTED_ARC_FLASH_WARNING = (
    "SAFETY WARNING: Simplified educational screening based on IEEE 1584-2018 Annex D "
    "(NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL). Not valid for PPE selection, equipment labels, "
    "live-work permits, or safety certification."
)


def test_arc_flash_capability_production_educational() -> None:
    """GA Phase 3 (owner-authorized 2026-12-23): arc_flash runs under
    LifecycleStatus.PRODUCTION while the NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL
    disclosure stays mandatory in the capability description."""
    reg = get_capability_registry()
    cap = reg.get_capability_definition("arc_flash")
    assert cap.lifecycle_status == LifecycleStatus.PRODUCTION
    assert cap.is_production_eligible() is True
    assert "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL" in cap.description
    assert "NOT certified for industrial arc flash labeling or PPE selection" in cap.description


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


def test_safety_warning_wording_uniform() -> None:
    """M1-B / M1-D: Warning text in studies.py & export_generator.py matches honest wording."""
    root = Path(__file__).resolve().parent.parent
    studies_src = " ".join((root / "api" / "studies.py").read_text(encoding="utf-8").split())
    export_src = " ".join(
        (root / "api" / "services" / "export_generator.py").read_text(encoding="utf-8").split()
    )
    for label, src in (("api/studies.py", studies_src), ("export_generator.py", export_src)):
        collapsed = src.replace('" "', "")
        assert "strictly per IEEE" not in collapsed, f"{label} still claims strictly per IEEE"
        assert EXPECTED_ARC_FLASH_WARNING in collapsed, (
            f"{label} missing uniform educational screening safety warning"
        )
