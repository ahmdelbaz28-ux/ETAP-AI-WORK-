"""Launch audit R15 (2026-12-27): honest 422 for missing mandatory engineering inputs.

Defect observed on the live HF Space: agent/native fail-closed guards
(INSUFFICIENT_ENGINEERING_INPUT, "Missing required arc flash parameter(s)",
"must be provided", "Missing mandatory parameters") surfaced as HTTP 500
"Calculation failed ..." — reading like a platform defect when the actual
cause is a client-side request with incomplete engineering inputs.

These are client-caused request problems and must be an honest 422 with the
sanitized, actionable error message. Regression tests pin the API-boundary
classification (`api.shared_handlers._format_canonical_study_response`).
"""

from __future__ import annotations

import api.shared_handlers as sh


class _CanonicalRes:
    """Minimal canonical-result stub matching the failing path shape."""

    def __init__(self, err_msg: str, status: str = "error"):
        self.success = False
        self.status = status
        self.warnings: list = []
        self.errors = [err_msg]
        self.data: dict = {}
        self.provenance: dict = {}


def test_insufficient_engineering_input_is_422_not_500():
    msg = (
        "INSUFFICIENT_ENGINEERING_INPUT: Motor starting analysis (full) requires explicit "
        "engineering parameters: source_impedance_r_pu and source_impedance_x_pu. "
        "Synthetic or random defaults are strictly forbidden in production."
    )
    out = sh._format_canonical_study_response("motor_starting", _CanonicalRes(msg))
    assert out["_status"] == 422, f"expected 422, got {out.get('_status')}: {out.get('error')}"
    assert "source_impedance_r_pu" in out.get("error", "")


def test_missing_required_arc_flash_params_is_422_not_500():
    msg = (
        "Missing required arc flash parameter(s): arc_gap_mm, electrode_config, "
        "enclosure_type. Silent default parameter injection (VCB/box/508mm/etc) is "
        "prohibited per life safety rules (fail-closed)."
    )
    out = sh._format_canonical_study_response("arc_flash", _CanonicalRes(msg))
    assert out["_status"] == 422, f"expected 422, got {out.get('_status')}: {out.get('error')}"
    assert "arc_gap_mm" in out.get("error", "")


def test_engine_must_be_provided_errors_are_422():
    for msg in (
        "bus_id must be provided for fault study",
        "upstream_relay_id, downstream_relay_id, and fault_currents must be provided",
    ):
        out = sh._format_canonical_study_response("short_circuit", _CanonicalRes(msg))
        assert out["_status"] == 422, f"expected 422 for: {msg}"


def test_missing_mandatory_parameters_is_422():
    msg = "SCHEMA_VALIDATION_FAILED: Missing mandatory parameters: ['bus_id']"
    out = sh._format_canonical_study_response("short_circuit", _CanonicalRes(msg, status="failed"))
    assert out["_status"] == 422


def test_genuine_internal_failure_stays_500():
    """Non-input internal failures must NOT be masked as 422."""
    msg = "Disk I/O error while persisting study result"
    out = sh._format_canonical_study_response("load_flow", _CanonicalRes(msg))
    assert out["_status"] == 500


def test_earth_grid_and_stability_input_errors_are_422():
    for msg in (
        "INSUFFICIENT_ENGINEERING_INPUT: Earth grid analysis (full) requires explicit "
        "engineering parameters: rho_soil (or soil_resistivity_ohm_m), grid_length_m.",
        "INSUFFICIENT_ENGINEERING_INPUT: Stability analysis (critical_clearing_time) requires "
        "explicit engineering parameters: smib_E.",
    ):
        out = sh._format_canonical_study_response("earth_grid", _CanonicalRes(msg))
        assert out["_status"] == 422


def test_cable_short_circuit_inadequate_is_422_not_500():
    """A completed catalog scan whose verdict is 'cable inadequate' is an
    actionable client constraint, not a platform failure."""
    msg = "Short-circuit rating inadequate: utilization ratio 6.23"
    out = sh._format_canonical_study_response("cable_sizing", _CanonicalRes(msg))
    assert out["_status"] == 422, f"expected 422, got {out.get('_status')}"
    assert "6.23" in out.get("error", "")


def test_no_suitable_cable_is_422_not_500():
    msg = "No suitable cable found meeting all criteria"
    out = sh._format_canonical_study_response("cable_sizing", _CanonicalRes(msg))
    assert out["_status"] == 422, f"expected 422, got {out.get('_status')}"
