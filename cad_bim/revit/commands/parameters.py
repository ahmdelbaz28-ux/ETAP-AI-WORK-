"""cad_bim/revit/commands/parameters.py — Priority 2 Revit Element Parameter Get/Set Commands."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cad_bim.revit.revit_api import RevitApi, RevitApiError
from cad_bim.revit.utils.parameters import get_parameter_value, set_parameter_value


class _ElementParamBase(BaseModel):
    model_config = ConfigDict(extra="ignore")

    element_id: Optional[int] = None
    id: Optional[int] = None
    name: str = Field(min_length=1, max_length=255)

    @model_validator(mode="after")
    def _resolve_id(self) -> _ElementParamBase:
        if self.element_id is None and self.id is not None:
            self.element_id = self.id
        if self.element_id is None:
            raise ValueError("element_id parameter is required.")
        return self


class GetParameterInput(_ElementParamBase):
    pass


class SetParameterInput(_ElementParamBase):
    value: Any


def _lookup_element(doc: Any, element_id: int) -> Any:
    if hasattr(doc, "get_element_by_int"):
        el = doc.get_element_by_int(element_id)
    else:
        from Autodesk.Revit.DB import ElementId  # type: ignore[import-not-found]

        el = doc.GetElement(ElementId(int(element_id)))
    if el is None:
        raise RevitApiError("ELEMENT_NOT_FOUND", f"Element {element_id} not found.")
    return el


def execute_get_parameter(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Lookup parameter on element by ID and return typed value."""
    cfg = GetParameterInput.model_validate(params)
    doc = revit.get_active_document()
    el = _lookup_element(doc, int(cfg.element_id))  # type: ignore[arg-type]
    try:
        value = get_parameter_value(el, cfg.name)
    except KeyError as exc:
        raise RevitApiError("PARAMETER_NOT_FOUND", str(exc)) from exc
    return {"element_id": cfg.element_id, "name": cfg.name, "value": value, "success": True}


def execute_set_parameter(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Update parameter on element by ID with typed conversion."""
    cfg = SetParameterInput.model_validate(params)
    doc = revit.get_active_document()
    el = _lookup_element(doc, int(cfg.element_id))  # type: ignore[arg-type]
    try:
        updated = set_parameter_value(el, cfg.name, cfg.value)
    except KeyError as exc:
        raise RevitApiError("PARAMETER_NOT_FOUND", str(exc)) from exc
    except PermissionError as exc:
        raise RevitApiError("PARAMETER_READ_ONLY", str(exc)) from exc
    return {
        "element_id": cfg.element_id,
        "name": cfg.name,
        "value": updated,
        "updated": True,
        "success": True,
    }
