"""cad_bim/revit/electrical_extractor.py — Honest Electrical Asset Extractor from Revit Elements."""

from __future__ import annotations

from typing import Any, Iterable, Optional

import structlog

from cad_bim.revit.category_mapper import CategoryMapper
from cad_bim.revit.dto import ElectricalAssetDTO, RevitElementDTO
from cad_bim.revit.element_registry import ElementRegistry

logger = structlog.get_logger("cad_bim.revit.electrical_extractor")


def _extract_float(params: dict[str, Any], *keys: str) -> Optional[float]:
    for key in keys:
        if key in params and params[key] is not None and params[key] != "":
            try:
                return float(params[key])
            except (TypeError, ValueError):
                continue
    return None


class RevitElectricalExtractor:
    """Extracts typed ``ElectricalAssetDTO`` records without guessing missing electrical ratings."""

    def __init__(self, category_mapper: Optional[CategoryMapper] = None) -> None:
        self._mapper = category_mapper or CategoryMapper()

    def extract_asset(self, element: RevitElementDTO) -> Optional[ElectricalAssetDTO]:
        """Extract an ``ElectricalAssetDTO`` if ``element`` maps to electrical/SCADA power systems."""
        attrs = self._mapper.map_category_to_attributes(element.category)
        if not attrs["is_electrical"]:
            return None

        mapped = self._mapper.transform_for_etap(element.model_dump())
        etap_params = mapped["parameters"]
        asset_type = mapped["equipment_type"]

        voltage_v = _extract_float(
            etap_params,
            "VoltageRating_V",
            "PrimaryVoltage_V",
            "SystemVoltage_V",
        )
        power_w = _extract_float(etap_params, "PowerRating_W")
        if power_w is None:
            power_kw = _extract_float(etap_params, "PowerRating_kW")
            if power_kw is not None:
                power_w = power_kw * 1000.0
        current_a = _extract_float(etap_params, "CurrentRating_A")

        data_gaps: list[str] = []
        if voltage_v is None:
            data_gaps.append(f"{element.id}:INSUFFICIENT_DATA:VoltageRating_V")
        if power_w is None and asset_type in {"Transformer", "Generator", "UninterruptiblePowerSupply"}:
            data_gaps.append(f"{element.id}:INSUFFICIENT_DATA:PowerRating_W")

        raw_connections = element.parameters.get("Connections") or []
        connections = [str(c) for c in raw_connections] if isinstance(raw_connections, list) else []

        return ElectricalAssetDTO(
            element_id=element.id,
            ahmedetap_element_id=ElementRegistry.make_element_id(asset_type, element.id),
            asset_type=asset_type,
            name=element.name,
            voltage_rating_v=voltage_v,
            power_rating_w=power_w,
            current_rating_a=current_a,
            manufacturer=etap_params.get("Manufacturer"),
            model=etap_params.get("ModelNumber"),
            serial_number=etap_params.get("SerialNumber"),
            connections=connections,
            location_mm=element.location,
            data_gaps=data_gaps,
            electrical_parameters=etap_params,
        )

    def extract_batch(self, elements: Iterable[RevitElementDTO]) -> list[ElectricalAssetDTO]:
        """Extract all electrical assets from a batch of Revit elements."""
        assets: list[ElectricalAssetDTO] = []
        for el in elements:
            asset = self.extract_asset(el)
            if asset is not None:
                assets.append(asset)
        logger.info("revit_electrical_assets_extracted", count=len(assets))
        return assets
