"""cad_bim/revit/commands/document_info.py — Revit Document Query Commands."""

from __future__ import annotations

from typing import Any

from cad_bim.revit.revit_api import RevitApi


def execute_get_info(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Return active Revit document metadata on Main Thread."""
    del params
    return revit.get_info()
