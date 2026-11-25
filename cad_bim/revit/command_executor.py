"""cad_bim/revit/command_executor.py — Registry-Validated Async Revit Command Executor.

Validates incoming pipe commands against ``command_registry.py`` and routes
execution safely onto the Revit Main Thread via ``RevitExternalEventHandler``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional

import structlog

from cad_bim.contracts.command_registry import CommandContractError, validate_command_dispatch
from cad_bim.revit.external_event_handler import RevitExternalEventHandler
from cad_bim.transport.named_pipe_protocol import (
    PipeCommandRequest,
    PipeCommandResponse,
    PipeErrorInfo,
    PipeTargetSoftware,
)
from cad_bim.transport.screen_capture import ScreenCapture, ScreenCaptureError

logger = structlog.get_logger("cad_bim.revit.command_executor")


class RevitCommandExecutor:
    """Validates and executes Revit commands over ``RevitExternalEventHandler``."""

    def __init__(
        self,
        event_handler: Optional[RevitExternalEventHandler] = None,
        *,
        screen_capture: type[ScreenCapture] = ScreenCapture,
    ) -> None:
        self._event_handler = event_handler or RevitExternalEventHandler()
        self._screen_capture = screen_capture
        self._lock = asyncio.Lock()

    @property
    def event_handler(self) -> RevitExternalEventHandler:
        return self._event_handler

    async def dispatch(self, request: PipeCommandRequest) -> PipeCommandResponse:
        """Validate registry contract and dispatch command onto Revit Main Thread."""
        started = time.perf_counter()
        try:
            spec = validate_command_dispatch(
                request.action,
                target_software=PipeTargetSoftware.REVIT.value,
                approved=request.approved,
                undo_group_active=request.undo_group_active,
                file_path=request.file_path,
                project_root=request.project_root,
            )
        except CommandContractError as exc:
            logger.warning("revit_dispatch_contract_denied", action=request.action, error=str(exc))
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

        if request.action == "capture_screen":
            try:
                hwnd = request.params.get("hwnd")
                img_b64 = await asyncio.to_thread(self._screen_capture.capture_window, hwnd=hwnd)
                return PipeCommandResponse(
                    message_type="response",
                    request_id=request.request_id,
                    success=True,
                    data={"image_base64": img_b64, "format": "png", "hwnd": hwnd},
                    duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
                )
            except ScreenCaptureError as exc:
                return PipeCommandResponse(
                    message_type="error",
                    request_id=request.request_id,
                    success=False,
                    error=PipeErrorInfo(code="CAPTURE_FAILED", message=str(exc), retryable=False),
                )

        if not spec.get("implemented", False) or request.action not in self._event_handler.supported_actions:
            return PipeCommandResponse(
                message_type="error",
                request_id=request.request_id,
                success=False,
                error=PipeErrorInfo(
                    code="NOT_IMPLEMENTED",
                    message=f"Revit action '{request.action}' is not yet implemented.",
                    retryable=False,
                ),
            )

        timeout = min(request.timeout_sec or 30.0, 300.0)
        async with self._lock:
            item = await asyncio.to_thread(
                self._event_handler.enqueue_and_wait,
                request.action,
                request.params,
                command_id=request.request_id,
                timeout_sec=timeout,
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            if item.success:
                return PipeCommandResponse(
                    message_type="response",
                    request_id=request.request_id,
                    success=True,
                    data=item.data,
                    duration_ms=elapsed_ms,
                )
            return PipeCommandResponse(
                message_type="error",
                request_id=request.request_id,
                success=False,
                error=PipeErrorInfo(
                    code=item.error_code or "REVIT_EXECUTION_ERROR",
                    message=item.error_message or "Revit execution failed.",
                    retryable=(item.error_code == "BRIDGE_TIMEOUT"),
                ),
                duration_ms=elapsed_ms,
            )
