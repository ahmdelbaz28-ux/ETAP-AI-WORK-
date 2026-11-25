"""cad_bim/autocad/utils/properties.py — AIA/IEEE electrical layer standards, reconciliation & data gaps."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator

# Single source of truth mirrored from DxfCloudGenerator.LAYERS
STANDARD_ELECTRICAL_LAYERS: dict[str, dict[str, Any]] = dict(DxfCloudGenerator.LAYERS)


def get_standard_layer_spec(layer_name: str) -> Optional[dict[str, Any]]:
    """Return canonical layer specification if ``layer_name`` is a standard electrical layer."""
    return STANDARD_ELECTRICAL_LAYERS.get(layer_name)


def format_insufficient_data_marker(field_name: str) -> str:
    """Format explicit non-fabricated missing-data marker matching AhmedETAP truth policy."""
    clean = str(field_name).strip()
    if not clean:
        raise ValueError("field_name for INSUFFICIENT_DATA marker must not be empty.")
    if clean.startswith("INSUFFICIENT_DATA:"):
        return clean
    return f"INSUFFICIENT_DATA:{clean}"


@dataclass
class ReconciliationEntry:
    """Traceability record linking a drawing entity handle back to an ETAP element ID."""

    source_element_id: str
    element_type: str
    drawing_entity_handles: list[str] = field(default_factory=list)
    layer: str = "0"


class ReconciliationTracker:
    """Tracks source-to-drawing handle mapping across live AutoCAD drawing sessions."""

    def __init__(self) -> None:
        self._entries: dict[str, ReconciliationEntry] = {}

    def record(
        self,
        *,
        handle: str,
        source_element_id: str,
        element_type: str,
        layer: str = "0",
    ) -> ReconciliationEntry:
        """Record an entity handle under ``source_element_id`` idempotently."""
        entry = self._entries.get(source_element_id)
        if entry is None:
            entry = ReconciliationEntry(
                source_element_id=source_element_id,
                element_type=element_type,
                drawing_entity_handles=[handle],
                layer=layer,
            )
            self._entries[source_element_id] = entry
        elif handle not in entry.drawing_entity_handles:
            entry.drawing_entity_handles.append(handle)
        return entry

    def get(self, source_element_id: str) -> Optional[ReconciliationEntry]:
        """Look up reconciliation entry by source element ID."""
        return self._entries.get(source_element_id)

    def to_list(self) -> list[dict[str, Any]]:
        """Serialize tracked entries identically to DxfCloudGenerator reconciliation_map."""
        return [
            {
                "source_element_id": entry.source_element_id,
                "element_type": entry.element_type,
                "drawing_entity_handles": list(entry.drawing_entity_handles),
                "layer": entry.layer,
            }
            for entry in self._entries.values()
        ]

    def clear(self) -> None:
        """Clear tracked entries."""
        self._entries.clear()
