"""cad_bim/autocad/dxf_cloud_generator.py — Cloud DXF Generator with Title Block & Audit.

Generates standardized engineering AutoCAD DXF (R2018) files with strict electrical layer
conventions, comprehensive Title Block, and formal study traceability binding.
"""

from __future__ import annotations

import io
import logging
from typing import Optional

import ezdxf
from ezdxf.audit import Auditor
from ezdxf.document import Drawing

from cad_bim.cad_models import SLDExportRequest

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

    def generate_sld_dxf(self, request: SLDExportRequest) -> bytes:
        """Create a complete Single-Line Diagram DXF document and return raw bytes."""
        doc: Drawing = ezdxf.new(self.dxf_version, setup=True)
        msp = doc.modelspace()

        # 1. Setup engineering layers
        for layer_name, props in self.LAYERS.items():
            if layer_name not in doc.layers:
                doc.layers.add(layer_name, color=props["color"])

        # 2. Embed Study Traceability Custom Property (Gate C-4)
        doc.header["$PROJECTNAME"] = request.title_block.project_name if request.title_block else "AhmedETAP"
        doc.appids.add("AHMEDETAP")

        # 3. Draw Border and Engineering Title Block
        tb = request.title_block
        border_width = 240.0
        border_height = 170.0
        self._draw_border_and_title_block(msp, border_width, border_height, tb, request.study_run_id)

        # 4. Draw Busbars
        bus_positions: dict[str, tuple[float, float, float]] = {}
        for bus in request.buses:
            layer = "E-POWR-BUS-MV" if bus.voltage_kv >= 1.0 else "E-POWR-BUS-LV"
            half_len = bus.length / 2.0
            x_start = bus.x - half_len
            x_end = bus.x + half_len
            y = bus.y
            bus_positions[bus.bus_id] = (bus.x, y, bus.voltage_kv)

            # Draw thick busbar (polyline or wide line)
            msp.add_lwpolyline([(x_start, y), (x_end, y)], dxfattribs={"layer": layer, "const_width": 0.8})

            # Bus Annotation
            text_str = f"{bus.name} | {bus.voltage_kv}kV ({bus.voltage_pu:.3f} pu, {bus.angle_deg:.1f}°)"
            msp.add_text(
                text_str,
                dxfattribs={"layer": "E-TEXT-ANNO", "height": 2.2, "insert": (x_start, y + 2.5)},
            )

        # 5. Draw Transformers
        for tx in request.transformers:
            from_pos = bus_positions.get(tx.from_bus)
            to_pos = bus_positions.get(tx.to_bus)
            if from_pos and to_pos:
                tx_x = (from_pos[0] + to_pos[0]) / 2.0
                tx_y = (from_pos[1] + to_pos[1]) / 2.0
                r = 4.0

                # Top circle & Bottom circle (intersecting symbol)
                c1_center = (tx_x, tx_y + 2.5)
                c2_center = (tx_x, tx_y - 2.5)
                msp.add_circle(c1_center, radius=r, dxfattribs={"layer": "E-POWR-XFMR"})
                msp.add_circle(c2_center, radius=r, dxfattribs={"layer": "E-POWR-XFMR"})

                # Connecting lines from primary bus down to top circle, and from bottom circle to secondary bus
                msp.add_line((from_pos[0], from_pos[1]), (tx_x, tx_y + 2.5 + r), dxfattribs={"layer": "E-POWR-FEED"})
                msp.add_line((tx_x, tx_y - 2.5 - r), (to_pos[0], to_pos[1]), dxfattribs={"layer": "E-POWR-FEED"})

                # TX Annotation
                anno = f"{tx.name}\n{tx.rating_mva} MVA | {tx.primary_kv}/{tx.secondary_kv}kV | Load: {tx.loading_pct}%"
                msp.add_mtext(
                    anno,
                    dxfattribs={"layer": "E-TEXT-ANNO", "char_height": 1.8, "insert": (tx_x + 6.0, tx_y + 4.0)},
                )

        # 6. Draw Circuit Breakers
        for cb in request.breakers:
            b_pos = bus_positions.get(cb.bus_id)
            if b_pos:
                bx, by, _ = b_pos
                cb_y = by - 8.0
                size = 3.0
                # Draw square symbol
                msp.add_lwpolyline(
                    [
                        (bx - size / 2, cb_y - size / 2),
                        (bx + size / 2, cb_y - size / 2),
                        (bx + size / 2, cb_y + size / 2),
                        (bx - size / 2, cb_y + size / 2),
                        (bx - size / 2, cb_y - size / 2),
                    ],
                    dxfattribs={"layer": "E-POWR-SWGR"},
                )
                # Breaker connection stub
                msp.add_line((bx, by), (bx, cb_y + size / 2), dxfattribs={"layer": "E-POWR-FEED"})

                # Breaker label
                msp.add_text(
                    f"{cb.breaker_id} ({cb.rating_ka:.0f}kA)",
                    dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.5, "insert": (bx + size / 2 + 1.0, cb_y)},
                )

        # 7. Quality Gate C-3 Audit verification
        auditor = Auditor(doc)
        errors = auditor.run()
        if auditor.has_errors:
            logger.warning("DXF audit found %d issues: %s", len(errors), errors)

        # 8. Export to bytes buffer
        out = io.StringIO()
        doc.write(out)
        return out.getvalue().encode("utf-8")

    def _draw_border_and_title_block(
        self,
        msp,
        width: float,
        height: float,
        tb: Optional[Any],
        study_run_id: str,
    ) -> None:
        """Draws standard drawing border and engineering title box."""
        # Outer Border
        msp.add_lwpolyline(
            [(0, 0), (width, 0), (width, height), (0, height), (0, 0)],
            dxfattribs={"layer": "E-BORDER-TITLE", "start_width": 0.5, "end_width": 0.5},
        )
        # Inner Margin
        m = 4.0
        msp.add_lwpolyline(
            [(m, m), (width - m, m), (width - m, height - m), (m, height - m), (m, m)],
            dxfattribs={"layer": "E-BORDER-TITLE", "start_width": 0.2, "end_width": 0.2},
        )

        # Title Block Box (Lower-Right corner)
        tb_w = 95.0
        tb_h = 36.0
        tb_x0 = width - m - tb_w
        tb_y0 = m

        msp.add_lwpolyline(
            [(tb_x0, tb_y0), (tb_x0 + tb_w, tb_y0), (tb_x0 + tb_w, tb_y0 + tb_h), (tb_x0, tb_y0 + tb_h), (tb_x0, tb_y0)],
            dxfattribs={"layer": "E-BORDER-TITLE", "start_width": 0.4, "end_width": 0.4},
        )

        # Internal dividers
        msp.add_line((tb_x0, tb_y0 + 26.0), (tb_x0 + tb_w, tb_y0 + 26.0), dxfattribs={"layer": "E-BORDER-TITLE"})
        msp.add_line((tb_x0, tb_y0 + 18.0), (tb_x0 + tb_w, tb_y0 + 18.0), dxfattribs={"layer": "E-BORDER-TITLE"})
        msp.add_line((tb_x0, tb_y0 + 9.0), (tb_x0 + tb_w, tb_y0 + 9.0), dxfattribs={"layer": "E-BORDER-TITLE"})
        msp.add_line((tb_x0 + 50.0, tb_y0), (tb_x0 + 50.0, tb_y0 + 18.0), dxfattribs={"layer": "E-BORDER-TITLE"})

        # Title Block Text
        p_name = tb.project_name if tb else "AhmedETAP Substation"
        c_name = tb.client_name if tb else "Industrial Utility"
        solver = tb.solver_type if tb else "Newton-Raphson"
        rev = tb.revision if tb else "Rev 1.0"
        date_val = tb.date_str if tb else "2026-11-24"
        stamp = tb.verification_stamp if tb else "AhmedETAP Verified Study"

        msp.add_text("AHMEDETAP ENGINEERING PLATFORM", dxfattribs={"layer": "E-TEXT-ANNO", "height": 2.2, "insert": (tb_x0 + 2.0, tb_y0 + 29.0)})
        msp.add_text(f"PROJECT: {p_name}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.8, "insert": (tb_x0 + 2.0, tb_y0 + 21.0)})
        msp.add_text(f"CLIENT: {c_name}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.6, "insert": (tb_x0 + 2.0, tb_y0 + 13.0)})
        msp.add_text(f"STUDY ID: {study_run_id}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.5, "insert": (tb_x0 + 2.0, tb_y0 + 3.5)})
        msp.add_text(f"SOLVER: {solver}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.5, "insert": (tb_x0 + 52.0, tb_y0 + 13.0)})
        msp.add_text(f"REV: {rev} | DATE: {date_val}", dxfattribs={"layer": "E-TEXT-ANNO", "height": 1.5, "insert": (tb_x0 + 52.0, tb_y0 + 3.5)})
