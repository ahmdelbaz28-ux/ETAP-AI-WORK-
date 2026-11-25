"""cad_bim/revit/external_event_handler.py — Python Main-Thread ExternalEvent Queue Dispatcher.

Mirrors Revit's ``IExternalEventHandler`` + ``ConcurrentQueue`` architecture:
background Named Pipe threads enqueue commands without calling Revit API directly,
signal the UI host / ExternalEvent, and wait for ``Execute(uiApp)`` on the Main Thread.
"""

from __future__ import annotations

import queue
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import structlog

from cad_bim.revit.commands import (
    execute_close_document,
    execute_create_beam,
    execute_create_column,
    execute_create_conduit_run,
    execute_create_floor,
    execute_create_grid,
    execute_create_level,
    execute_create_sheet,
    execute_create_wall,
    execute_delete_entity,
    execute_export_dwg,
    execute_export_ifc,
    execute_export_pdf,
    execute_get_info,
    execute_get_parameter,
    execute_get_selection,
    execute_list_elements,
    execute_list_grids,
    execute_list_levels,
    execute_list_views,
    execute_open_document,
    execute_place_family_instance,
    execute_place_family_instance_hosted,
    execute_plot_pdf,
    execute_post_command,
    execute_save,
    execute_save_as,
    execute_select_elements,
    execute_set_parameter,
    execute_undo_group,
    execute_zoom_to_fit,
)
from cad_bim.revit.revit_api import RevitApi, RevitApiError

logger = structlog.get_logger("cad_bim.revit.external_event_handler")

RevitHandlerFn = Callable[[RevitApi, dict[str, Any]], dict[str, Any]]


@dataclass
class RevitCommandQueueItem:
    """Thread-safe work item dispatched from background pipe thread to Revit Main Thread."""

    action: str
    params: dict[str, Any] = field(default_factory=dict)
    command_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    mutating: bool = False
    transaction_name: Optional[str] = None
    done: threading.Event = field(default_factory=threading.Event)
    success: bool = False
    data: dict[str, Any] = field(default_factory=dict)
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    executed_thread_id: Optional[int] = None


class RevitExternalEventHandler:
    """Thread-safe queue draining Revit commands strictly on Revit's Main UI Thread."""

    def __init__(
        self,
        revit_api: Optional[RevitApi] = None,
        *,
        external_event: Optional[Any] = None,
    ) -> None:
        self._revit = revit_api or RevitApi()
        self._external_event = external_event
        self._queue: queue.Queue[RevitCommandQueueItem] = queue.Queue()
        self._handlers: dict[str, tuple[RevitHandlerFn, bool]] = {
            "get_info": (execute_get_info, False),
            "list_elements": (execute_list_elements, False),
            "list_levels": (execute_list_levels, False),
            "list_views": (execute_list_views, False),
            "list_grids": (execute_list_grids, False),
            "create_conduit_run": (execute_create_conduit_run, True),
            "place_family_instance": (execute_place_family_instance, True),
            "place_family_instance_hosted": (execute_place_family_instance_hosted, True),
            "create_level": (execute_create_level, True),
            "create_grid": (execute_create_grid, True),
            # Priority 2 Advanced BIM Commands (Stage 6)
            "create_wall": (execute_create_wall, True),
            "create_floor": (execute_create_floor, True),
            "create_column": (execute_create_column, True),
            "create_beam": (execute_create_beam, True),
            "create_sheet": (execute_create_sheet, True),
            "export_dwg": (execute_export_dwg, True),
            "export_pdf": (execute_export_pdf, False),
            "plot_pdf": (execute_plot_pdf, False),
            "export_ifc": (execute_export_ifc, True),
            "get_parameter": (execute_get_parameter, False),
            "set_parameter": (execute_set_parameter, True),
            "select_elements": (execute_select_elements, False),
            "get_selection": (execute_get_selection, False),
            "zoom_to_fit": (execute_zoom_to_fit, False),
            "delete_entity": (execute_delete_entity, True),
            "open_document": (execute_open_document, False),
            "close_document": (execute_close_document, False),
            "save": (execute_save, False),
            "save_as": (execute_save_as, False),
            "post_command": (execute_post_command, False),
            "undo_group": (
                lambda revit, p: execute_undo_group(revit, p, handlers_lookup=self._handlers),
                False,
            ),
        }

    @property
    def revit(self) -> RevitApi:
        return self._revit

    @property
    def is_registered(self) -> bool:
        """Return whether an external UI event handle or inline main-thread pump is registered."""
        return self._external_event is not None

    def register_external_event(self, external_event: Any) -> None:
        """Bind a C#/Revit ``ExternalEvent`` object whose ``Raise()`` wakes the main thread."""
        self._external_event = external_event
        logger.info("revit_external_event_registered", event_type=type(external_event).__name__)

    def register_handler(self, action: str, handler: RevitHandlerFn, *, mutating: bool = True) -> None:
        """Register a Revit command handler along with whether it requires a Transaction."""
        self._handlers[action] = (handler, mutating)

    @property
    def supported_actions(self) -> tuple[str, ...]:
        """Return currently bound Revit command actions."""
        return tuple(sorted(self._handlers.keys()))

    def enqueue(
        self,
        action: str,
        params: Optional[dict[str, Any]] = None,
        *,
        command_id: Optional[str] = None,
        mutating: Optional[bool] = None,
    ) -> RevitCommandQueueItem:
        """Enqueue a command from any background thread and raise the ExternalEvent."""
        entry = self._handlers.get(action)
        is_mutating = mutating if mutating is not None else (entry[1] if entry else False)
        item = RevitCommandQueueItem(
            action=action,
            params=dict(params or {}),
            command_id=command_id or str(uuid.uuid4()),
            mutating=is_mutating,
            transaction_name=f"AhmedETAP:{action}",
        )
        self._queue.put(item)
        if self._external_event is not None and hasattr(self._external_event, "Raise"):
            self._external_event.Raise()
        return item

    def enqueue_and_wait(
        self,
        action: str,
        params: Optional[dict[str, Any]] = None,
        *,
        command_id: Optional[str] = None,
        timeout_sec: float = 30.0,
    ) -> RevitCommandQueueItem:
        """Enqueue command and block calling thread until Main Thread finishes or times out."""
        item = self.enqueue(action, params, command_id=command_id)
        if not item.done.wait(timeout=max(0.01, timeout_sec)):
            item.success = False
            item.error_code = "BRIDGE_TIMEOUT"
            item.error_message = (
                f"Revit ExternalEventHandler timed out after {timeout_sec}s on '{action}'."
            )
            logger.error("revit_external_event_timeout", action=action, timeout_sec=timeout_sec)
        return item

    def execute_pending(self, uiapp: Optional[Any] = None) -> int:
        """Execute all queued items on the calling (Main) thread with Transaction rollback safety."""
        if uiapp is not None:
            self._revit.bind_uiapp(uiapp, pin_current_thread=True)
        else:
            self._revit.pin_main_thread()

        processed = 0
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break

            processed += 1
            item.executed_thread_id = threading.get_ident()
            entry = self._handlers.get(item.action)
            if entry is None:
                item.success = False
                item.error_code = "NOT_IMPLEMENTED"
                item.error_message = f"Revit action '{item.action}' has no registered handler."
                item.done.set()
                continue

            handler_fn, mutating = entry
            try:
                if mutating:
                    with self._revit.transaction(item.transaction_name or f"AhmedETAP:{item.action}"):
                        item.data = handler_fn(self._revit, item.params)
                else:
                    item.data = handler_fn(self._revit, item.params)
                item.success = True
            except RevitApiError as exc:
                item.success = False
                item.error_code = exc.code
                item.error_message = exc.message
                logger.error("revit_handler_domain_error", action=item.action, code=exc.code, error=str(exc))
            except Exception as exc:
                item.success = False
                item.error_code = "REVIT_EXECUTION_ERROR"
                item.error_message = str(exc)
                logger.exception("revit_handler_unexpected_error", action=item.action, error=str(exc))
            finally:
                item.done.set()
        return processed
