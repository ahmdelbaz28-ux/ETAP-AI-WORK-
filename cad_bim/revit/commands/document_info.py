"""cad_bim/revit/commands/document_info.py — Priority 1 Revit Document & Model Query Commands."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from cad_bim.revit.revit_api import RevitApi, RevitApiError
from cad_bim.revit.utils.geometry import ft_to_mm
from cad_bim.revit.utils.parameters import element_id_to_int


class ListElementsInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: Optional[str] = None
    limit: int = Field(default=500, ge=1, le=2000)


def execute_get_info(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Return active Revit document title, path, and workshared state."""
    del params
    return revit.get_info()


def execute_list_elements(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """List model elements optionally filtered by BuiltInCategory name, capped at limit."""
    cfg = ListElementsInput.model_validate(params)
    doc = revit.get_active_document()
    elements: list[dict[str, Any]] = []

    if hasattr(doc, "iter_elements"):
        raw_items = doc.iter_elements(category=cfg.category)
    else:
        try:
            import System  # type: ignore[import-not-found]
            from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
                BuiltInCategory,
                FilteredElementCollector,
            )

            collector = FilteredElementCollector(doc).WhereElementIsNotElementType()
            if cfg.category:
                ok, built_in = System.Enum.TryParse(BuiltInCategory, cfg.category)
                if not ok:
                    raise RevitApiError(
                        "INVALID_CATEGORY",
                        f"Unsupported BuiltInCategory '{cfg.category}'.",
                    )
                collector = collector.OfCategory(built_in)
            raw_items = collector
        except RevitApiError:
            raise
        except ImportError as exc:
            raise RevitApiError("REVIT_CLR_UNAVAILABLE", f"RevitAPI unavailable: {exc}") from exc

    for el in raw_items:
        cat_obj = getattr(el, "Category", None)
        cat_name = str(getattr(cat_obj, "Name", "") or getattr(el, "category_name", "") or "")
        if cfg.category:
            el_cat_key = str(getattr(el, "built_in_category", cat_name))
            if cfg.category.lower() not in (el_cat_key.lower(), cat_name.lower()):
                continue
        elements.append(
            {
                "id": element_id_to_int(getattr(el, "Id", getattr(el, "id", 0))),
                "name": str(getattr(el, "Name", "")),
                "category": cat_name,
            }
        )
        if len(elements) >= cfg.limit:
            break

    return {"count": len(elements), "elements": elements}


def execute_list_levels(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """List Revit levels converting internal feet elevations into millimeters."""
    del params
    doc = revit.get_active_document()
    if hasattr(doc, "iter_levels"):
        raw_levels = doc.iter_levels()
    else:
        from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
            FilteredElementCollector,
            Level,
        )

        raw_levels = FilteredElementCollector(doc).OfClass(Level)

    levels = [
        {
            "id": element_id_to_int(getattr(lvl, "Id", getattr(lvl, "id", 0))),
            "name": str(getattr(lvl, "Name", "")),
            "elevation_mm": round(ft_to_mm(float(getattr(lvl, "Elevation", 0.0))), 3),
        }
        for lvl in raw_levels
    ]
    return {"count": len(levels), "elements": levels}


def execute_list_views(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """List non-template Revit views with ID, name, and view type."""
    del params
    doc = revit.get_active_document()
    if hasattr(doc, "iter_views"):
        raw_views = doc.iter_views()
    else:
        from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
            FilteredElementCollector,
            View,
        )

        raw_views = FilteredElementCollector(doc).OfClass(View)

    views = [
        {
            "id": element_id_to_int(getattr(v, "Id", getattr(v, "id", 0))),
            "name": str(getattr(v, "Name", "")),
            "type": str(getattr(v, "ViewType", "FloorPlan")),
        }
        for v in raw_views
        if not bool(getattr(v, "IsTemplate", False))
    ]
    return {"count": len(views), "views": views}


def execute_list_grids(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """List Revit datum grids with integer ElementId and name."""
    del params
    doc = revit.get_active_document()
    if hasattr(doc, "iter_grids"):
        raw_grids = doc.iter_grids()
    else:
        from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
            FilteredElementCollector,
            Grid,
        )

        raw_grids = FilteredElementCollector(doc).OfClass(Grid)

    grids = [
        {
            "id": element_id_to_int(getattr(g, "Id", getattr(g, "id", 0))),
            "name": str(getattr(g, "Name", "")),
        }
        for g in raw_grids
    ]
    return {"count": len(grids), "elements": grids}
