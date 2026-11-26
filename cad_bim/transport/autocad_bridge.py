"""cad_bim/transport/autocad_bridge.py — Stage 1 AutoCAD Named Pipe Bridge Client.

Concrete ``BaseDesktopBridge`` client communicating over ``\\\\.\\pipe\\ahmedetap_autocad``
with fail-closed Feature Flag guards, ACL enforcement, rate limiting, exponential
backoff reconnection, and 30s timeout protection.
"""

from __future__ import annotations

import asyncio
import platform
from typing import Any, Callable, Optional

import structlog

from cad_bim.transport.base_bridge import BaseDesktopBridge
from cad_bim.transport.named_pipe_protocol import (
    AUTOCAD_PIPE_NAME,
    MAX_PIPE_MESSAGE_BYTES,
    PipeCommandRequest,
    PipeCommandResponse,
    PipeErrorInfo,
    PipeProtocolError,
    PipeTargetSoftware,
    decode_pipe_message,
    encode_pipe_message,
)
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
        if platform.system() != "Windows":
            raise ConnectionError("Windows Named Pipes are unavailable on non-Windows hosts.")
        import pywintypes
        import win32api
        import win32file
        import win32pipe

        try:
            win32pipe.WaitNamedPipe(self.pipe_name, 1000)
            handle = win32file.CreateFile(
                self.pipe_name,
                win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                0,
                None,
                win32file.OPEN_EXISTING,
                0,
                None,
            )
            win32api.CloseHandle(handle)
        except pywintypes.error as exc:
            raise ConnectionError(f"AutoCAD Named Pipe '{self.pipe_name}' unreachable: {exc}") from exc

    async def _open_connection(self) -> None:
        await asyncio.to_thread(self._probe_pipe_exists)

    async def _close_connection(self) -> None:
        return None

    def _exchange_pipe_sync(self, payload: bytes, timeout_sec: float) -> bytes:
        if self._transport_fn is not None:
            return self._transport_fn(payload, timeout_sec)
        if platform.system() != "Windows":
            raise ConnectionError("Windows Named Pipes are unavailable on non-Windows hosts.")

        import pywintypes
        import win32api
        import win32file
        import win32pipe

        timeout_ms = max(250, int(timeout_sec * 1000))
        try:
            win32pipe.WaitNamedPipe(self.pipe_name, timeout_ms)
            handle = win32file.CreateFile(
                self.pipe_name,
                win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                0,
                None,
                win32file.OPEN_EXISTING,
                0,
                None,
            )
        except pywintypes.error as exc:
            raise ConnectionError(f"Failed opening AutoCAD pipe '{self.pipe_name}': {exc}") from exc

        try:
            win32file.WriteFile(handle, payload)
            chunks = bytearray()
            while True:
                hr, data = win32file.ReadFile(handle, 65536)
                del hr
                if not data:
                    break
                chunks.extend(data)
                if len(chunks) > MAX_PIPE_MESSAGE_BYTES:
                    raise PipeProtocolError(f"Response exceeded {MAX_PIPE_MESSAGE_BYTES} bytes.")
                if b"\n" in chunks:
                    return bytes(chunks[: chunks.find(b"\n") + 1])
            return bytes(chunks)
        finally:
            try:
                win32api.CloseHandle(handle)
            except Exception:
                pass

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
