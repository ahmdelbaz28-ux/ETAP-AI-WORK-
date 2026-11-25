"""cad_bim/autocad/commands/document.py — Priority 2 AutoCAD Document, Plot & Command Passthrough."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cad_bim.autocad.acad_api import AcadApi

MAX_SEND_COMMAND_LEN = 5000


class PlotPdfInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filepath: str = Field(min_length=1)
    layout: str = "Model"
    media_name: str = "ISO_full_bleed_A3_(420.00_x_297.00_MM)"


class FilePathInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filepath: Optional[str] = None
    file_path: Optional[str] = None


class OpenDocumentInput(FilePathInput):
    read_only: bool = False


class SaveAsInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filepath: Optional[str] = None
    file_path: Optional[str] = None


class SendCommandInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    command_string: str

    @field_validator("command_string")
    @classmethod
    def _validate_command_string(cls, val: str) -> str:
        stripped = val.strip()
        if not stripped:
            raise ValueError("command_string must not be empty.")
        if len(stripped) > MAX_SEND_COMMAND_LEN:
            raise ValueError(
                f"command_string exceeds the {MAX_SEND_COMMAND_LEN} character safety limit ({len(stripped)} chars)."
            )
        return stripped


class UndoGroupInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Literal["begin", "commit", "rollback"] = "begin"


def execute_plot_pdf(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Plot an AutoCAD layout to PDF using DWG To PDF.pc3."""
    cfg = PlotPdfInput.model_validate(params)
    return acad.plot_pdf(cfg.filepath, layout=cfg.layout, media_name=cfg.media_name)


def execute_save(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Save the active AutoCAD document."""
    del params
    return acad.save_document()


def execute_save_as(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Save the active AutoCAD document to a project-root allowlisted path."""
    cfg = SaveAsInput.model_validate(params)
    target = cfg.filepath or cfg.file_path
    if not target:
        raise ValueError("filepath parameter is required for save_as.")
    return acad.save_document_as(target)


def execute_open_document(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Open an AutoCAD drawing from an allowlisted path."""
    cfg = OpenDocumentInput.model_validate(params)
    target = cfg.filepath or cfg.file_path
    if not target:
        raise ValueError("filepath parameter is required for open_document.")
    return acad.open_drawing(target, read_only=cfg.read_only)


def execute_close_document(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Close the active AutoCAD document cleanly without forcing save unless requested."""
    save_changes = bool(params.get("save_changes", False))
    return acad.close_document(save_changes=save_changes)


def execute_zoom_extents(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Zoom viewport to full drawing extents."""
    del params
    return acad.zoom_extents()


def execute_undo_group(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Manage explicit AutoCAD UndoMark transaction boundaries."""
    cfg = UndoGroupInput.model_validate(params)
    return acad.undo_group(mode=cfg.mode)


def execute_send_command(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Execute dual-control-approved command string <= 5000 chars on AutoCAD command line."""
    cfg = SendCommandInput.model_validate(params)
    return acad.send_command(cfg.command_string)
