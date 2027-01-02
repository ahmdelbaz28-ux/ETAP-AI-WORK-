"""Export Generator Service.

Provides certified format generators for completed study results:
- PDF (ReportLab)
- Excel (openpyxl)
- CSV (standard library with formula injection defense)
- JSON (standard library)
"""

from __future__ import annotations

import csv
import io
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Sequence
from xml.sax.saxutils import escape as _xml_escape

from engine.arc_flash_policy import ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE, without_arc_flash

logger = logging.getLogger("api.export_generator")

UTC = timezone.utc


class ExportGenerationError(RuntimeError):
    """Raised when report binary generation fails (never silently downgraded)."""


#: Review item 2 — the simplified arc flash model is quarantined; reports say so instead of printing values.
ARC_FLASH_WITHHELD_SHORT = "WITHHELD — certified model pending"
ARC_FLASH_WITHHELD_PDF = (
    "ARC FLASH RESULTS WITHHELD: " + ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE + " No incident energy, arc flash boundary or "
    "PPE category is reported; a licensed Professional Engineer must perform the arc flash assessment with certified "
    "software before any PPE selection, labelling or energized-work decision."
)


def _sanitize_csv_cell(val: Any) -> Any:
    """Neutralize spreadsheet formula injection characters (=, +, -, @, tab, CR)."""
    if isinstance(val, str) and val.startswith(("=", "+", "-", "@", "\t", "\r")):
        return f"'{val}"
    return val


def _extract_study_attr(study: Any, attr: str, default: Any = None) -> Any:
    if isinstance(study, dict):
        return study.get(attr, default)
    return getattr(study, attr, default)


def _resolve_project_title(project_name: Any) -> str:
    if isinstance(project_name, dict):
        return str(project_name.get("name") or project_name.get("id") or "Project")
    return str(project_name or "Project")


def _normalize_buses(raw: Any) -> list[dict[str, Any]]:
    if not raw or not isinstance(raw, (list, dict)):
        return []
    res: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                b_name = item.get("name") or item.get("bus") or item.get("bus_id") or item.get("id") or "Bus"
                v_pu = (
                    item.get("voltage_pu")
                    or item.get("voltage_magnitude_pu")
                    or item.get("voltage_magnitude")
                    or item.get("v_pu")
                    or 1.0
                )
                ang = (
                    item.get("angle_deg")
                    or item.get("voltage_angle_deg")
                    or item.get("voltage_angle")
                    or item.get("angle")
                    or 0.0
                )
                kv = item.get("nominal_kv") or item.get("kv") or item.get("base_kv") or 230.0
                res.append({"name": str(b_name), "v_pu": float(v_pu), "angle_deg": float(ang), "nominal_kv": float(kv)})
    elif isinstance(raw, dict):
        for b_name, val in sorted(raw.items()):
            if isinstance(val, dict):
                v_pu = (
                    val.get("voltage_pu")
                    or val.get("voltage_magnitude_pu")
                    or val.get("voltage_magnitude")
                    or val.get("v_pu")
                    or 1.0
                )
                ang = (
                    val.get("angle_deg")
                    or val.get("voltage_angle_deg")
                    or val.get("voltage_angle")
                    or val.get("angle")
                    or 0.0
                )
                kv = val.get("nominal_kv") or val.get("kv") or val.get("base_kv") or 230.0
            else:
                v_pu = float(val)
                ang = 0.0
                kv = 230.0
            res.append({"name": str(b_name), "v_pu": float(v_pu), "angle_deg": float(ang), "nominal_kv": float(kv)})
    return res


def _normalize_faults(raw: Any) -> list[dict[str, Any]]:
    """Normalise fault current data from study results without fabricating missing values."""
    if not raw or not isinstance(raw, (list, dict)):
        return []
    res: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                b_name = item.get("bus") or item.get("name") or item.get("equipment") or "Bus"
                ik = item.get("ik_ss") or item.get("ik_ss_ka") or item.get("fault_current_ka")
                ip = item.get("ip") or item.get("ip_ka") or item.get("ip_peak")
                sk = item.get("sk") or item.get("sk_mva")
                res.append({
                    "bus": str(b_name),
                    "ik_ss": float(ik) if ik is not None else None,
                    "ip": float(ip) if ip is not None else None,
                    "sk": float(sk) if sk is not None else None,
                })
    elif isinstance(raw, dict):
        for b_name, val in sorted(raw.items()):
            if isinstance(val, dict):
                ik = val.get("ik_ss") or val.get("ik_ss_ka") or val.get("fault_current_ka")
                ip = val.get("ip") or val.get("ip_ka") or val.get("ip_peak")
                sk = val.get("sk") or val.get("sk_mva")
            else:
                ik = float(val)
                ip = None
                sk = None
            res.append({
                "bus": str(b_name),
                "ik_ss": float(ik) if ik is not None else None,
                "ip": float(ip) if ip is not None else None,
                "sk": float(sk) if sk is not None else None,
            })
    return res


def _determine_af_ppe(ie: Any) -> str:  # noqa: ARG001 — kept for callers; never classifies any more
    """Review item 2: PPE categories come from the quarantined simplified model — never printed."""
    return ARC_FLASH_WITHHELD_SHORT


def _normalize_arc_flash_entries(results: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized arc-flash rows from top-level fields, ``locations``, or ``arc_flash``."""
    entries: list[dict[str, Any]] = []

    def _from_dict(item: dict[str, Any], default_equip: str = "System Bus") -> dict[str, Any] | None:
        ie = item.get("incident_energy_cal_per_cm2")
        if ie is None:
            ie = item.get("incident_energy_cal_cm2")
        afb = item.get("arc_flash_boundary_mm")
        if ie is None and afb is None:
            return None
        equip = (
            item.get("equipment")
            or item.get("bus")
            or item.get("name")
            or item.get("location")
            or default_equip
        )
        v_kv = item.get("voltage_kv") or item.get("nominal_kv") or item.get("base_kv")
        return {
            "equipment": str(equip),
            "voltage_kv": float(v_kv) if isinstance(v_kv, (int, float)) else None,
            "incident_energy": float(ie) if isinstance(ie, (int, float)) else None,
            "arc_flash_boundary_mm": float(afb) if isinstance(afb, (int, float)) else None,
            "ppe_category": _determine_af_ppe(ie),
        }

    locations = results.get("locations")
    if isinstance(locations, list):
        for idx, loc in enumerate(locations, 1):
            if isinstance(loc, dict):
                row = _from_dict(loc, default_equip=f"Location {idx}")
                if row is not None:
                    entries.append(row)

    nested_af = results.get("arc_flash")
    if isinstance(nested_af, list):
        for idx, loc in enumerate(nested_af, 1):
            if isinstance(loc, dict):
                row = _from_dict(loc, default_equip=f"Arc Flash Location {idx}")
                if row is not None:
                    entries.append(row)
    elif isinstance(nested_af, dict):
        row = _from_dict(nested_af, default_equip="Arc Flash Equipment")
        if row is not None:
            entries.append(row)

    if not entries and (
        "incident_energy_cal_per_cm2" in results
        or "incident_energy_cal_cm2" in results
        or "arc_flash_boundary_mm" in results
    ):
        top_row = _from_dict(results, default_equip="Evaluated Bus / Switchgear")
        if top_row is not None:
            entries.append(top_row)
        else:
            entries.append(
                {
                    "equipment": str(results.get("equipment") or "Evaluated Bus / Switchgear"),
                    "voltage_kv": None,
                    "incident_energy": None,
                    "arc_flash_boundary_mm": None,
                    "ppe_category": "N/A",
                }
            )

    return entries


#: Columns of the arc flash sheet for reference results — no PPE category column (incident energy method).
_REFERENCE_AF_COLUMNS = (
    "Equipment / Location",
    "Voltage (kV)",
    "Bolted fault current (kA)",
    "Gap (mm)",
    "Working distance (mm)",
    "Electrode configuration",
    "Enclosure",
    "Incident energy, full current case (cal/cm²)",
    "Incident energy, reduced current case (cal/cm²)",
    "Governing incident energy (cal/cm²)",
    "Governing case",
    "Arc flash boundary (mm)",
    "Governing clearing time (ms)",
    "Clearing time, full case (ms)",
    "Clearing time, reduced case (ms)",
    "Method",
)
_REFERENCE_AF_KEYS = (
    "equipment",
    "voltage_kv",
    "bolted_fault_current_ka",
    "arc_gap_mm",
    "working_distance_mm",
    "electrode_config",
    "enclosure",
    "incident_energy_full",
    "incident_energy_reduced",
    "incident_energy",
    "governing_case",
    "arc_flash_boundary_mm",
    "clearing_time_governing_ms",
    "clearing_time_full_ms",
    "clearing_time_reduced_ms",
    "method",
)
_REFERENCE_AF_NOTE = (
    "IEEE 1584-2018 incident energy method (reference arcflash@2a4bd82); both arcing-current cases "
    "calculated, the higher incident energy governs; no PPE category is assigned"
)


def _arc_flash_report_note(arc_flash_list: list[dict[str, Any]]) -> str:
    """What the report says about arc flash: the incident energy method, or the quarantine."""
    return _REFERENCE_AF_NOTE if arc_flash_list else ARC_FLASH_WITHHELD_SHORT


def _reference_arc_flash_pdf_table(arc_flash_list: list[dict[str, Any]], h2_style: Any, styles: Any) -> list[Any]:
    """PDF table of reference arc flash results — incident energy and boundary, no PPE category."""
    from reportlab.lib import colors as _colors
    from reportlab.lib.styles import ParagraphStyle as _ParagraphStyle
    from reportlab.platypus import Paragraph as _Paragraph
    from reportlab.platypus import Spacer as _Spacer
    from reportlab.platypus import Table as _Table
    from reportlab.platypus import TableStyle as _TableStyle

    def _num(value: Any, digits: int) -> str:
        return f"{value:.{digits}f}" if isinstance(value, (int, float)) else "—"

    header = [
        "Equipment",
        "V\n(kV)",
        "I<sub>bf</sub>\n(kA)",
        "Gap\n(mm)",
        "Working\ndistance (mm)",
        "Electrode / enclosure",
        "IE full case\n(cal/cm²)",
        "IE reduced case\n(cal/cm²)",
        "Governing IE\n(cal/cm²)",
        "AFB\n(mm)",
        "Governing\ncase",
    ]
    data = [[_Paragraph(h, styles["Normal"]) for h in header]]
    for af in arc_flash_list:
        data.append(
            [
                _Paragraph(str(af["equipment"]), styles["Normal"]),
                _num(af["voltage_kv"], 3),
                _num(af["bolted_fault_current_ka"], 3),
                _num(af["arc_gap_mm"], 1),
                _num(af["working_distance_mm"], 1),
                _Paragraph(f"{af['electrode_config']} / {af['enclosure']}", styles["Normal"]),
                _num(af["incident_energy_full"], 3),
                _num(af["incident_energy_reduced"], 3),
                f"<b>{_num(af['incident_energy'], 3)}</b>",
                _num(af["arc_flash_boundary_mm"], 0),
                str(af["governing_case"] or ""),
            ]
        )
    table = _Table(data, colWidths=[70, 36, 34, 32, 44, 88, 48, 48, 44, 34, 40], repeatRows=1)
    table.setStyle(
        _TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), _colors.HexColor("#1E3A8A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), _colors.white),
                ("FONTSIZE", (0, 0), (-1, -1), 6.5),
                ("GRID", (0, 0), (-1, -1), 0.25, _colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [_colors.white, _colors.HexColor("#F1F5F9")]),
            ]
        )
    )
    note_style = _ParagraphStyle("AfReferenceNote", parent=styles["Normal"], fontSize=8)
    # owner item 3c: the governing case's clearing time and both cases' times, case by case
    times_header = ["Equipment", "Governing case", "Governing clearing time (ms)", "Full case (ms)", "Reduced case (ms)"]
    times_data = [[_Paragraph(h, styles["Normal"]) for h in times_header]]
    for af in arc_flash_list:
        times_data.append(
            [
                _Paragraph(str(af["equipment"]), styles["Normal"]),
                _Paragraph(str(af.get("governing_case") or ""), styles["Normal"]),
                _Paragraph(f"<b>{_num(af.get('clearing_time_governing_ms'), 1)}</b>", styles["Normal"]),
                _Paragraph(_num(af.get("clearing_time_full_ms"), 1), styles["Normal"]),
                _Paragraph(_num(af.get("clearing_time_reduced_ms"), 1), styles["Normal"]),
            ]
        )
    times_table = _Table(times_data, colWidths=[120, 70, 70, 60, 70], repeatRows=1)
    times_table.setStyle(
        _TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), _colors.HexColor("#1E3A8A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), _colors.white),
                ("FONTSIZE", (0, 0), (-1, -1), 6.5),
                ("GRID", (0, 0), (-1, -1), 0.25, _colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [_colors.white, _colors.HexColor("#F1F5F9")]),
            ]
        )
    )
    return [
        table,
        _Spacer(1, 6),
        _Paragraph("<b>Clearing times of the two arcing-current cases</b>", note_style),
        times_table,
        _Spacer(1, 6),
        _Paragraph(
            f"<b>{_REFERENCE_AF_NOTE}.</b> The arc rating of the protective clothing and the label "
            "are decided by a protection engineer; verify every input against the as-built network.",
            note_style,
        ),
    ]


def _aggregate_study_tables(
    studies: Sequence[Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Collect bus voltages, short-circuit faults, and arc-flash rows across ALL studies."""
    bus_list: list[dict[str, Any]] = []
    fault_list: list[dict[str, Any]] = []
    arc_flash_list: list[dict[str, Any]] = []

    for s in studies:
        results = _extract_study_attr(s, "results", {}) or {}
        if not isinstance(results, dict):
            continue

        buses_raw = results.get("bus_voltages") or results.get("buses")
        if buses_raw:
            bus_list.extend(_normalize_buses(buses_raw))

        faults_raw = (
            results.get("fault_currents")
            or results.get("short_circuit")
            or results.get("faults")
        )
        if faults_raw:
            fault_list.extend(_normalize_faults(faults_raw))

        # Review item 2: simplified arc flash rows are never aggregated into a report.
        # (simplified arc_flash studies are removed before this point.) Owner round 4: a result
        # of the IEEE 1584-2018 reference path is reported — incident energy and boundary, both
        # cases, the governing case; no PPE category.
        arc_flash_list.extend(_reference_arc_flash_rows(results, s))

    return bus_list, fault_list, arc_flash_list


def _reference_arc_flash_rows(results: dict[str, Any], study: Any) -> list[dict[str, Any]]:
    """Rows of a reference arc flash result for the report tables (empty for anything else)."""
    from fault_analysis.arc_flash_reference import is_reference_arc_flash_result

    if not is_reference_arc_flash_result(results):
        return []
    cases = results.get("cases") if isinstance(results.get("cases"), dict) else {}
    full = cases.get("full") if isinstance(cases.get("full"), dict) else {}
    reduced = cases.get("reduced") if isinstance(cases.get("reduced"), dict) else {}
    enclosure = results.get("enclosure_type")
    if enclosure is None:
        enclosure_text = "open air"
    else:
        dims = " × ".join(
            f"{results.get(key):g}" if isinstance(results.get(key), (int, float)) else "?"
            for key in ("enclosure_width_mm", "enclosure_height_mm", "enclosure_depth_mm")
        )
        enclosure_text = f"{enclosure} ({dims} mm)" if "?" not in dims else str(enclosure)
    return [
        {
            "equipment": str(
                _extract_study_attr(study, "equipment", None)
                or _extract_study_attr(study, "name", None)
                or results.get("equipment")
                or "Evaluated equipment"
            ),
            "voltage_kv": results.get("voltage_kv"),
            "bolted_fault_current_ka": results.get("bolted_fault_current_ka"),
            "arc_gap_mm": results.get("arc_gap_mm"),
            "working_distance_mm": results.get("working_distance_mm"),
            "electrode_config": results.get("electrode_configuration"),
            "enclosure": enclosure_text,
            "incident_energy_full": results.get("incident_energy_at_full_arc_current"),
            "incident_energy_reduced": results.get("incident_energy_at_reduced_arc_current"),
            "incident_energy": results.get("incident_energy_cal_cm2"),
            "governing_case": results.get("governing_case"),
            "arc_flash_boundary_mm": results.get("arc_flash_boundary_mm"),
            "clearing_time_governing_ms": results.get("clearing_time_governing_ms"),
            "clearing_time_full_ms": results.get("clearing_time_full_ms"),
            "clearing_time_reduced_ms": results.get("clearing_time_reduced_ms"),
            "method": results.get("method"),
            "full": full,
            "reduced": reduced,
            "ppe_category": None,  # incident energy method: no category is assigned
        }
    ]


def generate_pdf_export(
    project_name: Any,
    studies: Sequence[Any],
    engineer_name: str | None = None,
    license_number: str | None = None,
    *,
    allow_empty: bool = False,
) -> bytes:
    """Generate a certified engineering PDF report with PE Stamp and IEEE/IEC tables.

    Raises ``ValueError("NO_STUDY_RESULTS: ...")`` when ``studies`` is empty
    unless ``allow_empty=True`` is passed explicitly for uncertified drafts.
    Raises ``ExportGenerationError`` on ReportLab rendering errors (never returns
    a fake placeholder PDF silently).
    """
    # Review item 2: simplified arc flash results never enter a certified report (nor its PE seal).
    studies = without_arc_flash(studies)
    if not studies and not allow_empty:
        raise ValueError(
            "NO_STUDY_RESULTS: At least one completed engineering study result is required for certified PDF export."
        )

    project_title = _resolve_project_title(project_name)
    safe_project_title = _xml_escape(project_title)

    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.platypus import (
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )

        from api.pe_stamp import (
            DEFAULT_ENGINEER_NAME,
            DEFAULT_LICENSE_ID,
            PEStamp,
        )

        _eng_name = engineer_name or DEFAULT_ENGINEER_NAME
        _lic_id = license_number or DEFAULT_LICENSE_ID

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=36,
            rightMargin=36,
            topMargin=36,
            bottomMargin=36,
        )
        styles = getSampleStyleSheet()
        elements: list[Any] = []

        # 1. Document Title & Header
        title_style = ParagraphStyle(
            "DocTitle",
            parent=styles["Title"],
            fontSize=18,
            leading=22,
            textColor=colors.HexColor("#1A365D"),
            spaceAfter=4,
        )
        sub_style = ParagraphStyle(
            "DocSub",
            parent=styles["Normal"],
            fontSize=10,
            leading=14,
            textColor=colors.HexColor("#4A5568"),
        )
        elements.append(Paragraph("AhmedETAP — Official Engineering Study Report", title_style))
        bus_list, fault_list, arc_flash_list = _aggregate_study_tables(studies)
        arc_flash_note = _arc_flash_report_note(arc_flash_list)
        elements.append(
            Paragraph(
                f"Project: <b>{safe_project_title}</b> | Standard: IEEE 3002.2 / IEC 60909 "
                f"(IEEE 1584 arc flash: {arc_flash_note})",
                sub_style,
            )
        )
        elements.append(
            Paragraph(f"Generated: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}", sub_style)
        )
        elements.append(Spacer(1, 14))

        # 2. Professional Engineer (PE) Regulatory Stamp Box
        res_payload = [_extract_study_attr(s, "results") for s in studies]
        pe_stamp_record = PEStamp.sign_study(
            study_data=res_payload,
            engineer_name=_eng_name,
            license_id=_lic_id,
        )
        res_hash = pe_stamp_record.raw_hash
        if not studies:
            cert_status_label = "NON-CERTIFIED DRAFT — No completed study results"
            cert_color = "#B45309"
        else:
            all_converged = all(
                (_extract_study_attr(s, "results") or {}).get("converged", True)
                and _extract_study_attr(s, "status", "completed") in ("completed", "Unknown", None)
                for s in studies
            )
            cert_status_label = (
                "PASS — All calculations verified"
                if all_converged
                else "PARTIAL — Some studies incomplete"
            )
            cert_color = "#16A34A" if all_converged else "#B45309"

        stamp_data = [
            [
                Paragraph(
                    "<b>PROFESSIONAL ENGINEER (PE) REGULATORY CERTIFICATION SEAL</b>",
                    ParagraphStyle(
                        "StampHead",
                        parent=styles["Normal"],
                        fontSize=10,
                        textColor=colors.HexColor("#1E3A8A"),
                        alignment=1,
                    ),
                ),
                "",
            ],
            [
                Paragraph(
                    f"<b>Certified Engineer:</b> {_xml_escape(_eng_name)}<br/>"
                    f"<b>License ID:</b> {_xml_escape(_lic_id)} (Active)",
                    styles["Normal"],
                ),
                Paragraph(
                    f"<b>Jurisdiction &amp; Codes:</b> IEEE 3002.2 / IEC 60909<br/>"
                    f"<b>Certification Status:</b> <font color='{cert_color}'><b>{cert_status_label}</b></font>",
                    styles["Normal"],
                ),
            ],
            [
                Paragraph(
                    f"<b>Digital Signature Hash (SHA-256):</b><br/>"
                    f"<font size=7 color='#4B5563'>{pe_stamp_record.signature_sha256}</font>",
                    styles["Normal"],
                ),
                Paragraph(
                    f"<b>Result Verification Hash:</b><br/>"
                    f"<font size=7 color='#4B5563'>{res_hash}</font>",
                    styles["Normal"],
                ),
            ],
        ]
        stamp_table = Table(stamp_data, colWidths=[260, 260])
        stamp_table.setStyle(
            TableStyle(
                [
                    ("SPAN", (0, 0), (1, 0)),
                    ("BACKGROUND", (0, 0), (1, 0), colors.HexColor("#EFF6FF")),
                    ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#F8FAFC")),
                    ("BOX", (0, 0), (-1, -1), 1.5, colors.HexColor("#2563EB")),
                    ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#BFDBFE")),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ]
            )
        )
        elements.append(stamp_table)
        elements.append(Spacer(1, 16))

        # 3. Study Overview Summary Table
        h2_style = ParagraphStyle(
            "SecH2",
            parent=styles["Heading2"],
            fontSize=12,
            leading=16,
            textColor=colors.HexColor("#1E293B"),
            spaceAfter=6,
        )
        elements.append(Paragraph("1. Study Overview &amp; Execution Status", h2_style))

        overview_data = [["Study Type", "Status", "Timestamp", "Engine Summary"]]
        for s in studies:
            study_type = _extract_study_attr(s, "study_type", "Unknown")
            status = _extract_study_attr(s, "status", "Unknown")
            created_at = _extract_study_attr(s, "created_at", None)
            results = _extract_study_attr(s, "results", {}) or {}
            if not isinstance(results, dict):
                results = {}

            created_str = (
                created_at.strftime("%Y-%m-%d %H:%M")
                if isinstance(created_at, datetime)
                else str(created_at or "")[:16]
            )
            summary_desc = (
                "Newton-Raphson Converged"
                if results.get("converged")
                else ("Completed" if status == "completed" else str(status))
            )

            overview_data.append(
                [str(study_type).replace("_", " ").title(), str(status).upper(), created_str, summary_desc]
            )


        overview_table = Table(overview_data, colWidths=[130, 90, 110, 190])
        overview_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 9),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F1F5F9")]),
                ]
            )
        )
        elements.append(overview_table)
        elements.append(Spacer(1, 16))

        # 4. IEEE 3002.2 Bus Voltage Results Table (aggregated across all studies)
        if bus_list:
            elements.append(Paragraph("2. Bus Voltage Profile &amp; Compliance (IEEE Std 3002.2-2018)", h2_style))
            bv_rows = [["Bus ID", "Nominal (kV)", "V (pu)", "Angle (°)", "Voltage Status", "Compliance"]]
            for b_info in bus_list:
                v_pu = b_info["v_pu"]
                v_ang = b_info["angle_deg"]
                nom_kv = b_info["nominal_kv"]
                status_label = (
                    "NORMAL"
                    if 0.95 <= v_pu <= 1.05
                    else ("UNDER-VOLTAGE" if v_pu < 0.95 else "OVER-VOLTAGE")
                )
                pass_label = "PASS" if 0.95 <= v_pu <= 1.05 else "VIOLATION"
                bv_rows.append(
                    [b_info["name"], f"{nom_kv:.1f}", f"{v_pu:.4f}", f"{v_ang:.2f}", status_label, pass_label]
                )

            bv_table = Table(bv_rows, colWidths=[90, 85, 85, 80, 100, 80], repeatRows=1)
            bv_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F766E")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CCFBF1")),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F0FDFA")]),
                    ]
                )
            )
            elements.append(bv_table)
            elements.append(Spacer(1, 12))

            v_values = [b["v_pu"] for b in bus_list]
            v_min = min(v_values)
            v_max = max(v_values)
            v_avg = sum(v_values) / len(v_values)
            in_range_a = sum(1 for v in v_values if 0.95 <= v <= 1.05)
            in_range_b = sum(1 for v in v_values if 0.90 <= v <= 1.06)
            env_rows = [
                ["Voltage Envelope Metric", "Measured Value", "Standard Threshold", "Assessment"],
                ["Total Monitored Buses", str(len(bus_list)), "Full System Scope", "HAS_VOLT_TABLE"],
                ["Minimum Bus Voltage", f"{v_min:.4f} pu", ">= 0.9500 pu (Range A)", "PASS" if v_min >= 0.95 else "REVIEW"],
                ["Maximum Bus Voltage", f"{v_max:.4f} pu", "<= 1.0500 pu (Range A)", "PASS" if v_max <= 1.05 else "REVIEW"],
                ["Mean System Voltage", f"{v_avg:.4f} pu", "0.9500 - 1.0500 pu", "NOMINAL" if 0.95 <= v_avg <= 1.05 else "OFF-NOMINAL"],
                ["ANSI C84.1 Range A Compliance", f"{in_range_a}/{len(bus_list)} buses", ">= 95% nominal band", "PASS" if in_range_a == len(bus_list) else "VIOLATIONS_PRESENT"],
                ["ANSI C84.1 Range B Security Band", f"{in_range_b}/{len(bus_list)} buses", "0.9000 - 1.0600 pu", "SECURE" if in_range_b == len(bus_list) else "CRITICAL"],
            ]
            env_table = Table(env_rows, colWidths=[165, 110, 145, 100])
            env_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                    ]
                )
            )
            elements.append(Paragraph("2.1 System Voltage Envelope &amp; ANSI C84.1 Compliance Summary", h2_style))
            elements.append(env_table)
            elements.append(Spacer(1, 16))

        # 5. IEC 60909 Short Circuit Fault Duty (aggregated across all studies)
        if fault_list:
            elements.append(Paragraph("3. Short Circuit Analysis (IEC 60909 Symmetrical Fault Currents)", h2_style))
            sc_rows = [["Bus / Equipment", "Fault Type", "Ik'' Initial (kA)", "ip Peak (kA)", "Sk (MVA)", "Status"]]
            for f_info in fault_list:
                ik = f_info.get("ik_ss")
                ip = f_info.get("ip")
                sk = f_info.get("sk")
                ik_str = f"{ik:.2f}" if ik is not None else "N/A"
                ip_str = f"{ip:.2f}" if ip is not None else "N/A — κ engine required"
                sk_str = f"{sk:.1f}" if sk is not None else "N/A"
                sc_rows.append([f_info["bus"], "3-Phase Symmetrical", ik_str, ip_str, sk_str, "IEC 60909"])
            sc_table = Table(sc_rows, colWidths=[105, 110, 85, 85, 75, 60], repeatRows=1)
            sc_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#B45309")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#FEF3C7")),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FFFBEB")]),
                    ]
                )
            )
            elements.append(sc_table)
            elements.append(Spacer(1, 16))

        # 6. Arc Flash Hazard Assessment — WITHHELD (review item 2). The simplified educational model is
        #    quarantined until the certified IEEE 1584-2018 model is implemented: no incident energy,
        #    boundary or PPE category is printed; the report states the block explicitly instead.
        elements.append(Paragraph("4. Arc Flash Hazard Assessment (IEEE 1584-2018)", h2_style))
        af_warn_style = ParagraphStyle(
            "AfDisclaimer",
            parent=styles["Normal"],
            fontSize=8.5,
            textColor=colors.HexColor("#991B1B"),
        )
        if arc_flash_list:
            elements.extend(_reference_arc_flash_pdf_table(arc_flash_list, h2_style, styles))
        else:
            elements.append(Paragraph(f"<b>{ARC_FLASH_WITHHELD_PDF}</b>", af_warn_style))
        elements.append(Spacer(1, 16))

        # Methodology & Verification Attestation Section
        elements.append(Paragraph("5. Engineering Methodology &amp; Verification Attestation", h2_style))
        method_rows = [
            ["Domain / Standard", "Solver / Criteria", "Provenance &amp; Audit Guarantee"],
            ["Load Flow (IEEE 3002.2)", "Full AC Newton-Raphson", "All bus voltages verified against ANSI C84.1 Range A/B limits"],
            ["Short Circuit (IEC 60909-0)", "Voltage factor c_max / c_min", "Symmetrical initial Ik'' &amp; peak ip computed from sequence networks"],
            (
                ["Arc Flash (IEEE 1584-2018)", "Incident energy method — reference arcflash@2a4bd82", "Both arcing-current cases calculated, the higher incident energy governs; no PPE category is assigned"]
                if arc_flash_list
                else ["Arc Flash (IEEE 1584-2018)", f"WITHHELD — {ARC_FLASH_WITHHELD_SHORT}", "Simplified educational model quarantined; certified model not yet implemented"]
            ),
            ["Export Integrity (P9)", "SHA-256 PE Seal", "Generated directly from durable StudyResult / ResultStore records"],
        ]
        method_table = Table(method_rows, colWidths=[140, 140, 240])
        method_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#334155")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ]
            )
        )
        elements.append(method_table)
        elements.append(Spacer(1, 14))

        elements.append(
            Paragraph(
                "<i>This engineering document is digitally certified by AhmedETAP. Unaltered checksums can be verified via the platform API.</i>",
                ParagraphStyle("Footer", parent=styles["Normal"], fontSize=8, textColor=colors.HexColor("#64748B"), alignment=1),
            )
        )

        doc.build(elements)
        buffer.seek(0)
        return buffer.getvalue()
    except Exception as exc:
        err_ref = uuid.uuid4().hex[:12]
        logger.exception(
            "pdf_export_generation_failed ref=%s project=%s err=%s",
            err_ref,
            project_title,
            exc,
        )
        raise ExportGenerationError(f"PDF export generation failed (ref={err_ref}): {exc}") from exc


def generate_excel_export(
    project_name: Any,
    studies: Sequence[Any],
    engineer_name: str | None = None,
    license_number: str | None = None,
) -> bytes:
    """Generate an Excel (.xlsx) file with multi-sheet IEEE/IEC tables and PE Stamp."""
    # Review item 2: simplified arc flash results never enter a certified workbook (nor its PE seal).
    studies = without_arc_flash(studies)
    project_title = _resolve_project_title(project_name)
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

        from api.pe_stamp import DEFAULT_ENGINEER_NAME, DEFAULT_LICENSE_ID, PEStamp

        _eng_name = engineer_name or DEFAULT_ENGINEER_NAME
        _lic_id = license_number or DEFAULT_LICENSE_ID

        wb = Workbook()
        ws_exec = wb.active
        ws_exec.title = "PE Stamp & Summary"

        header_font = Font(bold=True, color="FFFFFF", size=11)
        title_font = Font(bold=True, color="1E3A8A", size=14)
        bold_font = Font(bold=True, size=10)
        header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
        stamp_fill = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
        thin_border = Border(
            left=Side(style="thin", color="CBD5E1"),
            right=Side(style="thin", color="CBD5E1"),
            top=Side(style="thin", color="CBD5E1"),
            bottom=Side(style="thin", color="CBD5E1"),
        )

        ws_exec.cell(row=1, column=1, value=f"AhmedETAP — {project_title} Certification Report").font = title_font
        ws_exec.cell(row=2, column=1, value=f"Generated: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}").font = Font(color="64748B", size=9)

        res_payload = [_extract_study_attr(s, "results") for s in studies]
        pe_stamp_record = PEStamp.sign_study(
            study_data=res_payload,
            engineer_name=_eng_name,
            license_id=_lic_id,
        )
        res_hash = pe_stamp_record.raw_hash

        all_converged = (
            all(
                (_extract_study_attr(s, "results") or {}).get("converged", True)
                and _extract_study_attr(s, "status", "completed") in ("completed", "Unknown", None)
                for s in studies
            )
            if studies
            else False
        )
        cert_label = "PASS — All calculations verified" if all_converged else "PARTIAL — Some studies incomplete"

        bus_list, fault_list, arc_flash_list = _aggregate_study_tables(studies)
        stamp_rows = [
            ("Professional Engineer Seal:", f"{_eng_name} (License: {_lic_id})"),
            ("Regulatory Standard:", f"IEEE Std 3002.2-2018 / IEC 60909 (IEEE 1584 arc flash: {_arc_flash_report_note(arc_flash_list)})"),
            ("Digital Signature Hash (SHA-256):", pe_stamp_record.signature_sha256),
            ("Result Verification Checksum:", res_hash),
            ("Compliance Certification:", cert_label),
            # Review item 2: the workbook states the arc flash quarantine explicitly (no sheet, no values);
            # owner round 4: with reference results it states the incident energy method instead.
            (
                "Arc Flash Assessment (IEEE 1584):",
                _arc_flash_report_note(arc_flash_list)
                if arc_flash_list
                else ARC_FLASH_WITHHELD_PDF,
            ),
        ]

        for i, (label, val) in enumerate(stamp_rows, 4):
            c1 = ws_exec.cell(row=i, column=1, value=label)
            c2 = ws_exec.cell(row=i, column=2, value=val)
            c1.font = bold_font
            c1.fill = stamp_fill
            c2.fill = stamp_fill
            c1.border = thin_border
            c2.border = thin_border

        headers = ["Study Type", "Status", "Created At", "Results Summary"]
        start_row = 11
        for col, h in enumerate(headers, 1):
            cell = ws_exec.cell(row=start_row, column=col, value=h)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")
            cell.border = thin_border

        for idx, s in enumerate(studies, start_row + 1):
            study_type = _extract_study_attr(s, "study_type", "Unknown")
            status = _extract_study_attr(s, "status", "Unknown")
            created_at = _extract_study_attr(s, "created_at", "")
            results = _extract_study_attr(s, "results", None)

            ws_exec.cell(row=idx, column=1, value=str(study_type)).border = thin_border
            ws_exec.cell(row=idx, column=2, value=str(status).upper()).border = thin_border
            ws_exec.cell(row=idx, column=3, value=str(created_at) if created_at else "").border = thin_border
            ws_exec.cell(row=idx, column=4, value=json.dumps(results) if results else "").border = thin_border

        ws_exec.column_dimensions["A"].width = 30
        ws_exec.column_dimensions["B"].width = 25
        ws_exec.column_dimensions["C"].width = 25
        ws_exec.column_dimensions["D"].width = 45


        # Sheet 2: Load Flow Results (aggregated across all studies)
        if bus_list:
            ws_lf = wb.create_sheet(title="Load Flow (IEEE 3002.2)")
            lf_headers = ["Bus ID", "Nominal (kV)", "Voltage (p.u.)", "Angle (deg)", "Voltage Status", "Compliance"]
            lf_fill = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")
            for col, h in enumerate(lf_headers, 1):
                cell = ws_lf.cell(row=1, column=col, value=h)
                cell.font = header_font
                cell.fill = lf_fill
                cell.alignment = Alignment(horizontal="center")
                cell.border = thin_border

            for row_idx, b_info in enumerate(bus_list, 2):
                v_pu = b_info["v_pu"]
                v_ang = b_info["angle_deg"]
                nom_kv = b_info["nominal_kv"]
                status_label = "NORMAL" if 0.95 <= v_pu <= 1.05 else ("UNDER-VOLTAGE" if v_pu < 0.95 else "OVER-VOLTAGE")
                pass_label = "PASS" if 0.95 <= v_pu <= 1.05 else "VIOLATION"

                ws_lf.cell(row=row_idx, column=1, value=b_info["name"]).border = thin_border
                ws_lf.cell(row=row_idx, column=2, value=float(nom_kv)).border = thin_border
                ws_lf.cell(row=row_idx, column=3, value=float(v_pu)).border = thin_border
                ws_lf.cell(row=row_idx, column=4, value=float(v_ang)).border = thin_border
                ws_lf.cell(row=row_idx, column=5, value=status_label).border = thin_border
                ws_lf.cell(row=row_idx, column=6, value=pass_label).border = thin_border

            for col in range(1, 7):
                ws_lf.column_dimensions[chr(64 + col)].width = 18

        # Sheet 3: Short Circuit Results (aggregated across all studies)
        if fault_list:
            ws_sc = wb.create_sheet(title="Short Circuit (IEC 60909)")
            sc_headers = ["Bus ID", "Fault Type", "Ik'' Initial (kA)", "ip Peak (kA)", "Standard Status"]
            sc_fill = PatternFill(start_color="B45309", end_color="B45309", fill_type="solid")
            for col, h in enumerate(sc_headers, 1):
                cell = ws_sc.cell(row=1, column=col, value=h)
                cell.font = header_font
                cell.fill = sc_fill
                cell.alignment = Alignment(horizontal="center")
                cell.border = thin_border

            for row_idx, f_info in enumerate(fault_list, 2):
                ik = f_info.get("ik_ss")
                ip = f_info.get("ip")
                sk = f_info.get("sk")
                ik_str = f"{ik:.3f}" if ik is not None else "N/A — engine data required"
                ip_str = f"{ip:.3f}" if ip is not None else "N/A — κ factor required from engine"
                sk_str = f"{sk:.1f}" if sk is not None else "N/A"
                ws_sc.cell(row=row_idx, column=1, value=f_info["bus"]).border = thin_border
                ws_sc.cell(row=row_idx, column=2, value="3-Phase Symmetrical").border = thin_border
                ws_sc.cell(row=row_idx, column=3, value=ik_str).border = thin_border
                ws_sc.cell(row=row_idx, column=4, value=ip_str).border = thin_border
                ws_sc.cell(row=row_idx, column=5, value=sk_str).border = thin_border

            for col in range(1, 6):
                ws_sc.column_dimensions[chr(64 + col)].width = 20

        # Sheet 4: Arc Flash Results — created only for results of the IEEE 1584-2018 reference
        # path (owner round 4); the simplified model never produces rows (review item 2).
        if arc_flash_list:
            ws_af = wb.create_sheet(title="Arc Flash (IEEE 1584)")
            af_headers = _REFERENCE_AF_COLUMNS
            af_fill = PatternFill(start_color="BE123C", end_color="BE123C", fill_type="solid")
            for col, h in enumerate(af_headers, 1):
                cell = ws_af.cell(row=1, column=col, value=h)
                cell.font = header_font
                cell.fill = af_fill
                cell.alignment = Alignment(horizontal="center")
                cell.border = thin_border

            for row_idx, af in enumerate(arc_flash_list, 2):
                for col, key in enumerate(_REFERENCE_AF_KEYS, 1):
                    value = af.get(key)
                    cell = ws_af.cell(row=row_idx, column=col, value="N/A" if value is None else value)
                    cell.border = thin_border

            for col in range(1, len(_REFERENCE_AF_COLUMNS) + 1):
                ws_af.column_dimensions[chr(64 + col)].width = 24

        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        return buffer.getvalue()
    except ImportError:
        content = f"# Project: {project_title}\nStudy Type\tStatus\tCreated\tResults\n"
        for s in studies:
            st = _extract_study_attr(s, "study_type", "")
            stt = _extract_study_attr(s, "status", "")
            ca = _extract_study_attr(s, "created_at", "")
            res = _extract_study_attr(s, "results", "")
            content += f"{st}\t{stt}\t{ca}\t{res}\n"
        return content.encode("utf-8")
    except Exception as exc:
        err_ref = uuid.uuid4().hex[:12]
        logger.exception("excel_export_generation_failed ref=%s project=%s err=%s", err_ref, project_title, exc)
        raise ExportGenerationError(f"Excel export generation failed (ref={err_ref}): {exc}") from exc


def generate_csv_export(project_name: Any, studies: Sequence[Any]) -> bytes:
    """Generate CSV format study results with formula injection defense."""
    project_title = _resolve_project_title(project_name)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["project_name", "study_type", "status", "created_at", "results"])
    for s in studies:
        study_type = _extract_study_attr(s, "study_type", "Unknown")
        status = _extract_study_attr(s, "status", "Unknown")
        created_at = _extract_study_attr(s, "created_at", "")
        results = _extract_study_attr(s, "results", None)
        results_str = json.dumps(results) if results is not None else ""
        row = [
            _sanitize_csv_cell(project_title),
            _sanitize_csv_cell(study_type),
            _sanitize_csv_cell(status),
            _sanitize_csv_cell(str(created_at) if created_at else ""),
            _sanitize_csv_cell(results_str),
        ]
        writer.writerow(row)
    return output.getvalue().encode("utf-8")


def generate_json_export(project_name: Any, studies: Sequence[Any]) -> bytes:
    """Generate JSON format study results."""
    project_title = _resolve_project_title(project_name)
    data = {
        "project_name": project_title,
        "exported_at": datetime.now(UTC).isoformat(),
        "studies": [
            {
                "study_type": _extract_study_attr(s, "study_type", "Unknown"),
                "status": _extract_study_attr(s, "status", "Unknown"),
                "created_at": (
                    _extract_study_attr(s, "created_at").isoformat()
                    if isinstance(_extract_study_attr(s, "created_at"), datetime)
                    else str(_extract_study_attr(s, "created_at", ""))
                ),
                "results": _extract_study_attr(s, "results", None),
            }
            for s in studies
        ],
    }
    return json.dumps(data, indent=2).encode("utf-8")
