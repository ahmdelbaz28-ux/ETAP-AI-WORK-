"""cad_bim/transport/autocad_bridge.py — Stage 1 AutoCAD Named Pipe Bridge Client.

Concrete ``BaseDesktopBridge`` client communicating over ``\\\\.\\pipe\\ahmedetap_autocad``
with fail-closed Feature Flag guards, ACL enforcement, rate limiting, exponential
backoff reconnection, and 30s timeout protection.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

import structlog

from cad_bim.transport.base_bridge import BaseDesktopBridge
from cad_bim.transport.named_pipe_protocol import (
    AUTOCAD_PIPE_NAME,
    PipeCommandRequest,
    PipeCommandResponse,
    PipeErrorInfo,
    PipeProtocolError,
    PipeTargetSoftware,
    decode_pipe_message,
    encode_pipe_message,
)
from cad_bim.transport.pipe_utils import exchange_windows_pipe_sync, probe_windows_pipe
from cad_bim.transport.security import PipeCallerPrincipal

logger = structlog.get_logger("cad_bim.transport.autocad_bridge")

PipeTransportFn = Callable[[bytes, float], bytes]


class AutoCADBridge(BaseDesktopBridge):
    """Async Named Pipe bridge client for local AutoCAD automation."""

    target_software = PipeTargetSoftware.AUTOCAD
    feature_flag_key = "cad_desktop_bridge"
    command_feature_flag_key = "autocad_drawing"
    default_timeout_sec = 30.0

    def __init__(
        self,
        *,
        pipe_name: str = AUTOCAD_PIPE_NAME,
        transport_fn: Optional[PipeTransportFn] = None,
        connect_probe_fn: Optional[Callable[[str], None]] = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(pipe_name=pipe_name, **kwargs)
        self._transport_fn = transport_fn
        self._connect_probe_fn = connect_probe_fn

    def _probe_pipe_exists(self) -> None:
        if self._connect_probe_fn is not None:
            self._connect_probe_fn(self.pipe_name)
            return
        if self._transport_fn is not None:
            return
        probe_windows_pipe(self.pipe_name, wait_ms=1000)

    async def _open_connection(self) -> None:
        await asyncio.to_thread(self._probe_pipe_exists)

    async def _close_connection(self) -> None:
        return None

    def _exchange_pipe_sync(self, payload: bytes, timeout_sec: float) -> bytes:
        if self._transport_fn is not None:
            return self._transport_fn(payload, timeout_sec)
        return exchange_windows_pipe_sync(self.pipe_name, payload, timeout_sec)

    async def _dispatch_raw(self, request: PipeCommandRequest) -> PipeCommandResponse:
        timeout = min(request.timeout_sec or self.default_timeout_sec, 300.0)
        encoded = encode_pipe_message(request)
        raw_reply = await asyncio.to_thread(self._exchange_pipe_sync, encoded, timeout)
        if not raw_reply:
            return PipeCommandResponse(
                message_type="error",
                request_id=request.request_id,
                success=False,
                error=PipeErrorInfo(
                    code="EMPTY_PIPE_RESPONSE",
                    message="AutoCAD pipe closed without sending a response frame.",
                    retryable=True,
                ),
            )
        frame = decode_pipe_message(raw_reply)
        if not isinstance(frame, PipeCommandResponse):
            raise PipeProtocolError(
                f"Expected PipeCommandResponse, received '{getattr(frame, 'message_type', type(frame).__name__)}'."
            )
        return frame

    async def get_info(
        self,
        *,
        principal: Optional[PipeCallerPrincipal] = None,
        session_id: Optional[str] = None,
        timeout_sec: float = 30.0,
    ) -> PipeCommandResponse:
        """Execute Stage 1 ``get_info`` metadata check against AutoCAD."""
        req = PipeCommandRequest(
            target_software=PipeTargetSoftware.AUTOCAD,
            action="get_info",
            params={},
            session_id=session_id,
            timeout_sec=timeout_sec,
        )
        return await self.send_command(req, principal=principal)
