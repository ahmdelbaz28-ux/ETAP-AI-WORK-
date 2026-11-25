"""cad_bim/autocad/commands/blocks.py — Priority 2 AutoCAD Block Insertion & Attribute Commands."""

from __future__ import annotations

import math
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cad_bim.autocad.acad_api import AcadApi


class InsertBlockInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    block_name: Optional[str] = None
    name: Optional[str] = None
    insertion_point: Optional[list[float]] = None
    position: Optional[list[float]] = None
    scale: float = Field(default=1.0, gt=0.0)
    scale_x: Optional[float] = Field(default=None, gt=0.0)
    scale_y: Optional[float] = Field(default=None, gt=0.0)
    scale_z: Optional[float] = Field(default=None, gt=0.0)
    rotation: Optional[float] = None
    rotation_deg: Optional[float] = None
    attributes: dict[str, str] = Field(default_factory=dict)
    attribute_values: dict[str, str] = Field(default_factory=dict)
    layer: Optional[str] = None
    color: Optional[int] = Field(default=None, ge=0, le=256)
    source_element_id: Optional[str] = None
    element_type: str = "block"

    @model_validator(mode="after")
    def _resolve_aliases(self) -> InsertBlockInput:
        if not (self.block_name or self.name):
            raise ValueError("Block name ('block_name' or 'name') is required.")
        pt = self.insertion_point or self.position or [0.0, 0.0, 0.0]
        if len(pt) < 2 or len(pt) > 3:
            raise ValueError("Block insertion point must have 2 or 3 coordinates.")
        self.insertion_point = pt
        return self


class GetBlockAttributesInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    handle: str = Field(min_length=1)


def execute_insert_block(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Insert a block reference with scaling, rotation, and electrical tag attributes."""
    cfg = InsertBlockInput.model_validate(params)
    resolved_name = str(cfg.block_name or cfg.name)
    rot_rad = (
        float(cfg.rotation)
        if cfg.rotation is not None
        else float(cfg.rotation_deg) * (math.pi / 180.0)
        if cfg.rotation_deg is not None
        else 0.0
    )
    merged_attrs = {**cfg.attribute_values, **cfg.attributes}
    return acad.insert_block(
        resolved_name,
        cfg.insertion_point or [0.0, 0.0, 0.0],
        scale_x=cfg.scale_x or cfg.scale,
        scale_y=cfg.scale_y or cfg.scale,
        scale_z=cfg.scale_z or cfg.scale,
        rotation=rot_rad,
        attributes=merged_attrs,
        layer=cfg.layer,
        color=cfg.color,
        source_element_id=cfg.source_element_id,
        element_type=cfg.element_type,
    )


def execute_get_block_attributes(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Read block tag attributes and dynamic properties for a block reference handle."""
    cfg = GetBlockAttributesInput.model_validate(params)
    return acad.get_block_attributes(cfg.handle)
