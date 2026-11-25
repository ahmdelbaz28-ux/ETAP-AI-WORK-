"""cad_bim/autocad/commands/query.py — Priority 1 AutoCAD Query & Summary Commands."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from cad_bim.autocad.acad_api import AcadApi


class QueryElementsInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    layer: Optional[str] = None
    entity_type: Optional[str] = None
    limit: int = Field(default=500, ge=1, le=5000)


class GetEntityInfoInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    handle: str = Field(min_length=1)


def execute_query_elements(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Filter ModelSpace entities by optional layer/type with bounded limit."""
    cfg = QueryElementsInput.model_validate(params)
    return acad.query_elements(
        layer=cfg.layer,
        entity_type=cfg.entity_type,
        limit=cfg.limit,
    )


def execute_get_entity_info(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Return full entity summary (type, layer, color, bounds, block attributes)."""
    cfg = GetEntityInfoInput.model_validate(params)
    return acad.get_entity_info(cfg.handle)
