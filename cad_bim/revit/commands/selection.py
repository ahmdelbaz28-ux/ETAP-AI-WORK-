"""cad_bim/revit/commands/selection.py — Priority 2 Revit Selection & Element Deletion Commands."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cad_bim.revit.revit_api import RevitApi, RevitApiError
from cad_bim.revit.utils.parameters import element_id_to_int


class SelectElementsInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    element_ids: list[int] = Field(min_length=1)


class DeleteEntityInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    element_id: Optional[int] = None
    id: Optional[int] = None
    handle: Optional[str] = None

    @model_validator(mode="after")
    def _resolve_id(self) -> DeleteEntityInput:
        if self.element_id is None and self.id is not None:
            self.element_id = self.id
        if self.element_id is None and self.handle is not None:
            self.element_id = int(self.handle)
        if self.element_id is None:
            raise ValueError("element_id (or id/handle) parameter is required.")
        return self


def execute_select_elements(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Set active UIDocument selection to specified integer ElementIds."""
    cfg = SelectElementsInput.model_validate(params)
    uidoc = revit.get_active_uidocument()
    if hasattr(uidoc, "set_selection"):
        uidoc.set_selection(cfg.element_ids)
    else:
        from Autodesk.Revit.DB import ElementId  # type: ignore[import-not-found]

        uidoc.Selection.SetElementIds([ElementId(int(eid)) for eid in cfg.element_ids])
    return {"selected": len(cfg.element_ids), "element_ids": cfg.element_ids, "success": True}


def execute_get_selection(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Return currently selected elements in Revit UIDocument."""
    del params
    doc = revit.get_active_document()
    uidoc = revit.get_active_uidocument()
    if hasattr(uidoc, "get_selection"):
        ids = list(uidoc.get_selection())
        elements = []
        for eid in ids:
            el = doc.get_element_by_int(eid) if hasattr(doc, "get_element_by_int") else None
            elements.append({"id": int(eid), "name": getattr(el, "Name", "") if el else ""})
        return {"count": len(elements), "elements": elements}

    elements = []
    for eid in uidoc.Selection.GetElementIds():
        el = doc.GetElement(eid)
        elements.append({"id": element_id_to_int(eid), "name": str(getattr(el, "Name", "")) if el else ""})
    return {"count": len(elements), "elements": elements}


def execute_delete_entity(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Delete an element by ID inside active Transaction (gated by approval + undo_group)."""
    cfg = DeleteEntityInput.model_validate(params)
    doc = revit.get_active_document()
    target_id = int(cfg.element_id)  # type: ignore[arg-type]
    if hasattr(doc, "delete_element_by_int"):
        ok = doc.delete_element_by_int(target_id)
        if not ok:
            raise RevitApiError("ELEMENT_NOT_FOUND", f"Element {target_id} not found.")
    else:
        from Autodesk.Revit.DB import ElementId  # type: ignore[import-not-found]

        doc.Delete(ElementId(target_id))
    return {"deleted_id": target_id, "success": True}
