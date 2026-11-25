"""cad_bim/autocad/commands/modify.py — Priority 2 AutoCAD Entity Modify & Delete Commands."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from cad_bim.autocad.acad_api import AcadApi


class ModifyEntityInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    handle: str = Field(min_length=1)
    properties: dict[str, Any] = Field(default_factory=dict)


class DeleteEntityInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    handle: str = Field(min_length=1)


def execute_modify_entity(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Modify properties or geometry of an existing AutoCAD entity by handle."""
    cfg = ModifyEntityInput.model_validate(params)
    return acad.modify_entity(cfg.handle, cfg.properties)


def execute_delete_entity(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Erase an existing AutoCAD entity by handle (gated by approval + undo_group)."""
    cfg = DeleteEntityInput.model_validate(params)
    return acad.delete_entity(cfg.handle)
