# CAD & BIM Integration — Engineering User Guide

## 1. Supported Workflows in AhmedETAP Chat

From `ChatWorkspace`, engineers (`engineer`, `lead_engineer`, `checker`, `admin`) can generate verified 2D drawings and 3D BIM payloads directly from power-system studies:

1. **Single-Line Diagrams (`CAD_SLD_DXF_EXPORT` / `AUTOCAD_DRAWING`):**
   - Generates standards-compliant DXF (`R2018`) + server PNG preview + Title Block verification stamp.
   - When `cad_desktop_bridge` and `autocad_drawing` are enabled on a Windows workstation with AutoCAD installed, commands draw live layers (`E-POWR-BUS-MV`, `E-POWR-BUS-LV`, `E-POWR-XFMR`, `E-POWR-FEED`, `E-POWR-SWGR`), plot vector PDF, and capture visual previews.
2. **Protection Schematics (`draw_protection_schematic`):**
   - Renders explicit relay ANSI codes (`50/51`, `87T`, etc.) and trip circuits on `E-POWR-PROT` / `E-POWR-CTRL`.
3. **Panel & Cable Schedules (`create_panel_schedule`, `create_cable_schedule`):**
   - Produces structured electrical schedule tables and AutoCAD annotation commands from verified circuit/cable lists.
4. **Revit 69-Category Sync & Conduit Sizing (`REVIT_SYNC` / `BIM_REVIT_EXPORT`):**
   - Normalizes metric electrical parameters (V, kVA, A, mm), enforces M-1 deterministic element IDs (`AHMEDETAP_<TYPE>_<HASH>`), classifies `ExportFidelity`, and sizes conduits per IEC 60364-5-52.

---

## 2. Understanding Verification Stamps & Data Gaps

| Stamp | Meaning | Action Required |
|---|---|---|
| `VERIFIED` | All required study inputs were supplied explicitly and reconciled. | Ready for engineering review. |
| `PRELIMINARY` | Optional attributes (such as `voltage_pu` or `angle_deg`) used documented defaults (`ASSUMPTION:*`). | Validate preliminary values before issue for construction. |
| `INCOMPLETE` | Essential fields were missing (`INSUFFICIENT_DATA:*`) or study had zero elements (`EMPTY_STUDY_NO_ELEMENTS`). | Provide missing network data and re-run study. |

---

## 3. Role & Dual-Control Safeguards

- `viewer` and `anonymous` roles are rejected (HTTP 403) on CAD/BIM exports and bridge commands.
- High-risk desktop actions (`export_dwg` / `save_as`, `capture_screen`, `send_command`) require explicit operator confirmation (`approved=true`).
- Stale study BIM exports fail closed with HTTP `409 STALE_STUDY_REQUIRES_RECOMPUTATION` unless explicitly acknowledged with `acknowledge_stale=true`.
