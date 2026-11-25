"""cad_bim/autocad/server_preview_renderer.py — Server-side DXF preview renderer.

Renders electrical CAD drawings directly on Linux/Windows server to high-res PNG images
without external desktop dependencies or private screen captures (Gate M-5 compliance).
"""

from __future__ import annotations

import io
import logging
from typing import Optional

import ezdxf
from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
import matplotlib
matplotlib.use("Agg")  # Non-interactive background backend
import matplotlib.pyplot as plt

logger = logging.getLogger(__name__)


class ServerPreviewRenderer:
    """Renders DXF documents to clean PNG image buffers."""

    @staticmethod
    def render_dxf_to_png(dxf_bytes: bytes, dpi: int = 150) -> bytes:
        """Render raw DXF bytes to PNG image bytes."""
        # Load DXF document from string
        text_dxf = dxf_bytes.decode("utf-8", errors="replace")
        doc = ezdxf.read(io.StringIO(text_dxf))
        msp = doc.modelspace()

        # Render layout to matplotlib figure
        fig = plt.figure(figsize=(12, 8), dpi=dpi)
        ax = fig.add_axes([0, 0, 1, 1])
        ax.set_facecolor("#1e1e1e")  # Dark engineering CAD theme
        fig.patch.set_facecolor("#1e1e1e")

        ctx = RenderContext(doc)
        out = MatplotlibBackend(ax)
        frontend = Frontend(ctx, out)
        frontend.draw_layout(msp, finalize=True)

        # Export to PNG buffer
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight", facecolor=fig.get_facecolor(), edgecolor="none")
        plt.close(fig)

        buf.seek(0)
        return buf.getvalue()
