"""cad_bim/autocad/utils — Geometry, properties, layer standards & reconciliation helpers."""

from cad_bim.autocad.utils.geometry import (
    deg_to_rad,
    flatten_points_2d,
    point2d,
    point3d,
    rad_to_deg,
)
from cad_bim.autocad.utils.properties import (
    STANDARD_ELECTRICAL_LAYERS,
    ReconciliationEntry,
    ReconciliationTracker,
    format_insufficient_data_marker,
    get_standard_layer_spec,
)

__all__ = [
    "ReconciliationEntry",
    "ReconciliationTracker",
    "STANDARD_ELECTRICAL_LAYERS",
    "deg_to_rad",
    "flatten_points_2d",
    "format_insufficient_data_marker",
    "get_standard_layer_spec",
    "point2d",
    "point3d",
    "rad_to_deg",
]
