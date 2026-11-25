"""cad_bim/revit/revit_api.py — Thread-Safe Revit API Wrapper with Transaction Rollback & clr Interop.

Supports native Revit runtime attachment via ``pythonnet`` (``clr.AddReference("RevitAPI")``)
or injected ``UIApplication`` / document instances for deterministic verification.
Strictly enforces Revit Main-Thread affinity and Transaction RollBack on failure.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Iterator, Optional

import structlog

logger = structlog.get_logger("cad_bim.revit.revit_api")


class RevitApiError(RuntimeError):
    """Structured error raised by the Revit API wrapper."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class RevitApi:
    """Wrapper around Autodesk Revit ``UIApplication`` enforcing Main-Thread and Transaction safety."""

    def __init__(
        self,
        *,
        uiapp: Optional[Any] = None,
        main_thread_id: Optional[int] = None,
        require_main_thread: bool = True,
    ) -> None:
        self._uiapp: Optional[Any] = uiapp
        self._main_thread_id: Optional[int] = main_thread_id
        self._require_main_thread = require_main_thread
        self._clr_loaded = False

    @property
    def main_thread_id(self) -> Optional[int]:
        """Return designated Revit Main UI thread ID (if pinned)."""
        return self._main_thread_id

    def pin_main_thread(self, thread_id: Optional[int] = None) -> int:
        """Bind execution affinity to the current or explicit Revit UI thread."""
        self._main_thread_id = thread_id if thread_id is not None else threading.get_ident()
        return self._main_thread_id

    def assert_main_thread(self) -> None:
        """Fail closed if called off Revit's Main UI thread."""
        if not self._require_main_thread or self._main_thread_id is None:
            return
        current = threading.get_ident()
        if current != self._main_thread_id:
            raise RevitApiError(
                "MAIN_THREAD_REQUIRED",
                f"Revit API called on background thread {current}; main thread {self._main_thread_id} is required.",
            )

    def ensure_clr_loaded(self) -> bool:
        """Attempt loading RevitAPI / RevitAPIUI assemblies via pythonnet when inside Revit."""
        if self._clr_loaded:
            return True
        if self._uiapp is not None:
            return False
        try:
            import clr  # type: ignore[import-not-found]

            clr.AddReference("RevitAPI")
            clr.AddReference("RevitAPIUI")
            self._clr_loaded = True
            return True
        except Exception as exc:
            raise RevitApiError(
                "REVIT_CLR_UNAVAILABLE",
                f"pythonnet/RevitAPI host assemblies are unavailable: {exc}",
            ) from exc

    def bind_uiapp(self, uiapp: Any, *, pin_current_thread: bool = True) -> None:
        """Attach an active ``UIApplication`` reference."""
        self._uiapp = uiapp
        if pin_current_thread:
            self.pin_main_thread()

    def get_active_document(self) -> Any:
        """Return the active Revit document or fail closed."""
        self.assert_main_thread()
        if self._uiapp is None:
            self.ensure_clr_loaded()
        active_uidoc = getattr(self._uiapp, "ActiveUIDocument", None)
        doc = getattr(active_uidoc, "Document", None) if active_uidoc is not None else None
        if doc is None:
            raise RevitApiError("NO_ACTIVE_DOCUMENT", "Revit has no active UIDocument/Document.")
        return doc

    def get_active_uidocument(self) -> Any:
        """Return the active Revit UIDocument or fail closed."""
        self.assert_main_thread()
        if self._uiapp is None:
            self.ensure_clr_loaded()
        uidoc = getattr(self._uiapp, "ActiveUIDocument", None)
        if uidoc is None:
            raise RevitApiError("NO_ACTIVE_DOCUMENT", "Revit has no active UIDocument.")
        return uidoc

    @contextmanager
    def transaction(self, name: str = "AhmedETAP BIM Operation") -> Iterator[Any]:
        """Run a Revit ``Transaction`` with strict automatic RollBack on exception."""
        doc = self.get_active_document()
        tr = None
        if hasattr(doc, "create_transaction"):
            tr = doc.create_transaction(name)
        else:
            try:
                from Autodesk.Revit.DB import Transaction  # type: ignore[import-not-found]

                tr = Transaction(doc, name)
            except ImportError as exc:
                raise RevitApiError(
                    "TRANSACTION_UNAVAILABLE",
                    "Document does not provide Revit Transaction support.",
                ) from exc

        tr.Start()
        try:
            yield tr
            tr.Commit()
        except Exception:
            try:
                tr.RollBack()
            except Exception as rb_exc:  # pragma: no cover
                logger.error("revit_transaction_rollback_error", error=str(rb_exc))
            raise

    @contextmanager
    def transaction_group(self, name: str = "AhmedETAP UndoGroup") -> Iterator[Any]:
        """Run a Revit ``TransactionGroup`` that Assimilates on success or Rolls Back on failure."""
        doc = self.get_active_document()
        tg = None
        if hasattr(doc, "create_transaction_group"):
            tg = doc.create_transaction_group(name)
        else:
            try:
                from Autodesk.Revit.DB import TransactionGroup  # type: ignore[import-not-found]

                tg = TransactionGroup(doc, name)
            except ImportError as exc:
                raise RevitApiError(
                    "TRANSACTION_GROUP_UNAVAILABLE",
                    "Document does not provide Revit TransactionGroup support.",
                ) from exc

        tg.Start()
        try:
            yield tg
            tg.Assimilate()
        except Exception:
            try:
                tg.RollBack()
            except Exception as rb_exc:  # pragma: no cover
                logger.error("revit_transaction_group_rollback_error", error=str(rb_exc))
            raise

    def get_main_window_hwnd(self) -> int:
        """Return Revit's MainWindowHandle HWND if exposed by UIApplication."""
        if self._uiapp is None:
            raise RevitApiError("REVIT_NOT_CONNECTED", "Revit UIApplication is not bound.")
        hwnd = int(getattr(self._uiapp, "MainWindowHandle", 0) or 0)
        if hwnd <= 0:
            raise RevitApiError("WINDOW_UNAVAILABLE", "Revit main window HWND is unavailable.")
        return hwnd

    def get_info(self) -> dict[str, Any]:
        """Return Revit active document title, path, and workshared state."""
        doc = self.get_active_document()
        return {
            "title": str(getattr(doc, "Title", "")),
            "path": str(getattr(doc, "PathName", "")),
            "is_workshared": bool(getattr(doc, "IsWorkshared", False)),
            "main_thread_id": threading.get_ident(),
        }
