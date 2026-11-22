"""Canonical system model builder.

Provides build_system_from_spec to construct a core_model.system.System from
a SystemSpec, dict specification, or pydantic model. Re-uses the canonical
services.study_service._build_system_from_spec implementation to ensure
identical bus, branch, generator, and load construction without duplication.
"""

from __future__ import annotations

from typing import Any

from core_model.specs import SystemSpec
from core_model.system import System


def build_system_from_spec(spec: Any) -> System:
    """Build a core_model System instance from a specification.

    Accepts:
      - System: returned directly (identity)
      - SystemSpec: constructed via canonical _build_system_from_spec
      - dict: parsed into SystemSpec and constructed
      - Object with model_dump(): dumped to dict, parsed into SystemSpec and constructed

    Raises:
      - TypeError: if spec is not a supported type
      - ValueError: if spec fails reference or parameter validation
    """
    if isinstance(spec, System):
        return spec

    from services.study_service import _build_system_from_spec

    if isinstance(spec, SystemSpec):
        return _build_system_from_spec(spec)

    if isinstance(spec, dict):
        validated_spec = SystemSpec.model_validate(spec)
        return _build_system_from_spec(validated_spec)

    if hasattr(spec, "model_dump") and callable(spec.model_dump):
        validated_spec = SystemSpec.model_validate(spec.model_dump())
        return _build_system_from_spec(validated_spec)

    raise TypeError(
        f"Expected System, SystemSpec, dict, or model with model_dump(), got {type(spec).__name__}"
    )


__all__ = ["build_system_from_spec"]
