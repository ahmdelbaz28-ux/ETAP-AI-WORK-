"""cad_bim/revit/commands/views_sheets.py — Priority 2 Revit Sheet, Export & Document Lifecycle."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from cad_bim.revit.revit_api import RevitApi, RevitApiError
from cad_bim.revit.utils.parameters import element_id_to_int, set_parameter_value


class CreateSheetInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    titleblock_name: str = ""
    sheet_number: str = ""
    sheet_name: str = ""
    view_id: Optional[int] = None


class ExportFileInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filepath: str = Field(min_length=1)
    view_id: Optional[int] = None


class OpenRevitDocInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filepath: Optional[str] = None
    file_path: Optional[str] = None


def execute_create_sheet(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Create a ViewSheet using a matching titleblock FamilySymbol and optional viewport placement."""
    cfg = CreateSheetInput.model_validate(params)
    doc = revit.get_active_document()

    if hasattr(doc, "create_sheet"):
        sheet = doc.create_sheet(
            titleblock_name=cfg.titleblock_name,
            sheet_number=cfg.sheet_number,
            sheet_name=cfg.sheet_name,
            view_id=cfg.view_id,
        )
        return {
            "id": element_id_to_int(getattr(sheet, "Id", getattr(sheet, "id", 0))),
            "number": str(getattr(sheet, "SheetNumber", cfg.sheet_number)),
            "name": str(getattr(sheet, "SheetName", cfg.sheet_name)),
            "view_placed": cfg.view_id is not None,
            "success": True,
        }

    from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
        XYZ,
        BuiltInCategory,
        ElementId,
        FamilySymbol,
        FilteredElementCollector,
        View,
        Viewport,
        ViewSheet,
    )

    tblock = None
    for fs in (
        FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_TitleBlocks).OfClass(FamilySymbol)
    ):
        if not cfg.titleblock_name or fs.Name.lower() == cfg.titleblock_name.lower():
            tblock = fs
            break
    if tblock is None:
        raise RevitApiError("TITLEBLOCK_NOT_FOUND", f"TitleBlock '{cfg.titleblock_name}' not found.")
    if not tblock.IsActive:
        tblock.Activate()
        doc.Regenerate()

    sheet = ViewSheet.Create(doc, tblock.Id)
    if cfg.sheet_number:
        set_parameter_value(sheet, "Sheet Number", cfg.sheet_number)
    if cfg.sheet_name:
        set_parameter_value(sheet, "Sheet Name", cfg.sheet_name)
    view_placed = False
    if cfg.view_id is not None:
        view = doc.GetElement(ElementId(int(cfg.view_id)))
        if isinstance(view, View) and view.CanBePlacedOnAViewSheet(sheet):
            Viewport.Create(doc, sheet.Id, view.Id, XYZ.Zero)
            view_placed = True
    return {
        "id": element_id_to_int(sheet.Id),
        "number": str(sheet.SheetNumber),
        "view_placed": view_placed,
        "success": True,
    }


def _export_with_format(revit: RevitApi, params: dict[str, Any], fmt: str) -> dict[str, Any]:
    cfg = ExportFileInput.model_validate(params)
    doc = revit.get_active_document()
    out_path = Path(cfg.filepath).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if hasattr(doc, "export_file"):
        ok = bool(doc.export_file(filepath=str(out_path), fmt=fmt, view_id=cfg.view_id))
        return {"exported": ok, "path": str(out_path), "format": fmt, "success": ok}

    from Autodesk.Revit.DB import (  # type: ignore[import-not-found]
        DWGExportOptions,
        ElementId,
        FilteredElementCollector,
        IFCExportOptions,
        PDFExportOptions,
        View,
        ViewType,
    )

    folder = str(out_path.parent)
    stem = out_path.stem
    if cfg.view_id is not None:
        view_ids = [ElementId(int(cfg.view_id))]
    else:
        view_ids = [
            v.Id
            for v in FilteredElementCollector(doc).OfClass(View)
            if not v.IsTemplate and v.ViewType == ViewType.FloorPlan
        ] or [doc.ActiveView.Id]

    if fmt == "dwg":
        ok = bool(doc.Export(folder, stem, view_ids, DWGExportOptions()))
    elif fmt == "pdf":
        ok = bool(doc.Export(folder, stem, view_ids, PDFExportOptions()))
    else:
        doc.Export(folder, stem, IFCExportOptions())
        ok = True
    return {"exported": ok, "path": str(out_path), "format": fmt, "success": ok}


def execute_export_dwg(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    return _export_with_format(revit, params, "dwg")


def execute_export_pdf(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    return _export_with_format(revit, params, "pdf")


def execute_export_ifc(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    return _export_with_format(revit, params, "ifc")


def execute_plot_pdf(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Alias mapping unified ``plot_pdf`` action onto Revit PDF export."""
    return execute_export_pdf(revit, params)


def execute_zoom_to_fit(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    del params
    uidoc = revit.get_active_uidocument()
    if hasattr(uidoc, "zoom_to_fit"):
        uidoc.zoom_to_fit()
        return {"zoomed": True, "success": True}
    active_view = uidoc.ActiveView
    uiapp = revit._uiapp
    for uiv in uiapp.GetOpenUIViews():
        if element_id_to_int(uiv.ViewId) == element_id_to_int(active_view.Id):
            uiv.ZoomToFit()
            uidoc.RefreshActiveView()
            return {"zoomed": True, "success": True}
    raise RevitApiError("VIEW_NOT_OPEN", "Active view has no open UIView.")


def execute_save(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    del params
    doc = revit.get_active_document()
    path_name = str(getattr(doc, "PathName", ""))
    if not path_name:
        return {"saved": False, "reason": "Document has no path (unsaved model).", "success": True}
    doc.Save()
    return {"saved": True, "path": path_name, "success": True}


def execute_save_as(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    cfg = OpenRevitDocInput.model_validate(params)
    target = cfg.filepath or cfg.file_path
    if not target:
        raise ValueError("filepath parameter is required for save_as.")
    doc = revit.get_active_document()
    out_path = str(Path(target).resolve())
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    doc.SaveAs(out_path)
    return {"saved": True, "path": out_path, "success": True}


def execute_open_document(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    cfg = OpenRevitDocInput.model_validate(params)
    target = cfg.filepath or cfg.file_path
    if not target:
        raise ValueError("filepath parameter is required for open_document.")
    resolved = Path(target).resolve()
    if not resolved.exists():
        raise RevitApiError("FILE_NOT_FOUND", f"Revit model not found: {resolved}")
    revit.assert_main_thread()
    uiapp = revit._uiapp
    if hasattr(uiapp, "open_document"):
        uiapp.open_document(str(resolved))
    else:
        from Autodesk.Revit.DB import OpenOptions  # type: ignore[import-not-found]

        uiapp.OpenAndActivateDocument(str(resolved), OpenOptions(), False)
    return {"opened": True, "path": str(resolved), "success": True}


def execute_close_document(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    save_changes = bool(params.get("save_changes", False))
    doc = revit.get_active_document()
    title = str(getattr(doc, "Title", ""))
    if save_changes and getattr(doc, "PathName", ""):
        doc.Save()
    doc.Close(False)
    return {"closed": True, "title": title, "success": True}
