"""cad_bim/revit/utils/parameters.py — Revit Parameter Lookup, Typing & ElementId Helpers."""

from __future__ import annotations

from typing import Any


def element_id_to_int(element_id: Any) -> int:
    """Normalize Revit ElementId (Revit <=2023 IntegerValue vs Revit 2024+ Value) to int."""
    if isinstance(element_id, int):
        return element_id
    if hasattr(element_id, "Value"):
        return int(element_id.Value)
    if hasattr(element_id, "IntegerValue"):
        return int(element_id.IntegerValue)
    return int(element_id)


def get_parameter_value(element: Any, param_name: str) -> Any:
    """Lookup parameter by name on a Revit element and extract typed JSON-safe value."""
    param = element.LookupParameter(param_name) if hasattr(element, "LookupParameter") else None
    if param is None:
        raise KeyError(f"Parameter '{param_name}' not found on element.")
    val_str = param.AsValueString() if hasattr(param, "AsValueString") else None
    storage = str(getattr(param, "StorageType", "")).lower()
    if "integer" in storage and hasattr(param, "AsInteger"):
        return int(param.AsInteger())
    if "double" in storage and hasattr(param, "AsDouble"):
        return float(param.AsDouble())
    if "string" in storage and hasattr(param, "AsString"):
        return param.AsString()
    if val_str is not None:
        return val_str
    return getattr(param, "Value", None)


def set_parameter_value(element: Any, param_name: str, value: Any) -> Any:
    """Set parameter using ``Set`` for numeric values or ``SetValueString`` / string fallback."""
    param = element.LookupParameter(param_name) if hasattr(element, "LookupParameter") else None
    if param is None:
        raise KeyError(f"Parameter '{param_name}' not found on element.")
    if getattr(param, "IsReadOnly", False):
        raise PermissionError(f"Parameter '{param_name}' is read-only.")

    if isinstance(value, bool):
        param.Set(1 if value else 0)
    elif isinstance(value, (int, float)):
        param.Set(value)
    else:
        text_val = str(value)
        if hasattr(param, "SetValueString") and getattr(param, "StorageType", "String") != "String":
            if not param.SetValueString(text_val):
                param.Set(text_val)
        else:
            param.Set(text_val)
    return value
