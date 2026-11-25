"""cad_bim/contracts/command_registry.py — Unified Desktop Bridge Command Contract (Gate N2.3).

Enforces:
- Risk classification: READ_ONLY / REVERSIBLE / ENGINEERING / SAFETY_CRITICAL / CRITICAL_PASSTHROUGH
- Permanent ban on ``execute_ai_command``
- Dual-control approval requirements (``capture_screen``, ``delete_entity``, ``send_command``, ``post_command``, file ops)
- Project-root path allowlist for file commands (``open_document``, ``save``, ``save_as``, ``close_document``)
- Planner visibility filtering (CRITICAL_PASSTHROUGH commands are never exposed to the LLM planner)
"""

from __future__ import annotations

import json
import logging
from enum import Enum
from pathlib import Path
from typing import Any

logger = logging.getLogger("cad_bim.command_registry")

_REGISTRY_PATH = Path(__file__).resolve().parent / "command_registry.json"
_REGISTRY_CACHE: dict[str, Any] = {"mtime_ns": None, "data": None}


class CommandCategory(str, Enum):
    READ_ONLY = "READ_ONLY"
    REVERSIBLE = "REVERSIBLE"
    ENGINEERING = "ENGINEERING"
    SAFETY_CRITICAL = "SAFETY_CRITICAL"
    CRITICAL_PASSTHROUGH = "CRITICAL_PASSTHROUGH"


class CommandContractError(ValueError):
    """Raised when a command violates the desktop bridge contract."""


def load_command_registry() -> dict[str, Any]:
    """Load command_registry.json with mtime caching; fails closed on read errors."""
    stat_res = _REGISTRY_PATH.stat()
    if _REGISTRY_CACHE["data"] is not None and _REGISTRY_CACHE["mtime_ns"] == stat_res.st_mtime_ns:
        return _REGISTRY_CACHE["data"]
    data = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))
    _REGISTRY_CACHE["mtime_ns"] = stat_res.st_mtime_ns
    _REGISTRY_CACHE["data"] = data
    return data


def get_command_spec(action: str) -> dict[str, Any]:
    reg = load_command_registry()
    if action in reg.get("forbidden_commands", []):
        raise CommandContractError(f"Command '{action}' is permanently forbidden.")
    spec = reg.get("commands", {}).get(action)
    if spec is None:
        raise CommandContractError(f"Command '{action}' is not registered in command_registry.json.")
    return spec


def validate_file_path_under_root(target_path: str, project_root: str | Path) -> Path:
    """Ensure file command targets stay strictly within the project root allowlist."""
    root = Path(project_root).resolve()
    candidate = Path(target_path).resolve()
    if candidate != root and root not in candidate.parents:
        raise CommandContractError(
            f"Path '{target_path}' escapes project root '{root}'."
        )
    return candidate


def validate_command_dispatch(
    action: str,
    *,
    target_software: str,
    approved: bool = False,
    undo_group_active: bool = False,
    file_path: str | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Validate a desktop bridge command against the unified contract."""
    spec = get_command_spec(action)
    if target_software not in spec.get("targets", []):
        raise CommandContractError(
            f"Command '{action}' is not supported for target '{target_software}'."
        )

    if spec.get("requires_approval") and not approved:
        raise CommandContractError(
            f"Command '{action}' requires dual-control approval."
        )

    if spec.get("requires_undo_group") and not undo_group_active:
        raise CommandContractError(
            f"Command '{action}' requires an active undo_group."
        )

    if spec.get("path_allowlist_required"):
        if not file_path or not project_root:
            raise CommandContractError(
                f"Command '{action}' requires file_path and project_root allowlist validation."
            )
        validate_file_path_under_root(file_path, project_root)

    if spec.get("audit_logged"):
        logger.info("AUDIT_BRIDGE_FILE_CMD action=%s target=%s", action, target_software)

    return spec


def get_planner_exposed_commands() -> list[str]:
    """Return commands allowed for LLM planner exposure (excludes CRITICAL_PASSTHROUGH)."""
    reg = load_command_registry()
    return [
        name
        for name, spec in reg.get("commands", {}).items()
        if spec.get("expose_to_planner", False)
        and spec.get("category") != CommandCategory.CRITICAL_PASSTHROUGH.value
    ]
