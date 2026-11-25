"""cad_bim/autocad/command_dispatcher.py — Validated AutoCAD Command Dispatcher.

Validates incoming pipe commands against ``command_registry.py``, enforces
serialized asyncio.Lock execution in place of C# ``doc.LockDocument()``, and
dispatches to Stage 1+ AutoCAD handlers with structured error mapping.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Optional

import structlog

from cad_bim.autocad.acad_api import AcadApi, AcadApiError
from cad_bim.contracts.command_registry import CommandContractError, validate_command_dispatch
from cad_bim.transport.named_pipe_protocol import (
    PipeCommandRequest,
    PipeCommandResponse,
    PipeErrorInfo,
    PipeTargetSoftware,
)
from cad_bim.transport.screen_capture import ScreenCapture, ScreenCaptureError

logger = structlog.get_logger("cad_bim.autocad.command_dispatcher")

CommandHandlerFn = Callable[[PipeCommandRequest], dict[str, Any]]


class AutoCADCommandDispatcher:
    """Dispatches contract-validated AutoCAD commands to ``AcadApi``."""

    def __init__(
        self,
        acad_api: Optional[AcadApi] = None,
        *,
        screen_capture: type[ScreenCapture] = ScreenCapture,
    ) -> None:
        self._acad = acad_api or AcadApi()
        self._screen_capture = screen_capture
        self._lock = asyncio.Lock()
        self._handlers: dict[str, CommandHandlerFn] = {
            "get_info": self._handle_get_info,
            "capture_screen": self._handle_capture_screen,
        }

    def register_handler(self, action: str, handler: CommandHandlerFn) -> None:
        """Register or extend an AutoCAD command handler dynamically across stages."""
        self._handlers[action] = handler

    @property
    def supported_actions(self) -> tuple[str, ...]:
        """Return currently bound AutoCAD actions."""
        return tuple(sorted(self._handlers.keys()))

    def _handle_get_info(self, request: PipeCommandRequest) -> dict[str, Any]:
        del request
        return self._acad.get_info()

    def _handle_capture_screen(self, request: PipeCommandRequest) -> dict[str, Any]:
        hwnd = request.params.get("hwnd")
        if hwnd is None:
            try:
                hwnd = self._acad.get_main_window_hwnd()
            except AcadApiError:
                hwnd = None
        image_base64 = self._screen_capture.capture_window(hwnd=hwnd)
        return {"image_base64": image_base64, "format": "png", "hwnd": hwnd}

    async def dispatch(self, request: PipeCommandRequest) -> PipeCommandResponse:
        """Validate command contract and execute serialized AutoCAD operation."""
        started = time.perf_counter()
        try:
            spec = validate_command_dispatch(
                request.action,
                target_software=PipeTargetSoftware.AUTOCAD.value,
                approved=request.approved,
                undo_group_active=request.undo_group_active,
                file_path=request.file_path,
                project_root=request.project_root,
            )
        except CommandContractError as exc:
            logger.warning("autocad_dispatch_contract_denied", action=request.action, error=str(exc))
            return PipeCommandResponse(
                message_type="error",
                request_id=request.request_id,
                success=False,
                error=PipeErrorInfo(
                    code="COMMAND_CONTRACT_VIOLATION",
                    message=str(exc),
                    retryable=False,
                ),
            )

        handler = self._handlers.get(request.action)
        if handler is None or not spec.get("implemented", False):
            logger.warning("autocad_dispatch_not_implemented", action=request.action)
            return PipeCommandResponse(
                message_type="error",
                request_id=request.request_id,
                success=False,
                error=PipeErrorInfo(
                    code="NOT_IMPLEMENTED",
                    message=f"AutoCAD action '{request.action}' is not yet implemented.",
                    retryable=False,
                ),
            )

        async with self._lock:
            try:
                data = await asyncio.to_thread(handler, request)
                elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                logger.info(
                    "autocad_dispatch_succeeded",
                    action=request.action,
                    request_id=request.request_id,
                    duration_ms=elapsed_ms,
                )
                return PipeCommandResponse(
                    message_type="response",
                    request_id=request.request_id,
                    success=True,
                    data=data,
                    duration_ms=elapsed_ms,
                )
            except (AcadApiError, ScreenCaptureError) as exc:
                code = getattr(exc, "code", "CAPTURE_FAILED")
                elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                logger.error(
                    "autocad_dispatch_domain_error",
                    action=request.action,
                    code=code,
                    error=str(exc),
                )
                return PipeCommandResponse(
                    message_type="error",
                    request_id=request.request_id,
                    success=False,
                    error=PipeErrorInfo(code=code, message=str(exc), retryable=False),
                    duration_ms=elapsed_ms,
                )
            except Exception as exc:
                elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                logger.exception("autocad_dispatch_unexpected_error", action=request.action, error=str(exc))
                return PipeCommandResponse(
                    message_type="error",
                    request_id=request.request_id,
                    success=False,
                    error=PipeErrorInfo(
                        code="AUTOCAD_EXECUTION_ERROR",
                        message=str(exc),
                        retryable=False,
                    ),
                    duration_ms=elapsed_ms,
                )
