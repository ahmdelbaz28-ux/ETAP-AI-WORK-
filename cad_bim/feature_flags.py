"""cad_bim/feature_flags.py — Stage 0 CAD/BIM Feature Flag Governance Helpers."""

from __future__ import annotations

from api.feature_flags import is_strict_feature_enabled

CAD_BIM_FEATURE_FLAGS: tuple[str, ...] = (
    "cad_desktop_bridge",
    "autocad_drawing",
    "revit_bim",
    "revit_sync",
)


def is_cad_feature_enabled(flag_key: str) -> bool:
    """Return strict feature flag state for a registered CAD/BIM capability."""
    return is_strict_feature_enabled(flag_key, default=False)


__all__ = ["CAD_BIM_FEATURE_FLAGS", "is_cad_feature_enabled"]
