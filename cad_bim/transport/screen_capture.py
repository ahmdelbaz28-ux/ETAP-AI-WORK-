"""cad_bim/transport/screen_capture.py — Unified Window & Screen Capture Service.

Python desktop ``ScreenCapture`` helper for AutoCAD and Revit visual verification.
visual verification without stealing foreground focus on Windows.
Uses Win32 ``PrintWindow`` (``PW_CLIENTONLY | PW_RENDERFULLCONTENT``) with
``PIL`` and optional ``mss`` primary-monitor fallback.
"""

from __future__ import annotations

import base64
import ctypes
import io
import platform
from ctypes import wintypes
from typing import Optional

import structlog
from PIL import Image, ImageGrab

logger = structlog.get_logger("cad_bim.transport.screen_capture")

_PW_CLIENTONLY = 0x1
_PW_RENDERFULLCONTENT = 0x2


class ScreenCaptureError(RuntimeError):
    """Raised when window or screen capture fails."""


class ScreenCapture:
    """Unified Win32 window and desktop screen capture returning base64 PNGs."""

    @staticmethod
    def capture_window_bytes(hwnd: Optional[int] = None) -> bytes:
        """Capture a specific window by HWND (without focus stealing) or primary monitor."""
        if hwnd is not None and hwnd != 0:
            if platform.system() != "Windows":
                raise ScreenCaptureError("Window HWND capture is only supported on Windows.")
            return ScreenCapture._capture_hwnd_windows(hwnd)
        return ScreenCapture._capture_fullscreen_fallback()

    @staticmethod
    def capture_window(hwnd: Optional[int] = None) -> str:
        """Capture a specific window or full screen and return a base64-encoded PNG."""
        png_bytes = ScreenCapture.capture_window_bytes(hwnd)
        return base64.b64encode(png_bytes).decode("ascii")

    @staticmethod
    def _capture_hwnd_windows(hwnd: int) -> bytes:
        """Capture an arbitrary window HWND via Win32 PrintWindow + GDI DIB section."""
        try:
            import win32gui
            import win32ui
        except ImportError as exc:  # pragma: no cover - environment dependent
            raise ScreenCaptureError("pywin32 (win32gui/win32ui) is required for HWND capture.") from exc

        if not win32gui.IsWindow(hwnd):
            raise ScreenCaptureError(f"Invalid or closed window handle: {hwnd}")

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width = right - left
        height = bottom - top
        if width <= 0 or height <= 0:
            raise ScreenCaptureError(f"Window handle {hwnd} has invalid dimensions ({width}x{height}).")

        hwnd_dc = win32gui.GetWindowDC(hwnd)
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        try:
            bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
            save_dc.SelectObject(bitmap)
            result = ctypes.windll.user32.PrintWindow(
                wintypes.HWND(hwnd),
                wintypes.HDC(save_dc.GetSafeHdc()),
                _PW_CLIENTONLY | _PW_RENDERFULLCONTENT,
            )
            if not result:
                ctypes.windll.user32.PrintWindow(
                    wintypes.HWND(hwnd),
                    wintypes.HDC(save_dc.GetSafeHdc()),
                    0,
                )
            bmpinfo = bitmap.GetInfo()
            bmpbits = bitmap.GetBitmapBits(True)
            img = Image.frombuffer(
                "RGB",
                (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
                bmpbits,
                "raw",
                "BGRX",
                0,
                1,
            )
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            logger.info("screen_capture_hwnd_completed", hwnd=hwnd, width=width, height=height)
            return buf.getvalue()
        finally:
            try:
                win32gui.DeleteObject(bitmap.GetHandle())
            except Exception:
                pass
            try:
                save_dc.DeleteDC()
            except Exception:
                pass
            try:
                mfc_dc.DeleteDC()
            except Exception:
                pass
            try:
                win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass

    @staticmethod
    def _capture_fullscreen_fallback() -> bytes:
        """Capture primary screen using mss if installed, otherwise PIL.ImageGrab."""
        try:
            import mss  # type: ignore[import-not-found]

            with mss.mss() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                shot = sct.grab(monitor)
                img = Image.frombytes("RGB", shot.size, shot.rgb)
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                logger.info("screen_capture_fullscreen_completed", backend="mss", size=shot.size)
                return buf.getvalue()
        except ImportError:
            pass
        except Exception as exc:
            logger.warning("screen_capture_mss_failed_falling_back", error=str(exc))

        try:
            img = ImageGrab.grab()
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            logger.info("screen_capture_fullscreen_completed", backend="ImageGrab", size=img.size)
            return buf.getvalue()
        except Exception as exc:
            raise ScreenCaptureError(f"Fullscreen capture failed: {exc}") from exc
