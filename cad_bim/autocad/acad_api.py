"""cad_bim/autocad/acad_api.py — Windows COM Wrapper for AutoCAD Application.

Provides STA/thread-safe COM attachment and document metadata queries on Windows
while allowing deterministic mock injection in cross-platform CI tests.
"""

from __future__ import annotations

import platform
import threading
import time
from typing import Any, Optional

import structlog

logger = structlog.get_logger("cad_bim.autocad.acad_api")

_INSUNITS_MAP: dict[int, str] = {
    0: "Unitless",
    1: "Inches",
    2: "Feet",
    3: "Miles",
    4: "Millimeters",
    5: "Centimeters",
    6: "Meters",
    7: "Kilometers",
}


class AcadApiError(RuntimeError):
    """Structured error raised by the AutoCAD COM wrapper."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class AcadApi:
    """Wrapper around AutoCAD COM Automation (``AutoCAD.Application``)."""

    def __init__(
        self,
        *,
        prog_id: str = "AutoCAD.Application",
        app_instance: Optional[Any] = None,
        allow_launch: bool = False,
        visible_on_launch: bool = False,
    ) -> None:
        self._prog_id = prog_id
        self._injected_app: Optional[Any] = app_instance
        self._allow_launch = allow_launch
        self._visible_on_launch = visible_on_launch
        self._launched_by_self = False
        self._thread_local = threading.local()

    @property
    def is_connected(self) -> bool:
        """Return whether an AutoCAD application handle is currently bound."""
        return self._injected_app is not None or getattr(self._thread_local, "app", None) is not None

    @property
    def launched_by_self(self) -> bool:
        """Return True if this instance spawned the AutoCAD process via COM Dispatch."""
        return self._launched_by_self

    def _get_app(self) -> Any:
        if self._injected_app is not None:
            return self._injected_app
        app = getattr(self._thread_local, "app", None)
        if app is None:
            app = self.connect()
        return app

    def connect(self) -> Any:
        """Attach to a running AutoCAD instance via COM on the calling thread."""
        if self._injected_app is not None:
            return self._injected_app
        existing = getattr(self._thread_local, "app", None)
        if existing is not None:
            return existing
        if platform.system() != "Windows":
            raise AcadApiError("UNSUPPORTED_PLATFORM", "AutoCAD COM requires Windows.")
        try:
            import pythoncom
            import win32com.client
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise AcadApiError("COM_UNAVAILABLE", "pywin32 is required for AutoCAD COM.") from exc

        pythoncom.CoInitialize()
        self._thread_local.com_initialized = True
        try:
            try:
                app = win32com.client.GetActiveObject(self._prog_id)
                self._thread_local.app = app
                logger.info("acad_com_attached", prog_id=self._prog_id, thread_id=threading.get_ident())
                return app
            except Exception as get_exc:
                if not self._allow_launch:
                    raise AcadApiError(
                        "AUTOCAD_NOT_RUNNING",
                        f"No running '{self._prog_id}' COM instance found: {get_exc}",
                    ) from get_exc
                app = win32com.client.Dispatch(self._prog_id)
                try:
                    app.Visible = self._visible_on_launch
                except Exception:
                    pass
                self._launched_by_self = True
                self._thread_local.app = app
                logger.info(
                    "acad_com_dispatched",
                    prog_id=self._prog_id,
                    visible=self._visible_on_launch,
                    thread_id=threading.get_ident(),
                )
                return app
        except AcadApiError:
            self._cleanup_com_thread()
            raise
        except Exception as exc:
            self._cleanup_com_thread()
            raise AcadApiError("COM_CALL_FAILED", f"Failed to bind AutoCAD COM: {exc}") from exc

    def _cleanup_com_thread(self) -> None:
        if getattr(self._thread_local, "com_initialized", False):
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass
            self._thread_local.com_initialized = False

    def disconnect(self, *, quit_if_launched: bool = False) -> None:
        """Release COM references cleanly; optionally quit if spawned by this wrapper."""
        app = getattr(self._thread_local, "app", None)
        if quit_if_launched and self._launched_by_self and app is not None:
            try:
                app.Quit()
            except Exception:
                pass
            self._launched_by_self = False
        self._thread_local.app = None
        self._cleanup_com_thread()
        logger.info("acad_com_disconnected")

    def get_active_document(self, *, wait_ready_sec: float = 15.0) -> Any:
        """Return the active AutoCAD document, waiting briefly if COM is still initializing."""
        app = self._get_app()
        if self._injected_app is not None:
            doc = getattr(app, "ActiveDocument", None)
            if doc is None:
                raise AcadApiError("NO_ACTIVE_DOCUMENT", "AutoCAD has no active document.")
            return doc

        deadline = time.monotonic() + max(0.5, wait_ready_sec)
        last_exc: Exception | None = None
        while time.monotonic() < deadline:
            try:
                doc = getattr(app, "ActiveDocument", None)
                if doc is not None:
                    return doc
            except Exception as exc:
                last_exc = exc
            time.sleep(0.5)
        raise AcadApiError(
            "NO_ACTIVE_DOCUMENT",
            f"AutoCAD has no active document after {wait_ready_sec}s: {last_exc}",
        )

    def get_main_window_hwnd(self) -> int:
        """Return the HWND of the AutoCAD application main window."""
        app = self._get_app()
        try:
            hwnd = int(getattr(app, "HWND", 0) or 0)
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed querying AutoCAD HWND: {exc}") from exc
        if hwnd <= 0:
            raise AcadApiError("WINDOW_UNAVAILABLE", "AutoCAD main window HWND is unavailable.")
        return hwnd

    def get_info(self) -> dict[str, Any]:
        """Query active AutoCAD document metadata matching BAZspark GetInfo contract."""
        app = self._get_app()
        doc = self.get_active_document()
        try:
            name = str(getattr(doc, "Name", ""))
            full_name = str(getattr(doc, "FullName", "") or name)
            app_name = str(getattr(app, "Name", "AutoCAD"))
            app_version = str(getattr(app, "Version", "unknown"))

            measurement_val = None
            insunits_val = None
            try:
                measurement_val = int(doc.GetVariable("MEASUREMENT"))
            except Exception:
                measurement_val = None
            try:
                insunits_val = int(doc.GetVariable("INSUNITS"))
            except Exception:
                insunits_val = None

            measurement = (
                "Imperial" if measurement_val == 0 else "Metric" if measurement_val == 1 else "Unknown"
            )
            insunits = _INSUNITS_MAP.get(insunits_val, str(insunits_val)) if insunits_val is not None else "Unknown"
            return {
                "filename": name,
                "database": full_name,
                "measurement": measurement,
                "insunits": insunits,
                "application": app_name,
                "version": app_version,
            }
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed executing get_info on AutoCAD COM: {exc}") from exc
