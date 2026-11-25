"""cad_bim/revit/commands/modeling.py — Revit Level, Grid & Structural Modeling Commands."""

from __future__ import annotations

import math
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cad_bim.revit.revit_api import RevitApi, RevitApiError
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


class CreateWallInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    x1: float = 0.0
    y1: float = 0.0
    x2: float = 5000.0
    y2: float = 0.0
    height: float = Field(default=3000.0, gt=0.0)
    structural: bool = False
    level_id: Optional[int] = None


class CreateFloorInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    points: list[list[float]] = Field(
        default_factory=lambda: [[0.0, 0.0], [5000.0, 0.0], [5000.0, 5000.0], [0.0, 5000.0]],
        min_length=3,
    )
    level_id: Optional[int] = None


class CreateColumnInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    location_point: list[float] = Field(min_length=2, max_length=3)
    height: float = Field(default=3000.0, gt=0.0)
    column_type: str = ""
    level_id: Optional[int] = None


class CreateBeamInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    start_point: Optional[list[float]] = None
    end_point: Optional[list[float]] = None
    x1: float = 0.0
    y1: float = 0.0
    z1: float = 0.0
    x2: float = 4000.0
    y2: float = 0.0
    z2: float = 0.0
    beam_type: str = ""
    level_id: Optional[int] = None

    @model_validator(mode="after")
    def _resolve_endpoints(self) -> CreateBeamInput:
        if self.start_point is not None and len(self.start_point) >= 2:
            self.x1 = float(self.start_point[0])
            self.y1 = float(self.start_point[1])
            self.z1 = float(self.start_point[2]) if len(self.start_point) >= 3 else 0.0
        if self.end_point is not None and len(self.end_point) >= 2:
            self.x2 = float(self.end_point[0])
            self.y2 = float(self.end_point[1])
            self.z2 = float(self.end_point[2]) if len(self.end_point) >= 3 else 0.0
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


def execute_create_wall(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Create a Revit architectural/structural Wall converting mm inputs to internal feet."""
    cfg = CreateWallInput.model_validate(params)
    doc = revit.get_active_document()
    p1 = xyz_from_mm((cfg.x1, cfg.y1, 0.0))
    p2 = xyz_from_mm((cfg.x2, cfg.y2, 0.0))

    if hasattr(doc, "create_wall"):
        wall = doc.create_wall(
            start_xyz=p1,
            end_xyz=p2,
            height_ft=mm_to_ft(cfg.height),
            level_id=cfg.level_id,
            structural=cfg.structural,
        )
    else:
        from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
            ElementId,
            FilteredElementCollector,
            Level,
            Line,
            Wall,
        )

        lvl_id = (
            ElementId(int(cfg.level_id))
            if cfg.level_id is not None
            else FilteredElementCollector(doc).OfClass(Level).FirstElementId()
        )
        wall = Wall.Create(doc, Line.CreateBound(p1, p2), lvl_id, cfg.structural)

    length_mm = round(ft_to_mm(math.hypot(p2.X - p1.X, p2.Y - p1.Y)), 3)
    return {
        "id": element_id_to_int(getattr(wall, "Id", getattr(wall, "id", 0))),
        "length_mm": length_mm,
        "height_mm": cfg.height,
        "success": True,
    }


def execute_create_floor(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Create a closed Revit Floor slab from polygon points in mm."""
    cfg = CreateFloorInput.model_validate(params)
    doc = revit.get_active_document()
    pts = [xyz_from_mm((p[0], p[1], 0.0)) for p in cfg.points]

    if hasattr(doc, "create_floor"):
        floor = doc.create_floor(points_xyz=pts, level_id=cfg.level_id)
    else:
        from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
            CurveLoop,
            ElementId,
            FilteredElementCollector,
            Floor,
            FloorType,
            Level,
            Line,
        )

        loop = CurveLoop()
        for i, pt in enumerate(pts):
            nxt = pts[(i + 1) % len(pts)]
            loop.Append(Line.CreateBound(pt, nxt))
        floor_type = FilteredElementCollector(doc).OfClass(FloorType).FirstElement()
        if floor_type is None:
            raise RevitApiError("FLOOR_TYPE_NOT_FOUND", "No FloorType present in document.")
        lvl_id = (
            ElementId(int(cfg.level_id))
            if cfg.level_id is not None
            else FilteredElementCollector(doc).OfClass(Level).FirstElementId()
        )
        floor = Floor.Create(doc, [loop], floor_type.Id, lvl_id)

    return {
        "id": element_id_to_int(getattr(floor, "Id", getattr(floor, "id", 0))),
        "vertex_count": len(pts),
        "success": True,
    }


def execute_create_column(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Create a structural column at ``location_point`` (mm) on target level."""
    cfg = CreateColumnInput.model_validate(params)
    doc = revit.get_active_document()
    pt = xyz_from_mm(cfg.location_point)

    if hasattr(doc, "create_column"):
        col = doc.create_column(
            location_xyz=pt,
            height_ft=mm_to_ft(cfg.height),
            column_type=cfg.column_type,
            level_id=cfg.level_id,
        )
    else:
        from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
            BuiltInCategory,
            ElementId,
            FamilySymbol,
            FilteredElementCollector,
            Level,
        )
        from Autodesk.Revit.DB.Structure import StructuralType  # type: ignore[import-not-found]

        sym = next(
            (
                fs
                for fs in FilteredElementCollector(doc)
                .OfCategory(BuiltInCategory.OST_StructuralColumns)
                .OfClass(FamilySymbol)
                if not cfg.column_type or cfg.column_type.lower() in fs.Name.lower()
            ),
            None,
        )
        if sym is None:
            raise RevitApiError("FAMILY_SYMBOL_NOT_FOUND", "No structural column FamilySymbol found.")
        if not sym.IsActive:
            sym.Activate()
            doc.Regenerate()
        lvl = (
            doc.GetElement(ElementId(int(cfg.level_id)))
            if cfg.level_id is not None
            else doc.GetElement(FilteredElementCollector(doc).OfClass(Level).FirstElementId())
        )
        col = doc.Create.NewFamilyInstance(pt, sym, lvl, StructuralType.Column)

    return {
        "id": element_id_to_int(getattr(col, "Id", getattr(col, "id", 0))),
        "height_mm": cfg.height,
        "success": True,
    }


def execute_create_beam(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Create a structural framing beam between start and end coordinates (mm)."""
    cfg = CreateBeamInput.model_validate(params)
    doc = revit.get_active_document()
    p1 = xyz_from_mm((cfg.x1, cfg.y1, cfg.z1))
    p2 = xyz_from_mm((cfg.x2, cfg.y2, cfg.z2))

    if hasattr(doc, "create_beam"):
        beam = doc.create_beam(start_xyz=p1, end_xyz=p2, beam_type=cfg.beam_type, level_id=cfg.level_id)
    else:
        from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
            BuiltInCategory,
            ElementId,
            FamilySymbol,
            FilteredElementCollector,
            Level,
            Line,
        )
        from Autodesk.Revit.DB.Structure import StructuralType  # type: ignore[import-not-found]

        sym = next(
            (
                fs
                for fs in FilteredElementCollector(doc)
                .OfCategory(BuiltInCategory.OST_StructuralFraming)
                .OfClass(FamilySymbol)
                if not cfg.beam_type or cfg.beam_type.lower() in fs.Name.lower()
            ),
            None,
        )
        if sym is None:
            raise RevitApiError("FAMILY_SYMBOL_NOT_FOUND", "No structural beam FamilySymbol found.")
        if not sym.IsActive:
            sym.Activate()
            doc.Regenerate()
        lvl = (
            doc.GetElement(ElementId(int(cfg.level_id)))
            if cfg.level_id is not None
            else doc.GetElement(FilteredElementCollector(doc).OfClass(Level).FirstElementId())
        )
        beam = doc.Create.NewFamilyInstance(Line.CreateBound(p1, p2), sym, lvl, StructuralType.Beam)

    length_mm = round(ft_to_mm(math.sqrt((p2.X - p1.X) ** 2 + (p2.Y - p1.Y) ** 2 + (p2.Z - p1.Z) ** 2)), 3)
    return {
        "id": element_id_to_int(getattr(beam, "Id", getattr(beam, "id", 0))),
        "length_mm": length_mm,
        "success": True,
    }
