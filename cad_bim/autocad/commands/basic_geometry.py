"""cad_bim/autocad/commands/basic_geometry.py — Priority 1 AutoCAD Basic Geometry Commands."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cad_bim.autocad.acad_api import AcadApi


class _ReconciliationMeta(BaseModel):
    model_config = ConfigDict(extra="ignore")

    layer: Optional[str] = None
    color: Optional[int] = Field(default=None, ge=0, le=256)
    source_element_id: Optional[str] = None
    element_type: str = "geometry"


class DrawLineInput(_ReconciliationMeta):
    start_point: list[float] = Field(min_length=2, max_length=3)
    end_point: list[float] = Field(min_length=2, max_length=3)


class DrawPolylineInput(_ReconciliationMeta):
    vertices: list[list[float]] = Field(min_length=2)
    closed: bool = False
    const_width: Optional[float] = Field(default=None, ge=0.0)
    bulges: Optional[dict[int, float]] = None

    @field_validator("vertices")
    @classmethod
    def _validate_vertices(cls, val: list[list[float]]) -> list[list[float]]:
        for v in val:
            if len(v) < 2 or len(v) > 3:
                raise ValueError(f"Each polyline vertex must have 2 or 3 coordinates; got {v!r}.")
        return val


class DrawCircleInput(_ReconciliationMeta):
    center: list[float] = Field(min_length=2, max_length=3)
    radius: float = Field(gt=0.0)


class DrawArcInput(_ReconciliationMeta):
    center: list[float] = Field(min_length=2, max_length=3)
    radius: float = Field(gt=0.0)
    start_angle_deg: float = 0.0
    end_angle_deg: float = 90.0


class DrawEllipseInput(_ReconciliationMeta):
    center: list[float] = Field(min_length=2, max_length=3)
    major_axis_vector: list[float] = Field(default_factory=lambda: [10.0, 0.0, 0.0], min_length=2, max_length=3)
    minor_ratio: float = Field(default=0.5, gt=0.0, le=1.0)


def execute_draw_line(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Validate parameters and draw a LINE entity via ``AcadApi``."""
    cfg = DrawLineInput.model_validate(params)
    return acad.draw_line(
        cfg.start_point,
        cfg.end_point,
        layer=cfg.layer,
        color=cfg.color,
        source_element_id=cfg.source_element_id,
        element_type=cfg.element_type,
    )


def execute_draw_polyline(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Validate parameters and draw an LWPOLYLINE entity via ``AcadApi``."""
    cfg = DrawPolylineInput.model_validate(params)
    return acad.draw_polyline(
        cfg.vertices,
        closed=cfg.closed,
        const_width=cfg.const_width,
        bulges=cfg.bulges,
        layer=cfg.layer,
        color=cfg.color,
        source_element_id=cfg.source_element_id,
        element_type=cfg.element_type,
    )


def execute_draw_circle(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Validate parameters and draw a CIRCLE entity via ``AcadApi``."""
    cfg = DrawCircleInput.model_validate(params)
    return acad.draw_circle(
        cfg.center,
        cfg.radius,
        layer=cfg.layer,
        color=cfg.color,
        source_element_id=cfg.source_element_id,
        element_type=cfg.element_type,
    )


def execute_draw_arc(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Validate parameters and draw an ARC entity via ``AcadApi``."""
    cfg = DrawArcInput.model_validate(params)
    return acad.draw_arc(
        cfg.center,
        cfg.radius,
        start_angle_deg=cfg.start_angle_deg,
        end_angle_deg=cfg.end_angle_deg,
        layer=cfg.layer,
        color=cfg.color,
        source_element_id=cfg.source_element_id,
        element_type=cfg.element_type,
    )


def execute_draw_ellipse(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Validate parameters and draw an ELLIPSE entity via ``AcadApi``."""
    cfg = DrawEllipseInput.model_validate(params)
    return acad.draw_ellipse(
        cfg.center,
        major_axis_vector=cfg.major_axis_vector,
        minor_ratio=cfg.minor_ratio,
        layer=cfg.layer,
        color=cfg.color,
        source_element_id=cfg.source_element_id,
        element_type=cfg.element_type,
    )
