"""cad_bim/revit/commands/modeling.py — Priority 1 Revit Level & Grid Datum Modeling Commands."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cad_bim.revit.revit_api import RevitApi
from cad_bim.revit.utils.geometry import ft_to_mm, mm_to_ft, xyz_from_mm
from cad_bim.revit.utils.parameters import element_id_to_int


class CreateLevelInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=255)
    elevation_mm: float


class CreateGridInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    start_point: Optional[list[float]] = None
    end_point: Optional[list[float]] = None
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 0.0
    y2: float = 10000.0
    name: Optional[str] = None

    @model_validator(mode="after")
    def _resolve_endpoints(self) -> CreateGridInput:
        if self.start_point is not None and len(self.start_point) >= 2:
            self.x1 = float(self.start_point[0])
            self.y1 = float(self.start_point[1])
        if self.end_point is not None and len(self.end_point) >= 2:
            self.x2 = float(self.end_point[0])
            self.y2 = float(self.end_point[1])
        return self


def execute_create_level(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Create a Revit Level at ``elevation_mm`` converted to internal decimal feet."""
    cfg = CreateLevelInput.model_validate(params)
    doc = revit.get_active_document()
    elev_ft = mm_to_ft(cfg.elevation_mm)

    if hasattr(doc, "create_level"):
        level = doc.create_level(name=cfg.name, elevation_ft=elev_ft)
    else:
        from Autodesk.Revit.DB import Level  # type: ignore[import-not-found]

        level = Level.Create(doc, elev_ft)
        level.Name = cfg.name

    return {
        "id": element_id_to_int(getattr(level, "Id", getattr(level, "id", 0))),
        "name": str(getattr(level, "Name", cfg.name)),
        "elevation_mm": round(ft_to_mm(float(getattr(level, "Elevation", elev_ft))), 3),
        "success": True,
    }


def execute_create_grid(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Create a Revit Grid line between start/end mm coordinates."""
    cfg = CreateGridInput.model_validate(params)
    doc = revit.get_active_document()
    p1 = xyz_from_mm((cfg.x1, cfg.y1, 0.0))
    p2 = xyz_from_mm((cfg.x2, cfg.y2, 0.0))

    if hasattr(doc, "create_grid"):
        grid = doc.create_grid(start_xyz=p1, end_xyz=p2, name=cfg.name)
    else:
        from Autodesk.Revit.DB import Grid, Line  # type: ignore[import-not-found]

        grid = Grid.Create(doc, Line.CreateBound(p1, p2))
        if cfg.name:
            grid.Name = cfg.name

    return {
        "id": element_id_to_int(getattr(grid, "Id", getattr(grid, "id", 0))),
        "name": str(getattr(grid, "Name", cfg.name or "")),
        "success": True,
    }
