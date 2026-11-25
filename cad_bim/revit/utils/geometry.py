"""cad_bim/revit/utils/geometry.py — Metric (mm) <-> Revit Internal Units (feet) & XYZ helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

MM_PER_FOOT: float = 304.8
FEET_PER_MM: float = 1.0 / MM_PER_FOOT


def mm_to_ft(mm: float) -> float:
    """Convert millimeters to Revit internal decimal feet (1 ft = 304.8 mm)."""
    return float(mm) * FEET_PER_MM


def ft_to_mm(feet: float) -> float:
    """Convert Revit internal decimal feet to millimeters."""
    return float(feet) * MM_PER_FOOT


@dataclass(frozen=True)
class RevitXYZ:
    """Immutable Revit internal-feet coordinate wrapper with mm interop."""

    x_ft: float
    y_ft: float
    z_ft: float

    @property
    def X(self) -> float:
        return self.x_ft

    @property
    def Y(self) -> float:
        return self.y_ft

    @property
    def Z(self) -> float:
        return self.z_ft

    def to_mm_tuple(self) -> tuple[float, float, float]:
        """Return coordinates converted back to rounded millimeters."""
        return (
            round(ft_to_mm(self.x_ft), 4),
            round(ft_to_mm(self.y_ft), 4),
            round(ft_to_mm(self.z_ft), 4),
        )


@dataclass(frozen=True)
class RevitLine:
    """Bound line segment stored in Revit internal feet."""

    start: RevitXYZ
    end: RevitXYZ


@dataclass(frozen=True)
class RevitCurveLoop:
    """Closed profile loop defined by sequential bounding segments."""

    segments: tuple[RevitLine, ...]


def xyz_from_mm(coords: Sequence[float]) -> Any:
    """Build a native ``Autodesk.Revit.DB.XYZ`` when loaded via clr, or ``RevitXYZ``."""
    if len(coords) < 2:
        raise ValueError(f"Point requires at least 2 coordinates (x, y); got {coords!r}.")
    x_ft = mm_to_ft(coords[0])
    y_ft = mm_to_ft(coords[1])
    z_ft = mm_to_ft(coords[2]) if len(coords) >= 3 else 0.0
    try:
        from Autodesk.Revit.DB import XYZ  # type: ignore[import-not-found]

        return XYZ(x_ft, y_ft, z_ft)
    except ImportError:
        return RevitXYZ(x_ft=x_ft, y_ft=y_ft, z_ft=z_ft)
