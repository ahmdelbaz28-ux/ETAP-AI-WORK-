"""cad_bim/autocad/commands/annotation.py — Priority 1 AutoCAD Text & MText Commands."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from cad_bim.autocad.acad_api import AcadApi
from cad_bim.autocad.utils.properties import format_insufficient_data_marker


class DrawTextInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str
    insertion_point: list[float] = Field(min_length=2, max_length=3)
    height: float = Field(default=2.0, gt=0.0)
    layer: Optional[str] = None
    color: Optional[int] = Field(default=None, ge=0, le=256)
    source_element_id: Optional[str] = None
    element_type: str = "annotation"
    missing_field: Optional[str] = None


class DrawMTextInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str
    insertion_point: list[float] = Field(min_length=2, max_length=3)
    width: float = Field(default=50.0, gt=0.0)
    height: float = Field(default=2.0, gt=0.0)
    attachment: Optional[int] = Field(default=None, ge=1, le=9)
    layer: Optional[str] = None
    color: Optional[int] = Field(default=None, ge=0, le=256)
    source_element_id: Optional[str] = None
    element_type: str = "annotation"
    missing_field: Optional[str] = None


def execute_draw_text(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Validate and draw single-line DBText (preserving explicit INSUFFICIENT_DATA gaps)."""
    cfg = DrawTextInput.model_validate(params)
    rendered_text = format_insufficient_data_marker(cfg.missing_field) if cfg.missing_field else cfg.text
    return acad.draw_text(
        rendered_text,
        cfg.insertion_point,
        height=cfg.height,
        layer=cfg.layer or ("E-TEXT-ANNO" if cfg.missing_field else None),
        color=cfg.color,
        source_element_id=cfg.source_element_id,
        element_type=cfg.element_type,
    )


def execute_draw_mtext(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Validate and draw MText (preferred for engineering annotations and multi-line notes)."""
    cfg = DrawMTextInput.model_validate(params)
    rendered_text = format_insufficient_data_marker(cfg.missing_field) if cfg.missing_field else cfg.text
    return acad.draw_mtext(
        rendered_text,
        cfg.insertion_point,
        width=cfg.width,
        height=cfg.height,
        attachment=cfg.attachment,
        layer=cfg.layer or ("E-TEXT-ANNO" if cfg.missing_field else None),
        color=cfg.color,
        source_element_id=cfg.source_element_id,
        element_type=cfg.element_type,
    )
