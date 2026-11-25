"""cad_bim/truth/export_fidelity.py — Export Fidelity Classification for Chat & Reconciliation."""

from __future__ import annotations

from enum import Enum


class ExportFidelity(str, Enum):
    LOSSLESS = "LOSSLESS"
    PARTIALLY_LOSSLESS = "PARTIALLY_LOSSLESS"
    LOSSY = "LOSSY"
    UNSUPPORTED_MAPPING = "UNSUPPORTED_MAPPING"


def classify_export_fidelity(
    *,
    total_elements: int,
    mapped_elements: int,
    unsupported_elements: int = 0,
    dropped_properties: int = 0,
) -> ExportFidelity:
    if total_elements <= 0 or (mapped_elements == 0 and unsupported_elements > 0):
        return ExportFidelity.UNSUPPORTED_MAPPING
    if unsupported_elements > 0 or mapped_elements < total_elements:
        return ExportFidelity.LOSSY
    if dropped_properties > 0:
        return ExportFidelity.PARTIALLY_LOSSLESS
    return ExportFidelity.LOSSLESS
