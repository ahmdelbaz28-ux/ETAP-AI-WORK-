"""cad_bim/transport/pipe_utils.py — Shared Win32 Named Pipe Server Base & Exchange Helpers.

Provides DRY Win32 security attributes (current user, Builtin Administrators, LocalSystem),
``ImpersonateNamedPipeClient`` principal extraction, overlapped JSON-line reading/writing,
client synchronous exchange helper, and lifecycle server loop shared by AutoCAD & Revit bridges.
"""

from __future__ import annotations

import asyncio
import os
import platform
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional, Protocol

import structlog

from cad_bim.transport.named_pipe_protocol import (
    MAX_PIPE_MESSAGE_BYTES,
    PipeCommandRequest,
    PipeCommandResponse,
    PipeErrorInfo,
    PipeProtocolError,
    decode_pipe_message,
    encode_pipe_message,
)
from cad_bim.transport.security import (
    BUILTIN_ADMINISTRATORS_SID,
    LOCAL_SYSTEM_SID,
    PipeCallerPrincipal,
    PipeSecurityError,
    validate_pipe_acl,
)

logger = structlog.get_logger("cad_bim.transport.pipe_utils")

_PIPE_BUFFER_BYTES = 65536
_POLL_SLICE_MS = 100


class AsyncCommandDispatcher(Protocol):
    """Protocol implemented by both AutoCAD and Revit command dispatchers."""

    async def dispatch(self, request: PipeCommandRequest) -> PipeCommandResponse: ...


def build_windows_pipe_security_attributes() -> Any:
    """Create a Win32 SECURITY_ATTRIBUTES allowing only current user, Admins, and SYSTEM."""
    import ntsecuritycon
    import pywintypes
    import win32api
    import win32security

    sd = win32security.SECURITY_DESCRIPTOR()
    dacl = win32security.ACL()

    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(),
        win32security.TOKEN_QUERY,
    )
    try:
        current_user_sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        win32api.CloseHandle(token)

    admin_sid = win32security.ConvertStringSidToSid(BUILTIN_ADMINISTRATORS_SID)
    system_sid = win32security.ConvertStringSidToSid(LOCAL_SYSTEM_SID)
    access_mask = (
        ntsecuritycon.FILE_GENERIC_READ | ntsecuritycon.FILE_GENERIC_WRITE | ntsecuritycon.SYNCHRONIZE
    )

    for sid in (current_user_sid, admin_sid, system_sid):
        dacl.AddAccessAllowedAce(win32security.ACL_REVISION, access_mask, sid)

    sd.SetSecurityDescriptorDacl(1, dacl, 0)
    sa = pywintypes.SECURITY_ATTRIBUTES()
    sa.SECURITY_DESCRIPTOR = sd
    return sa


def extract_impersonated_principal(pipe_handle: Any) -> PipeCallerPrincipal:
    """Impersonate connected named-pipe client (after first read) to inspect real Windows SID."""
    import win32api
    import win32security

    win32security.ImpersonateNamedPipeClient(pipe_handle)
    try:
        username = str(win32api.GetUserName())
        token = win32security.OpenThreadToken(
            win32api.GetCurrentThread(),
            win32security.TOKEN_QUERY,
            True,
        )
        try:
            user_sid_obj = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
            user_sid = str(win32security.ConvertSidToStringSid(user_sid_obj))
            raw_groups = win32security.GetTokenInformation(token, win32security.TokenGroups)
            group_sids = [str(win32security.ConvertSidToStringSid(g[0])) for g in raw_groups]
            is_admin = bool(
                user_sid == BUILTIN_ADMINISTRATORS_SID or BUILTIN_ADMINISTRATORS_SID in group_sids
            )
            is_system = bool(user_sid == LOCAL_SYSTEM_SID or LOCAL_SYSTEM_SID in group_sids)
            return PipeCallerPrincipal(
                username=username,
                sid=user_sid,
                group_sids=group_sids,
                is_admin=is_admin,
                is_system=is_system,
                token_verified=True,
            )
        finally:
            win32api.CloseHandle(token)
    finally:
        win32security.RevertToSelf()


def read_pipe_line_overlapped(
    pipe_handle: Any,
    stop_event: threading.Event,
    timeout_sec: float,
) -> Optional[bytes]:
    """Read one newline-delimited frame from a Win32 Named Pipe with cancellation/timeout."""
    import pywintypes
    import win32api
    import win32event
    import win32file

    deadline = time.monotonic() + max(0.1, timeout_sec)
    chunks = bytearray()
    evt = win32event.CreateEvent(None, True, False, None)
    try:
        while not stop_event.is_set():
            overlapped = pywintypes.OVERLAPPED()
            overlapped.hEvent = evt
            win32event.ResetEvent(evt)
            try:
                hr, buf = win32file.ReadFile(pipe_handle, 4096, overlapped)
                if hr == 0:
                    data = bytes(buf)
                else:
                    while True:
                        if stop_event.is_set():
                            return None
                        remaining_ms = int(max(0.0, (deadline - time.monotonic()) * 1000.0))
                        if remaining_ms <= 0:
                            raise TimeoutError("Timed out reading from Named Pipe client.")
                        wait_res = win32event.WaitForSingleObject(
                            evt, min(_POLL_SLICE_MS, remaining_ms)
                        )
                        if wait_res == win32event.WAIT_OBJECT_0:
                            nbytes = win32file.GetOverlappedResult(pipe_handle, overlapped, False)
                            data = bytes(buf[:nbytes])
                            break
                        if wait_res != win32event.WAIT_TIMEOUT:
                            return None
            except pywintypes.error as exc:
                if exc.winerror in (109, 232, 233):
                    return bytes(chunks) if chunks else None
                raise

            if not data:
                return bytes(chunks) if chunks else None

            chunks.extend(data)
            if len(chunks) > MAX_PIPE_MESSAGE_BYTES:
                raise PipeProtocolError(f"Pipe message exceeded {MAX_PIPE_MESSAGE_BYTES} bytes.")
            newline_idx = chunks.find(b"\n")
            if newline_idx != -1:
                return bytes(chunks[: newline_idx + 1])
        return None
    finally:
        win32api.CloseHandle(evt)


def _open_windows_pipe_with_retry(pipe_name: str, *, wait_ms: int = 1000) -> Any:
    """Open a Windows Named Pipe handle, tolerating brief server recycle windows."""
    if platform.system() != "Windows":
        raise ConnectionError("Windows Named Pipes are unavailable on non-Windows hosts.")
    import pywintypes
    import win32file
    import win32pipe

    deadline = time.monotonic() + max(0.5, min(wait_ms / 1000.0, 5.0))
    while True:
        remaining_ms = max(50, min(200, int((deadline - time.monotonic()) * 1000.0)))
        try:
            win32pipe.WaitNamedPipe(pipe_name, remaining_ms)
            return win32file.CreateFile(
                pipe_name,
                win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                0,
                None,
                win32file.OPEN_EXISTING,
                0,
                None,
            )
        except pywintypes.error as exc:
            # 2=ERROR_FILE_NOT_FOUND, 231=ERROR_PIPE_BUSY, 121=ERROR_SEM_TIMEOUT
            if exc.winerror in (2, 121, 231) and time.monotonic() < deadline:
                time.sleep(0.005)
                continue
            raise


def probe_windows_pipe(pipe_name: str, *, wait_ms: int = 1000) -> None:
    """Verify a Windows Named Pipe is currently accepting connections."""
    import win32api

    try:
        handle = _open_windows_pipe_with_retry(pipe_name, wait_ms=wait_ms)
        win32api.CloseHandle(handle)
    except Exception as exc:
        if isinstance(exc, ConnectionError):
            raise
        raise ConnectionError(f"Named Pipe '{pipe_name}' unreachable: {exc}") from exc


def exchange_windows_pipe_sync(pipe_name: str, payload: bytes, timeout_sec: float) -> bytes:
    """Send newline-delimited bytes to a Windows Named Pipe and read one newline-delimited reply."""
    import win32api
    import win32file

    timeout_ms = max(250, int(timeout_sec * 1000))
    try:
        handle = _open_windows_pipe_with_retry(pipe_name, wait_ms=timeout_ms)
    except Exception as exc:
        if isinstance(exc, ConnectionError):
            raise
        raise ConnectionError(f"Failed opening pipe '{pipe_name}': {exc}") from exc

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


class BaseNamedPipeServer:
    """Reusable fail-closed Windows Named Pipe server framing JSON-line CAD/BIM requests."""

    server_name: str = "BaseNamedPipeServer"

    def __init__(
        self,
        *,
        pipe_name: str,
        dispatcher: AsyncCommandDispatcher,
        require_admin_acl: bool = True,
        allowed_sids: Optional[frozenset[str]] = None,
        base_backoff_sec: float = 0.25,
        max_backoff_sec: float = 10.0,
        command_timeout_sec: float = 30.0,
        principal_extractor: Optional[Callable[[Any], PipeCallerPrincipal]] = None,
        seed: int = 42,
    ) -> None:
        self.pipe_name = pipe_name
        self.dispatcher = dispatcher
        self._require_admin_acl = require_admin_acl
        self._allowed_sids = allowed_sids
        self._base_backoff_sec = base_backoff_sec
        self._max_backoff_sec = max_backoff_sec
        self._command_timeout_sec = command_timeout_sec
        self._principal_extractor = principal_extractor or extract_impersonated_principal
        self._rng = random.Random(seed)

        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._last_error: Optional[str] = None
        self._startup_lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        """Return whether the Named Pipe listener loop is active."""
        return self._running and not self._stop_event.is_set()

    @property
    def last_error(self) -> Optional[str]:
        """Return the last recorded server error string, if any."""
        return self._last_error

    def _compute_backoff(self, attempt: int) -> float:
        exp = min(self._max_backoff_sec, self._base_backoff_sec * (2 ** min(attempt, 6)))
        jitter = self._rng.uniform(0.0, min(0.25, exp * 0.25))
        return round(exp + jitter, 4)

    def start_background(self, *, wait_ready_timeout: float = 5.0) -> None:
        """Start the Named Pipe server in a background daemon thread and wait until listening."""
        if platform.system() != "Windows":
            raise RuntimeError(f"{self.server_name} requires Windows Named Pipes.")
        with self._startup_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._ready_event.clear()
            self._last_error = None
            self._running = True
            self._thread = threading.Thread(
                target=self._serve_loop,
                name=self.server_name,
                daemon=True,
            )
            self._thread.start()

        if not self._ready_event.wait(timeout=wait_ready_timeout):
            self.stop()
            raise TimeoutError(
                f"{self.server_name} failed to bind '{self.pipe_name}' within {wait_ready_timeout}s: {self._last_error}"
            )
        if not self._running and self._last_error:
            raise RuntimeError(self._last_error)

    def stop(self, *, join_timeout: float = 3.0) -> None:
        """Signal the server loop to exit cleanly and join the listener thread."""
        self._running = False
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=join_timeout)
        self._thread = None
        logger.info("named_pipe_server_stopped", server=self.server_name, pipe_name=self.pipe_name)

    async def handle_raw_line_async(
        self,
        raw_line: str | bytes,
        *,
        principal: Optional[PipeCallerPrincipal] = None,
    ) -> bytes:
        """Async request handler validating ACL, frame schema, and dispatcher timeout."""
        req_id = "unknown"
        try:
            validate_pipe_acl(
                principal,
                allowed_sids=self._allowed_sids,
                require_admin=self._require_admin_acl,
            )
            frame = decode_pipe_message(raw_line)
            if not isinstance(frame, PipeCommandRequest):
                raise PipeProtocolError(
                    f"Expected command request frame, received '{getattr(frame, 'message_type', type(frame).__name__)}'."
                )
            req_id = frame.request_id
            timeout = min(frame.timeout_sec or self._command_timeout_sec, 300.0)
            resp = await asyncio.wait_for(self.dispatcher.dispatch(frame), timeout=timeout)
            return encode_pipe_message(resp)
        except TimeoutError:
            return encode_pipe_message(
                PipeCommandResponse(
                    message_type="error",
                    request_id=req_id,
                    success=False,
                    error=PipeErrorInfo(
                        code="BRIDGE_TIMEOUT",
                        message=f"Server timed out executing request '{req_id}'.",
                        retryable=True,
                    ),
                )
            )
        except PipeSecurityError as exc:
            return encode_pipe_message(
                PipeCommandResponse(
                    message_type="error",
                    request_id=req_id,
                    success=False,
                    error=PipeErrorInfo(code=exc.code, message=exc.message, retryable=False),
                )
            )
        except PipeProtocolError as exc:
            return encode_pipe_message(
                PipeCommandResponse(
                    message_type="error",
                    request_id=req_id,
                    success=False,
                    error=PipeErrorInfo(code="PROTOCOL_ERROR", message=str(exc), retryable=False),
                )
            )
        except Exception as exc:
            logger.exception(
                "named_pipe_server_unhandled_error",
                server=self.server_name,
                error=str(exc),
            )
            return encode_pipe_message(
                PipeCommandResponse(
                    message_type="error",
                    request_id=req_id,
                    success=False,
                    error=PipeErrorInfo(code="INTERNAL_SERVER_ERROR", message=str(exc), retryable=False),
                )
            )

    def handle_raw_line(
        self,
        raw_line: str | bytes,
        *,
        principal: Optional[PipeCallerPrincipal] = None,
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> bytes:
        """Validate ACL + protocol frame, execute dispatcher, and encode response line."""
        coro = self.handle_raw_line_async(raw_line, principal=principal)
        if loop is not None:
            return loop.run_until_complete(coro)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()

    def _serve_loop(self) -> None:
        import pywintypes
        import win32api
        import win32event
        import win32file
        import win32pipe

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        attempt = 0
        try:
            sa = build_windows_pipe_security_attributes()
            logger.info(
                "named_pipe_server_starting",
                server=self.server_name,
                pipe_name=self.pipe_name,
                pid=os.getpid(),
            )
            while not self._stop_event.is_set():
                pipe_handle = None
                evt = None
                try:
                    pipe_handle = win32pipe.CreateNamedPipe(
                        self.pipe_name,
                        win32pipe.PIPE_ACCESS_DUPLEX | win32file.FILE_FLAG_OVERLAPPED,
                        win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | win32pipe.PIPE_WAIT,
                        win32pipe.PIPE_UNLIMITED_INSTANCES,
                        _PIPE_BUFFER_BYTES,
                        _PIPE_BUFFER_BYTES,
                        0,
                        sa,
                    )
                    self._ready_event.set()
                    evt = win32event.CreateEvent(None, True, False, None)
                    overlapped = pywintypes.OVERLAPPED()
                    overlapped.hEvent = evt
                    try:
                        rc = win32pipe.ConnectNamedPipe(pipe_handle, overlapped)
                        connected = rc == 0
                    except pywintypes.error as exc:
                        if exc.winerror == 535:
                            connected = True
                        elif exc.winerror == 997:
                            connected = False
                        else:
                            raise

                    while not connected and not self._stop_event.is_set():
                        wait_res = win32event.WaitForSingleObject(evt, _POLL_SLICE_MS)
                        if wait_res == win32event.WAIT_OBJECT_0:
                            win32file.GetOverlappedResult(pipe_handle, overlapped, False)
                            connected = True

                    if self._stop_event.is_set():
                        break

                    attempt = 0
                    self._handle_connected_pipe(pipe_handle, loop=loop)
                except Exception as exc:
                    if self._stop_event.is_set():
                        break
                    attempt += 1
                    self._last_error = str(exc)
                    delay = self._compute_backoff(attempt)
                    logger.warning(
                        "named_pipe_server_accept_retry",
                        server=self.server_name,
                        pipe_name=self.pipe_name,
                        attempt=attempt,
                        delay_sec=delay,
                        error=str(exc),
                    )
                    self._ready_event.set()
                    self._stop_event.wait(delay)
                finally:
                    if evt is not None:
                        try:
                            win32api.CloseHandle(evt)
                        except Exception:
                            pass
                    if pipe_handle is not None:
                        try:
                            win32pipe.DisconnectNamedPipe(pipe_handle)
                        except Exception:
                            pass
                        try:
                            win32api.CloseHandle(pipe_handle)
                        except Exception:
                            pass
        finally:
            self._running = False
            self._ready_event.set()
            loop.close()

    def _handle_connected_pipe(self, pipe_handle: Any, *, loop: asyncio.AbstractEventLoop) -> None:
        import win32file

        principal: Optional[PipeCallerPrincipal] = None
        while not self._stop_event.is_set():
            raw_line = read_pipe_line_overlapped(
                pipe_handle, self._stop_event, timeout_sec=self._command_timeout_sec
            )
            if not raw_line:
                break
            if principal is None:
                try:
                    principal = self._principal_extractor(pipe_handle)
                except Exception as exc:
                    logger.warning("named_pipe_impersonation_failed", error=str(exc))
                    principal = None
            response_bytes = self.handle_raw_line(raw_line, principal=principal, loop=loop)
            win32file.WriteFile(pipe_handle, response_bytes)
