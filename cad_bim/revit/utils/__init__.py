"""cad_bim/revit/utils — Unit conversion, geometry, and parameter helpers for Revit API."""

from cad_bim.revit.utils.geometry import (
    FEET_PER_MM,
    MM_PER_FOOT,
    RevitCurveLoop,
    RevitLine,
    RevitXYZ,
    ft_to_mm,
    mm_to_ft,
    xyz_from_mm,
)
from cad_bim.revit.utils.parameters import (
    element_id_to_int,
    get_parameter_value,
    set_parameter_value,
)

__all__ = [
    "FEET_PER_MM",
    "MM_PER_FOOT",
    "RevitCurveLoop",
    "RevitLine",
    "RevitXYZ",
    "element_id_to_int",
    "ft_to_mm",
    "get_parameter_value",
    "mm_to_ft",
    "set_parameter_value",
    "xyz_from_mm",
]
