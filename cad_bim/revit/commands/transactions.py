"""cad_bim/revit/commands/transactions.py — Priority 2 Revit TransactionGroup & PostCommand."""

from __future__ import annotations

from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from cad_bim.contracts.command_registry import validate_command_dispatch
from cad_bim.revit.revit_api import RevitApi, RevitApiError
from cad_bim.transport.named_pipe_protocol import PipeTargetSoftware

ALLOWED_POSTABLE_COMMANDS: frozenset[str] = frozenset(
    {
        "Default3DView",
        "ZoomToFit",
        "ThinLines",
        "SyncWithCentral",
        "Conduit",
        "CableTray",
        "ElectricalEquipment",
        "ReloadLatest",
        "Save",
        "Sheet",
    }
)


class UndoGroupActionEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


class UndoGroupInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = "AhmedETAP Composite"
    actions: list[UndoGroupActionEntry] = Field(min_length=1)


class PostCommandInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    postable_command: str = Field(min_length=1)


def execute_undo_group(
    revit: RevitApi,
    params: dict[str, Any],
    *,
    handlers_lookup: dict[str, tuple[Callable[[RevitApi, dict[str, Any]], dict[str, Any]], bool]],
) -> dict[str, Any]:
    """Run multiple sub-commands inside one Revit ``TransactionGroup`` (Assimilate/RollBack)."""
    cfg = UndoGroupInput.model_validate(params)
    results: list[dict[str, Any]] = []
    with revit.transaction_group(cfg.name):
        for step in cfg.actions:
            if step.action == "undo_group":
                raise RevitApiError("NESTED_UNDO_GROUP_FORBIDDEN", "Nested undo_group is not permitted.")
            validate_command_dispatch(
                step.action,
                target_software=PipeTargetSoftware.REVIT.value,
                approved=True,
                undo_group_active=True,
            )
            entry = handlers_lookup.get(step.action)
            if entry is None:
                raise RevitApiError("NOT_IMPLEMENTED", f"Revit sub-action '{step.action}' not implemented.")
            fn, mutating = entry
            if mutating:
                with revit.transaction(f"{cfg.name}:{step.action}"):
                    results.append(fn(revit, step.params))
            else:
                results.append(fn(revit, step.params))
    return {"executed": len(results), "results": results, "assimilated": True, "success": True}


def execute_post_command(revit: RevitApi, params: dict[str, Any]) -> dict[str, Any]:
    """Validate enum name and queue a native Revit ``PostableCommand`` safely."""
    cfg = PostCommandInput.model_validate(params)
    matched = next(
        (cmd for cmd in ALLOWED_POSTABLE_COMMANDS if cmd.lower() == cfg.postable_command.lower()),
        None,
    )
    revit.assert_main_thread()
    uiapp = revit._uiapp
    if hasattr(uiapp, "post_command"):
        if matched is None:
            raise RevitApiError(
                "INVALID_POSTABLE_COMMAND",
                f"Unknown or disallowed PostableCommand '{cfg.postable_command}'.",
            )
        uiapp.post_command(matched)
        return {"queued": True, "command": matched, "success": True}

    from Autodesk.Revit.UI import PostableCommand, RevitCommandId  # type: ignore[import-not-found]

    try:
        pc = getattr(PostableCommand, matched or cfg.postable_command)
    except AttributeError as exc:
        raise RevitApiError(
            "INVALID_POSTABLE_COMMAND",
            f"Unknown PostableCommand '{cfg.postable_command}'.",
        ) from exc
    uiapp.PostCommand(RevitCommandId.LookupPostableCommandId(pc))
    return {"queued": True, "command": matched or cfg.postable_command, "success": True}
