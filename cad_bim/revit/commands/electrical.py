"""cad_bim/revit/commands/electrical.py — Priority 1 Revit MEP Electrical Commands."""

from __future__ import annotations

import math
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cad_bim.revit.conduit_sizer_iec import ConduitSizerIEC
from cad_bim.revit.revit_api import RevitApi
from cad_bim.revit.utils.geometry import ft_to_mm, mm_to_ft, xyz_from_mm
from cad_bim.revit.utils.parameters import element_id_to_int, set_parameter_value

_VALID_IEC_NOMINAL_MM = frozenset(int(item["nominal_mm"]) for item in ConduitSizerIEC.IEC_METRIC_SIZES)


class CreateConduitRunInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    start_point: Optional[list[float]] = None
    end_point: Optional[list[float]] = None
    x1: float = 0.0
    y1: float = 0.0
    z1: float = 0.0
    x2: float = 1000.0
    y2: float = 0.0
    z2: float = 0.0
    diameter: Optional[float] = Field(default=None, gt=0.0)
    diameter_mm: Optional[float] = Field(default=None, gt=0.0)
    system_type: str = ""
    level_id: Optional[int] = None

    @model_validator(mode="after")
    def _resolve_coordinates_and_diameter(self) -> CreateConduitRunInput:
        if self.start_point is not None:
            if len(self.start_point) < 2:
                raise ValueError("start_point requires at least 2 coordinates (x, y).")
            self.x1 = float(self.start_point[0])
            self.y1 = float(self.start_point[1])
            self.z1 = float(self.start_point[2]) if len(self.start_point) >= 3 else 0.0
        if self.end_point is not None:
            if len(self.end_point) < 2:
                raise ValueError("end_point requires at least 2 coordinates (x, y).")
            self.x2 = float(self.end_point[0])
            self.y2 = float(self.end_point[1])
            self.z2 = float(self.end_point[2]) if len(self.end_point) >= 3 else 0.0

        resolved_d = self.diameter_mm if self.diameter_mm is not None else self.diameter
        self.diameter_mm = float(resolved_d if resolved_d is not None else 20.0)
        return self


def execute_create_conduit_run(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Create a Revit electrical conduit segment converting mm inputs into internal feet."""
    cfg = CreateConduitRunInput.model_validate(params)
    doc = revit.get_active_document()
    diameter_mm = float(cfg.diameter_mm or 20.0)
    diameter_ft = mm_to_ft(diameter_mm)
    start_xyz = xyz_from_mm((cfg.x1, cfg.y1, cfg.z1))
    end_xyz = xyz_from_mm((cfg.x2, cfg.y2, cfg.z2))

    if hasattr(doc, "create_conduit_run"):
        conduit = doc.create_conduit_run(
            start_xyz=start_xyz,
            end_xyz=end_xyz,
            diameter_ft=diameter_ft,
            system_type=cfg.system_type,
            level_id=cfg.level_id,
        )
    else:
        from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
            BuiltInParameter,
            ElementId,
            FilteredElementCollector,
            Level,
        )
        from Autodesk.Revit.DB.Electrical import (  # type: ignore[import-not-found]
            Conduit,
            ConduitType,
        )

        lvl_id = (
            ElementId(int(cfg.level_id))
            if cfg.level_id is not None
            else FilteredElementCollector(doc).OfClass(Level).FirstElementId()
        )
        conduit_type_id = FilteredElementCollector(doc).OfClass(ConduitType).FirstElementId()
        conduit = Conduit.Create(doc, conduit_type_id, start_xyz, end_xyz, lvl_id)
        diam_param = conduit.get_Parameter(BuiltInParameter.RBS_CONDUIT_DIAMETER_PARAM)
        if diam_param is not None and not diam_param.IsReadOnly:
            diam_param.Set(diameter_ft)
        if cfg.system_type:
            for pname in ("System Type", "System Classification"):
                try:
                    set_parameter_value(conduit, pname, cfg.system_type)
                    break
                except KeyError:
                    continue

    dx_ft = float(end_xyz.X - start_xyz.X)
    dy_ft = float(end_xyz.Y - start_xyz.Y)
    dz_ft = float(end_xyz.Z - start_xyz.Z)
    length_mm = round(ft_to_mm(math.sqrt(dx_ft * dx_ft + dy_ft * dy_ft + dz_ft * dz_ft)), 4)

    return {
        "id": element_id_to_int(getattr(conduit, "Id", getattr(conduit, "id", 0))),
        "length_mm": length_mm,
        "diameter_mm": diameter_mm,
        "iec_standard_size": int(diameter_mm) in _VALID_IEC_NOMINAL_MM,
        "system_type": cfg.system_type,
        "success": True,
    }
