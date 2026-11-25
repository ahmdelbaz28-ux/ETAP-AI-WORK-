"""cad_bim/revit/commands/family_placement.py — Priority 1 Revit Family Placement Commands."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cad_bim.revit.revit_api import RevitApi, RevitApiError
from cad_bim.revit.utils.geometry import xyz_from_mm
from cad_bim.revit.utils.parameters import element_id_to_int, set_parameter_value


class PlaceFamilyInstanceInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    family: Optional[str] = None
    family_name: Optional[str] = None
    symbol: Optional[str] = None
    symbol_name: Optional[str] = None
    family_file_path: Optional[str] = None
    family_path: Optional[str] = None
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    parameters: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _resolve_names(self) -> PlaceFamilyInstanceInput:
        self.family = self.family or self.family_name or ""
        self.symbol = self.symbol or self.symbol_name or self.family
        self.family_file_path = self.family_file_path or self.family_path
        if not self.family and not self.symbol:
            raise ValueError("Family or symbol name is required.")
        return self


class PlaceFamilyInstanceHostedInput(PlaceFamilyInstanceInput):
    host_id: Optional[int] = None


def _apply_parameters(element: Any, parameters: dict[str, Any]) -> dict[str, Any]:
    applied: dict[str, Any] = {}
    if not parameters:
        return applied
    for k, v in parameters.items():
        if hasattr(element, "set_parameter"):
            element.set_parameter(k, v)
        else:
            set_parameter_value(element, k, v)
        applied[k] = v
    return applied


def execute_place_family_instance(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Locate or load a Revit FamilySymbol, activate it, place instance at mm XYZ, and set params."""
    cfg = PlaceFamilyInstanceInput.model_validate(params)
    doc = revit.get_active_document()
    xyz = xyz_from_mm((cfg.x, cfg.y, cfg.z))

    if hasattr(doc, "place_family_instance"):
        inst = doc.place_family_instance(
            family_name=cfg.family or "",
            symbol_name=cfg.symbol or "",
            family_file_path=cfg.family_file_path,
            xyz=xyz,
        )
        applied = _apply_parameters(inst, cfg.parameters)
        return {
            "id": element_id_to_int(getattr(inst, "Id", getattr(inst, "id", 0))),
            "family": getattr(inst, "family_name", cfg.family),
            "symbol": getattr(inst, "symbol_name", cfg.symbol),
            "applied_parameters": applied,
            "success": True,
        }

    from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
        FamilySymbol,
        FilteredElementCollector,
    )
    from Autodesk.Revit.DB.Structure import StructuralType  # type: ignore[import-not-found]

    symbol = None
    for fs in FilteredElementCollector(doc).OfClass(FamilySymbol):
        if (cfg.symbol and fs.Name.lower() == cfg.symbol.lower()) or (
            cfg.family and cfg.family.lower() in fs.FamilyName.lower()
        ):
            symbol = fs
            break
    if symbol is None and cfg.family_file_path:
        ok, loaded = doc.LoadFamilySymbol(cfg.family_file_path, cfg.symbol or "")
        if ok:
            symbol = loaded
    if symbol is None:
        raise RevitApiError(
            "FAMILY_SYMBOL_NOT_FOUND",
            f"FamilySymbol '{cfg.symbol}' (Family '{cfg.family}') not found or loaded.",
        )
    if not symbol.IsActive:
        symbol.Activate()
        doc.Regenerate()
    inst = doc.Create.NewFamilyInstance(xyz, symbol, StructuralType.NonStructural)
    applied = _apply_parameters(inst, cfg.parameters)
    return {
        "id": element_id_to_int(inst.Id),
        "family": str(symbol.FamilyName),
        "symbol": str(symbol.Name),
        "applied_parameters": applied,
        "success": True,
    }


def execute_place_family_instance_hosted(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Place a hosted family instance into a wall/host element respecting its level."""
    cfg = PlaceFamilyInstanceHostedInput.model_validate(params)
    doc = revit.get_active_document()
    xyz = xyz_from_mm((cfg.x, cfg.y, cfg.z))

    if hasattr(doc, "place_family_instance_hosted"):
        inst = doc.place_family_instance_hosted(
            family_name=cfg.family or "",
            symbol_name=cfg.symbol or "",
            host_id=cfg.host_id,
            xyz=xyz,
        )
        applied = _apply_parameters(inst, cfg.parameters)
        return {
            "id": element_id_to_int(getattr(inst, "Id", getattr(inst, "id", 0))),
            "hosted": bool(cfg.host_id is not None),
            "host_id": cfg.host_id,
            "level_id": getattr(inst, "level_id", None),
            "applied_parameters": applied,
            "success": True,
        }

    from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
        ElementId,
        FamilySymbol,
        FilteredElementCollector,
        Level,
    )
    from Autodesk.Revit.DB.Structure import StructuralType  # type: ignore[import-not-found]

    symbol = None
    for fs in FilteredElementCollector(doc).OfClass(FamilySymbol):
        if cfg.family and (fs.Name.lower() == cfg.family.lower() or cfg.family.lower() in fs.FamilyName.lower()):
            symbol = fs
            break
    if symbol is None:
        raise RevitApiError("FAMILY_SYMBOL_NOT_FOUND", f"Family '{cfg.family}' not found.")
    if not symbol.IsActive:
        symbol.Activate()
        doc.Regenerate()
    host = doc.GetElement(ElementId(int(cfg.host_id))) if cfg.host_id is not None else None
    if host is not None:
        host_lvl = doc.GetElement(host.LevelId)
        if isinstance(host_lvl, Level):
            inst = doc.Create.NewFamilyInstance(xyz, symbol, host, host_lvl, StructuralType.NonStructural)
        else:
            inst = doc.Create.NewFamilyInstance(xyz, symbol, host, StructuralType.NonStructural)
    else:
        inst = doc.Create.NewFamilyInstance(xyz, symbol, StructuralType.NonStructural)
    _apply_parameters(inst, cfg.parameters)
    return {"id": element_id_to_int(inst.Id), "hosted": host is not None, "success": True}
