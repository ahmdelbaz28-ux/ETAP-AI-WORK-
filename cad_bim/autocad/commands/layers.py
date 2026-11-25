"""cad_bim/autocad/commands/layers.py — Priority 1 AutoCAD Layer Management Commands."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from cad_bim.autocad.acad_api import AcadApi
from cad_bim.autocad.utils.properties import STANDARD_ELECTRICAL_LAYERS


class CreateLayerInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=255)
    color_index: Optional[int] = Field(default=None, ge=1, le=255)
    color: Optional[int] = Field(default=None, ge=1, le=255)
    linetype: str = "Continuous"
    lineweight: Optional[int] = None


class SetActiveLayerInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(min_length=1, max_length=255)


def execute_create_layer(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Create a layer idempotently, defaulting standard electrical colors when omitted."""
    cfg = CreateLayerInput.model_validate(params)
    std_spec = STANDARD_ELECTRICAL_LAYERS.get(cfg.name)
    resolved_color = cfg.color_index if cfg.color_index is not None else cfg.color
    if resolved_color is None:
        resolved_color = int(std_spec["color"]) if std_spec else 7
    return acad.create_layer(
        cfg.name,
        color_index=resolved_color,
        linetype=cfg.linetype,
        lineweight=cfg.lineweight,
    )


def execute_set_active_layer(acad: AcadApi, params: dict[str, Any]) -> dict[str, Any]:
    """Switch the active drawing layer (Clayer equivalent)."""
    cfg = SetActiveLayerInput.model_validate(params)
    return acad.set_active_layer(cfg.name)


def ensure_standard_electrical_layers(acad: AcadApi) -> list[dict[str, Any]]:
    """Create all canonical AIA/IEEE electrical layers from DxfCloudGenerator."""
    results: list[dict[str, Any]] = []
    for layer_name, spec in STANDARD_ELECTRICAL_LAYERS.items():
        results.append(
            acad.create_layer(
                layer_name,
                color_index=int(spec["color"]),
                linetype="Continuous",
            )
        )
    return results
