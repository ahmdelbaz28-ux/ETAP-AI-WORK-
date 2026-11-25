"""cad_bim/autocad/utils/geometry.py — Point, angle, and polyline vertex helpers for AutoCAD."""

from __future__ import annotations

import math
from typing import Sequence


def point3d(coords: Sequence[float]) -> tuple[float, float, float]:
    """Normalize a 2D or 3D sequence into a canonical ``(x, y, z)`` float tuple."""
    if len(coords) < 2:
        raise ValueError(f"Point requires at least 2 coordinates (x, y); got {coords!r}.")
    x = float(coords[0])
    y = float(coords[1])
    z = float(coords[2]) if len(coords) >= 3 else 0.0
    return (x, y, z)


def point2d(coords: Sequence[float]) -> tuple[float, float]:
    """Normalize a coordinate sequence into a canonical ``(x, y)`` float tuple."""
    if len(coords) < 2:
        raise ValueError(f"2D point requires at least 2 coordinates; got {coords!r}.")
    return (float(coords[0]), float(coords[1]))


def flatten_points_2d(vertices: Sequence[Sequence[float]]) -> list[float]:
    """Flatten ``[[x0, y0], [x1, y1], ...]`` into ``[x0, y0, x1, y1, ...]`` for AddLightWeightPolyline."""
    if len(vertices) < 2:
        raise ValueError("Polyline requires at least 2 vertices.")
    flat: list[float] = []
    for vertex in vertices:
        x, y = point2d(vertex)
        flat.extend((x, y))
    return flat


def deg_to_rad(degrees: float) -> float:
    """Convert degrees to radians."""
    return float(degrees) * (math.pi / 180.0)


def rad_to_deg(radians: float) -> float:
    """Convert radians to degrees."""
    return float(radians) * (180.0 / math.pi)
