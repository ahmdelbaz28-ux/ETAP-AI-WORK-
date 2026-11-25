"""cad_bim/autocad/dxf_cloud_generator.py — Cloud DXF Generator with Title Block, Feeders, & Reconciliation.

Generates standardized engineering AutoCAD DXF (R2018) files with strict electrical layer
conventions, comprehensive Title Block, explicit feeder/branch SLD routing with FEEDER_ID
annotations, data-gap/assumption overlays, and source-to-drawing reconciliation mapping.
"""

from __future__ import annotations

import io
import logging
from typing import Any, Optional

import ezdxf
from ezdxf.audit import Auditor
from ezdxf.document import Drawing

from cad_bim.cad_models import STAMP_INCOMPLETE, SLDExportRequest

logger = logging.getLogger(__name__)


class DxfCloudGenerator:
    """Generates standardized electrical Single-Line Diagram DXF drawings."""

    # Standard CAD Electrical Layers (AIA / IEEE Standard)
    LAYERS = {
        "E-POWR-BUS-MV": {"color": 1, "desc": "Medium Voltage Busbars (Red)"},
        "E-POWR-BUS-LV": {"color": 2, "desc": "Low Voltage Busbars (Yellow)"},
        "E-POWR-XFMR": {"color": 6, "desc": "Power Transformers (Magenta)"},
        "E-POWR-FEED": {"color": 4, "desc": "Feeders and Cable Runs (Cyan)"},
        "E-POWR-SWGR": {"color": 3, "desc": "Switchgear and Circuit Breakers (Green)"},
        "E-TEXT-ANNO": {"color": 7, "desc": "Engineering Annotations (White/Black)"},
        "E-BORDER-TITLE": {"color": 5, "desc": "Drawing Border & Title Block (Blue)"},
    }

    def __init__(self, dxf_version: str = "R2018"):
        self.dxf_version = dxf_version
        self.last_metadata: dict[str, Any] = {}

    def generate_sld_dxf_with_metadata(self, request: SLDExportRequest) -> tuple[bytes, dict[str, Any]]:
        """Create DXF document and return (raw_bytes, metadata_with_reconciliation)."""
        doc: Drawing = ezdxf.new(self.dxf_version, setup=True)
        msp = doc.modelspace()

        for layer_name, props in self.LAYERS.items():
            if layer_name not in doc.layers:
                doc.layers.add(layer_name, color=props["color"])

        doc.header["$PROJECTNAME"] = request.title_block.project_name if request.title_block else "AhmedETAP"
        doc.appids.add("AHMEDETAP")

        tb = request.title_block
        border_width = 240.0
        border_height = 170.0
        self._draw_border_and_title_block(msp, border_width, border_height, tb, request.study_run_id)

        reconciliation_map: list[dict[str, Any]] = []
        matched_ids: list[str] = []
        source_without_drawing: list[str] = []
        drawing_handles_mapped: set[str] = set()
        feeder_id_rendered: dict[str, bool] = {}

        if request.is_empty_study or (not request.buses and not request.transformers and not request.branches):
            msp.add_text(
                "EMPTY_STUDY_NO_ELEMENTS",
                dxfattribs={"layer": "E-TEXT-ANNO", "height": 3.0, "insert": (40.0, 90.0)},
            )
            if request.data_gaps:
                msp.add_text(
                    "DATA GAPS: " + "; ".join(request.data_gaps[:5]),
                    dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.8, "insert": (40.0, 82.0)},
                )
        else:
            # 1. Draw Busbars
            bus_positions: dict[str, tuple[float, float, float]] = {}
            for bus in request.buses:
                layer = "E-POWR-BUS-MV" if bus.voltage_kv >= 1.0 else "E-POWR-BUS-LV"
                half_len = bus.length / 2.0
                x_start = bus.x - half_len
                x_end = bus.x + half_len
                y = bus.y
                bus_positions[bus.bus_id] = (bus.x, y, bus.voltage_kv)

                e_bus = msp.add_lwpolyline([(x_start, y), (x_end, y)], dxfattribs={"layer": layer, "const_width": 0.8})
                v_pu_str = f"{bus.voltage_pu:.3f} pu" if bus.voltage_pu is not None else "INSUFFICIENT_DATA:voltage_pu"
                ang_str = f"{bus.angle_deg:.1f} deg" if bus.angle_deg is not None else "INSUFFICIENT_DATA:angle_deg"
                text_str = f"{bus.name} | {bus.voltage_kv}kV ({v_pu_str}, {ang_str})"
                e_txt = msp.add_text(
                    text_str,
                    dxfattribs={"layer": "E-TEXT-ANNO", "height": 2.2, "insert": (x_start, y + 2.5)},
                )
                handles = [e_bus.dxf.handle, e_txt.dxf.handle]
                if bus.assumptions:
                    e_assump = msp.add_text(
                        " | ".join(bus.assumptions),
                        dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.4, "insert": (x_start, y + 5.2)},
                    )
                    handles.append(e_assump.dxf.handle)

                drawing_handles_mapped.update(handles)
                matched_ids.append(bus.bus_id)
                reconciliation_map.append({
                    "source_element_id": bus.bus_id,
                    "element_type": "bus",
                    "drawing_entity_handles": handles,
                })

            # 2. Draw Transformers
            for tx in request.transformers:
                from_pos = bus_positions.get(tx.from_bus)
                to_pos = bus_positions.get(tx.to_bus)
                if from_pos and to_pos:
                    tx_x = (from_pos[0] + to_pos[0]) / 2.0
                    tx_y = (from_pos[1] + to_pos[1]) / 2.0
                    r = 4.0

                    c1 = msp.add_circle((tx_x, tx_y + 2.5), radius=r, dxfattribs={"layer": "E-POWR-XFMR"})
                    c2 = msp.add_circle((tx_x, tx_y - 2.5), radius=r, dxfattribs={"layer": "E-POWR-XFMR"})
                    l1 = msp.add_line((from_pos[0], from_pos[1]), (tx_x, tx_y + 2.5 + r), dxfattribs={"layer": "E-POWR-FEED"})
                    l2 = msp.add_line((tx_x, tx_y - 2.5 - r), (to_pos[0], to_pos[1]), dxfattribs={"layer": "E-POWR-FEED"})

                    load_str = f"{tx.loading_pct}%" if tx.loading_pct is not None else "INSUFFICIENT_DATA:loading_pct"
                    anno = f"{tx.name}\n{tx.rating_mva} MVA | {tx.primary_kv}/{tx.secondary_kv}kV | Load: {load_str}"
                    mt = msp.add_mtext(
                        anno,
                        dxfattribs={"layer": "E-TEXT-ANNO", "char_height": 1.8, "insert": (tx_x + 6.0, tx_y + 4.0)},
                    )
                    handles = [c1.dxf.handle, c2.dxf.handle, l1.dxf.handle, l2.dxf.handle, mt.dxf.handle]
                    drawing_handles_mapped.update(handles)
                    matched_ids.append(tx.transformer_id)
                    reconciliation_map.append({
                        "source_element_id": tx.transformer_id,
                        "element_type": "transformer",
                        "drawing_entity_handles": handles,
                    })
                else:
                    source_without_drawing.append(tx.transformer_id)

            # 3. Draw Branches / Feeders with deterministic FEEDER_ID labels
            for idx, br in enumerate(request.branches):
                from_pos = bus_positions.get(br.from_bus)
                to_pos = bus_positions.get(br.to_bus)
                if from_pos and to_pos:
                    offset = (idx + 1) * 4.0
                    x1, y1 = from_pos[0] + offset, from_pos[1]
                    x2, y2 = to_pos[0] + offset, to_pos[1]
                    mid_y = (y1 + y2) / 2.0
                    poly = msp.add_lwpolyline(
                        [(x1, y1), (x1, mid_y), (x2, mid_y), (x2, y2)],
                        dxfattribs={"layer": "E-POWR-FEED", "const_width": 0.4},
                    )
                    len_str = f"{br.length_km}km" if br.length_km is not None else "INSUFFICIENT_DATA:length_km"
                    cur_str = f"{br.current_ka:.3f}kA" if br.current_ka is not None else "INSUFFICIENT_DATA:current_ka"
                    feeder_label = f"FEEDER_ID:{br.branch_id} ({len_str}, {cur_str})"
                    lbl = msp.add_text(
                        feeder_label,
                        dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.6, "insert": ((x1 + x2) / 2.0 + 1.5, mid_y + 1.5)},
                    )
                    handles = [poly.dxf.handle, lbl.dxf.handle]
                    drawing_handles_mapped.update(handles)
                    matched_ids.append(br.branch_id)
                    feeder_id_rendered[br.branch_id] = True
                    reconciliation_map.append({
                        "source_element_id": br.branch_id,
                        "element_type": "branch",
                        "drawing_entity_handles": handles,
                    })
                else:
                    feeder_id_rendered[br.branch_id] = False
                    source_without_drawing.append(br.branch_id)

            # 4. Draw Circuit Breakers
            for cb in request.breakers:
                b_pos = bus_positions.get(cb.bus_id)
                if b_pos:
                    bx, by, _ = b_pos
                    cb_y = by - 8.0
                    size = 3.0
                    sq = msp.add_lwpolyline(
                        [
                            (bx - size / 2, cb_y - size / 2),
                            (bx + size / 2, cb_y - size / 2),
                            (bx + size / 2, cb_y + size / 2),
                            (bx - size / 2, cb_y + size / 2),
                            (bx - size / 2, cb_y - size / 2),
                        ],
                        dxfattribs={"layer": "E-POWR-SWGR"},
                    )
                    stub = msp.add_line((bx, by), (bx, cb_y + size / 2), dxfattribs={"layer": "E-POWR-FEED"})
                    lbl = msp.add_text(
                        f"{cb.breaker_id} ({cb.rating_ka:.1f}kA)",
                        dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.5, "insert": (bx + size / 2 + 1.0, cb_y)},
                    )
                    handles = [sq.dxf.handle, stub.dxf.handle, lbl.dxf.handle]
                    drawing_handles_mapped.update(handles)
                    matched_ids.append(cb.breaker_id)
                    reconciliation_map.append({
                        "source_element_id": cb.breaker_id,
                        "element_type": "breaker",
                        "drawing_entity_handles": handles,
                    })
                else:
                    source_without_drawing.append(cb.breaker_id)

            # Render explicit data gap summary on drawing if present
            if request.data_gaps:
                msp.add_text(
                    "INSUFFICIENT_DATA: " + "; ".join(request.data_gaps[:5]),
                    dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.6, "insert": (8.0, 14.0)},
                )

        # Include unrendered data_gaps element IDs in source_without_drawing
        for gap in request.data_gaps:
            elem_part = gap.split(":", 1)[0]
            if elem_part and elem_part not in matched_ids and elem_part not in source_without_drawing:
                source_without_drawing.append(elem_part)

        # Equipment-layer handles not mapped to any source element (border/title excluded)
        equipment_layers = {
            "E-POWR-BUS-MV",
            "E-POWR-BUS-LV",
            "E-POWR-XFMR",
            "E-POWR-FEED",
            "E-POWR-SWGR",
        }
        drawing_without_source = [
            e.dxf.handle
            for e in msp
            if e.dxf.layer in equipment_layers and e.dxf.handle not in drawing_handles_mapped
        ]

        auditor = Auditor(doc)
        errors = auditor.run()
        if auditor.has_errors:
            logger.warning("DXF audit found %d issues: %s", len(errors), errors)

        out = io.StringIO()
        doc.write(out)
        dxf_bytes = out.getvalue().encode("utf-8")

        # Gate T4.1: Integrity SHA-256 + Export Fidelity wired into DXF export
        from cad_bim.truth import (
            classify_export_fidelity,
            compute_sha256,
            verify_artifact_integrity,
        )

        dxf_sha256 = compute_sha256(dxf_bytes)
        verify_artifact_integrity(dxf_sha256, dxf_bytes)

        total_src = len(request.buses) + len(request.transformers) + len(request.branches)
        mapped_cnt = len(matched_ids)
        fidelity = classify_export_fidelity(
            total_elements=total_src,
            mapped_elements=mapped_cnt,
            unsupported_elements=len(source_without_drawing),
        )

        reconciliation = {
            "mapping": reconciliation_map,
            "matched": matched_ids,
            "source_without_drawing": source_without_drawing,
            "drawing_without_source": drawing_without_source,
            "export_fidelity": fidelity.value,
        }
        metadata = {
            "study_run_id": request.study_run_id,
            "entity_count": len(msp),
            "is_empty_study": request.is_empty_study,
            "sld_skeleton_only": request.sld_skeleton_only,
            "feeder_id_rendered": feeder_id_rendered,
            "all_feeders_rendered": (
                all(feeder_id_rendered.values()) if feeder_id_rendered else len(request.branches) == 0
            ),
            "verification_stamp": tb.verification_stamp if tb else STAMP_INCOMPLETE,
            "data_gaps": list(request.data_gaps),
            "assumptions": list(request.assumptions),
            "export_fidelity": fidelity.value,
            "artifact_sha256": dxf_sha256,
            "reconciliation": reconciliation,
        }
        self.last_metadata = metadata
        return dxf_bytes, metadata

    def generate_sld_dxf(self, request: SLDExportRequest) -> bytes:
        """Create a complete Single-Line Diagram DXF document and return raw bytes."""
        dxf_bytes, _ = self.generate_sld_dxf_with_metadata(request)
        return dxf_bytes

    def _draw_border_and_title_block(
        self,
        msp,
        width: float,
        height: float,
        tb: Optional[Any],
        study_run_id: str,
    ) -> None:
        """Draws standard drawing border and engineering title box."""
        msp.add_lwpolyline(
            [(0, 0), (width, 0), (width, height), (0, height), (0, 0)],
            dxfattribs={"layer": "E-BORDER-TITLE", "const_width": 0.5},
        )
        m = 4.0
        msp.add_lwpolyline(
            [(m, m), (width - m, m), (width - m, height - m), (m, height - m), (m, m)],
            dxfattribs={"layer": "E-BORDER-TITLE", "const_width": 0.2},
        )

        tb_w = 95.0
        tb_h = 40.0
        tb_x0 = width - m - tb_w
        tb_y0 = m

        msp.add_lwpolyline(
            [(tb_x0, tb_y0), (tb_x0 + tb_w, tb_y0), (tb_x0 + tb_w, tb_y0 + tb_h), (tb_x0, tb_y0 + tb_h), (tb_x0, tb_y0)],
            dxfattribs={"layer": "E-BORDER-TITLE", "const_width": 0.4},
        )

        msp.add_line((tb_x0, tb_y0 + 30.0), (tb_x0 + tb_w, tb_y0 + 30.0), dxfattribs={"layer": "E-BORDER-TITLE"})
        msp.add_line((tb_x0, tb_y0 + 22.0), (tb_x0 + tb_w, tb_y0 + 22.0), dxfattribs={"layer": "E-BORDER-TITLE"})
        msp.add_line((tb_x0, tb_y0 + 14.0), (tb_x0 + tb_w, tb_y0 + 14.0), dxfattribs={"layer": "E-BORDER-TITLE"})
        msp.add_line((tb_x0, tb_y0 + 7.0), (tb_x0 + tb_w, tb_y0 + 7.0), dxfattribs={"layer": "E-BORDER-TITLE"})
        msp.add_line((tb_x0 + 50.0, tb_y0 + 7.0), (tb_x0 + 50.0, tb_y0 + 22.0), dxfattribs={"layer": "E-BORDER-TITLE"})

        p_name = tb.project_name if tb else "AhmedETAP Substation"
        c_name = tb.client_name if tb else "Industrial Utility"
        solver = tb.solver_type if tb else "Newton-Raphson"
        rev = tb.revision if tb else "Rev 1.0"
        date_val = tb.date_str if tb else "2026-11-24"
        stamp = tb.verification_stamp if tb else STAMP_INCOMPLETE

        msp.add_text("AHMEDETAP ENGINEERING PLATFORM", dxfattribs={"layer": "E-TEXT-ANNO", "height": 2.2, "insert": (tb_x0 + 2.0, tb_y0 + 33.0)})
        msp.add_text(f"PROJECT: {p_name}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.8, "insert": (tb_x0 + 2.0, tb_y0 + 25.0)})
        msp.add_text(f"CLIENT: {c_name}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.6, "insert": (tb_x0 + 2.0, tb_y0 + 17.0)})
        msp.add_text(f"STUDY ID: {study_run_id}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.5, "insert": (tb_x0 + 2.0, tb_y0 + 9.5)})
        msp.add_text(f"SOLVER: {solver}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.5, "insert": (tb_x0 + 52.0, tb_y0 + 17.0)})
        msp.add_text(f"REV: {rev} | DATE: {date_val}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.5, "insert": (tb_x0 + 52.0, tb_y0 + 9.5)})
        msp.add_text(f"STAMP: {stamp}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.3, "insert": (tb_x0 + 2.0, tb_y0 + 2.5)})
