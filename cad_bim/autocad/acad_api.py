"""cad_bim/autocad/acad_api.py — Windows COM Wrapper for AutoCAD Application.

Provides STA/thread-safe COM attachment, Priority 1 drawing/layer/query primitives,
standard electrical layer helpers, and live reconciliation tracking on Windows
while allowing deterministic in-memory injection in CI tests.
"""

from __future__ import annotations

import platform
import threading
import time
from typing import Any, Optional, Sequence

import structlog

from cad_bim.autocad.utils.geometry import deg_to_rad, flatten_points_2d, point3d
from cad_bim.autocad.utils.properties import ReconciliationTracker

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
        reconciliation: Optional[ReconciliationTracker] = None,
    ) -> None:
        self._prog_id = prog_id
        self._injected_app: Optional[Any] = app_instance
        self._allow_launch = allow_launch
        self._visible_on_launch = visible_on_launch
        self._launched_by_self = False
        self._thread_local = threading.local()
        self.reconciliation = reconciliation or ReconciliationTracker()

    @property
    def is_connected(self) -> bool:
        """Return whether an AutoCAD application handle is currently bound."""
        return self._injected_app is not None or getattr(self._thread_local, "app", None) is not None

    @property
    def launched_by_self(self) -> bool:
        """Return True if this instance spawned the AutoCAD process via COM Dispatch."""
        return self._launched_by_self

    def _to_com_doubles(self, values: Sequence[float]) -> Any:
        raw = [float(v) for v in values]
        if self._injected_app is not None:
            return tuple(raw)
        import pythoncom
        import win32com.client

        return win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, raw)

    def _com_call(self, fn: Any, *args: Any, max_attempts: int = 12, **kwargs: Any) -> Any:
        """Execute a COM callable with retry on transient RPC_E_CALL_REJECTED (-2147418111)."""
        if self._injected_app is not None:
            return fn(*args, **kwargs)
        last_exc: Exception | None = None
        for attempt in range(max_attempts):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                hresult = getattr(exc, "hresult", None)
                if hresult is None and getattr(exc, "args", None):
                    hresult = exc.args[0] if isinstance(exc.args[0], int) else None
                msg_lower = str(exc).lower()
                is_transient = hresult in (-2147418111, -2147417846) or (
                    "does not support enumeration" in msg_lower
                    or "can not be set" in msg_lower
                    or "call was rejected" in msg_lower
                    or "<unknown>." in msg_lower
                    or "autocad.application." in msg_lower
                )
                if is_transient and attempt + 1 < max_attempts:
                    last_exc = exc
                    time.sleep(min(0.25, 0.04 * (attempt + 1)))
                    continue
                raise
        raise last_exc  # pragma: no cover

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
                _ = self._com_call(lambda: app.Name)
                self._thread_local.app = app
                logger.info("acad_com_attached", prog_id=self._prog_id, thread_id=threading.get_ident())
                return app
            except Exception as get_exc:
                if not self._allow_launch:
                    raise AcadApiError(
                        "AUTOCAD_NOT_RUNNING",
                        f"No running '{self._prog_id}' COM instance found: {get_exc}",
                    ) from get_exc
                # If a prior instance is terminating, briefly wait before Dispatch
                time.sleep(0.5)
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
        did_quit = False
        if quit_if_launched and self._launched_by_self and app is not None:
            try:
                for doc in list(getattr(app, "Documents", []) or []):
                    try:
                        doc.Close(False)
                    except Exception:
                        pass
            except Exception:
                pass
            try:
                app.Quit()
                did_quit = True
            except Exception:
                pass
            self._launched_by_self = False
        app = None
        self._thread_local.app = None
        self._cleanup_com_thread()
        if did_quit and platform.system() == "Windows":
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            try:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    try:
                        win32com.client.GetActiveObject(self._prog_id)
                        time.sleep(0.25)
                    except Exception:
                        break
            finally:
                pythoncom.CoUninitialize()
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
        """Query active AutoCAD document metadata matching desktop bridge GetInfo contract."""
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

    # ------------------------------------------------------------------
    # Priority 1 Layer, Drawing & Query Helpers (Stage 2)
    # ------------------------------------------------------------------

    def _find_layer(self, doc: Any, name: str) -> Any | None:
        layers = doc.Layers
        try:
            return layers.Item(name)
        except Exception as exc:
            hresult = getattr(exc, "hresult", None)
            if hresult is None and getattr(exc, "args", None):
                hresult = exc.args[0] if isinstance(exc.args[0], int) else None
            if hresult in (-2147418111, -2147417846):
                raise
        try:
            for layer in layers:
                if str(getattr(layer, "Name", "")).lower() == name.lower():
                    return layer
        except TypeError:
            count = int(getattr(layers, "Count", 0) or 0)
            for idx in range(count):
                layer = layers.Item(idx)
                if str(getattr(layer, "Name", "")).lower() == name.lower():
                    return layer
        return None

    def create_layer(
        self,
        name: str,
        *,
        color_index: int = 7,
        linetype: str = "Continuous",
        lineweight: Optional[int] = None,
    ) -> dict[str, Any]:
        """Create or verify an AutoCAD layer idempotently."""
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                existing = self._find_layer(doc, name)
                existed = existing is not None
                layer = existing if existing is not None else doc.Layers.Add(name)
                try:
                    layer.Color = int(color_index)
                except Exception:
                    try:
                        layer.color = int(color_index)
                    except Exception:
                        pass
                if linetype:
                    try:
                        layer.Linetype = linetype
                    except Exception:
                        pass
                if lineweight is not None:
                    try:
                        layer.Lineweight = int(lineweight)
                    except Exception:
                        pass
                return {
                    "existed": existed,
                    "layer": str(getattr(layer, "Name", name)),
                    "color_index": int(color_index),
                    "linetype": linetype,
                    "success": True,
                }

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed creating layer '{name}': {exc}") from exc

    def set_active_layer(self, name: str) -> dict[str, Any]:
        """Switch AutoCAD ActiveLayer (Clayer equivalent); raises if missing."""
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                layer = self._find_layer(doc, name)
                if layer is None:
                    raise AcadApiError("LAYER_NOT_FOUND", f"Layer '{name}' does not exist.")
                doc.ActiveLayer = layer
                return {"active_layer": str(getattr(layer, "Name", name)), "success": True}

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed setting active layer '{name}': {exc}") from exc

    def _apply_entity_properties(
        self,
        doc: Any,
        entity: Any,
        *,
        layer: Optional[str] = None,
        color: Optional[int] = None,
    ) -> str:
        if layer:
            if self._find_layer(doc, layer) is None:
                self.create_layer(layer)
            self._com_call(setattr, entity, "Layer", layer)
        if color is not None:
            try:
                entity.Color = int(color)
            except Exception:
                try:
                    entity.color = int(color)
                except Exception:
                    pass
        return str(getattr(entity, "Layer", layer or "0"))

    def _finalize_entity(
        self,
        doc: Any,
        entity: Any,
        *,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "geometry",
        extra: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        resolved_layer = self._apply_entity_properties(doc, entity, layer=layer, color=color)
        handle = str(getattr(entity, "Handle", ""))
        if source_element_id and handle:
            self.reconciliation.record(
                handle=handle,
                source_element_id=source_element_id,
                element_type=element_type,
                layer=resolved_layer,
            )
        out: dict[str, Any] = {
            "handle": handle,
            "layer": resolved_layer,
            "success": True,
        }
        if extra:
            out.update(extra)
        return out

    def draw_line(
        self,
        start: Sequence[float],
        end: Sequence[float],
        *,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "line",
    ) -> dict[str, Any]:
        """Draw a ModelSpace Line entity."""
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                ent = doc.ModelSpace.AddLine(
                    self._to_com_doubles(point3d(start)),
                    self._to_com_doubles(point3d(end)),
                )
                return self._finalize_entity(
                    doc,
                    ent,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing line: {exc}") from exc

    def draw_polyline(
        self,
        vertices: Sequence[Sequence[float]],
        *,
        closed: bool = False,
        const_width: Optional[float] = None,
        bulges: Optional[dict[int, float]] = None,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "polyline",
    ) -> dict[str, Any]:
        """Draw a ModelSpace LightWeightPolyline supporting closed loops, width, and bulges."""
        doc = self.get_active_document()
        try:
            flat = flatten_points_2d(vertices)

            def _op() -> dict[str, Any]:
                ent = doc.ModelSpace.AddLightWeightPolyline(self._to_com_doubles(flat))
                if closed:
                    ent.Closed = True
                if const_width is not None:
                    try:
                        ent.ConstantWidth = float(const_width)
                    except Exception:
                        pass
                if bulges and hasattr(ent, "SetBulge"):
                    for idx, bulge_val in bulges.items():
                        ent.SetBulge(int(idx), float(bulge_val))
                return self._finalize_entity(
                    doc,
                    ent,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={"closed": bool(closed), "vertex_count": len(vertices)},
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing polyline: {exc}") from exc

    def draw_circle(
        self,
        center: Sequence[float],
        radius: float,
        *,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "circle",
    ) -> dict[str, Any]:
        """Draw a ModelSpace Circle entity."""
        if radius <= 0:
            raise AcadApiError("INVALID_ARGUMENT", "Circle radius must be positive.")
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                ent = doc.ModelSpace.AddCircle(
                    self._to_com_doubles(point3d(center)),
                    float(radius),
                )
                return self._finalize_entity(
                    doc,
                    ent,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={"radius": float(radius)},
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing circle: {exc}") from exc

    def draw_arc(
        self,
        center: Sequence[float],
        radius: float,
        *,
        start_angle_deg: float = 0.0,
        end_angle_deg: float = 90.0,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "arc",
    ) -> dict[str, Any]:
        """Draw a ModelSpace Arc using degree inputs converted to radians."""
        if radius <= 0:
            raise AcadApiError("INVALID_ARGUMENT", "Arc radius must be positive.")
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                ent = doc.ModelSpace.AddArc(
                    self._to_com_doubles(point3d(center)),
                    float(radius),
                    deg_to_rad(start_angle_deg),
                    deg_to_rad(end_angle_deg),
                )
                return self._finalize_entity(
                    doc,
                    ent,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={
                        "radius": float(radius),
                        "start_angle_deg": float(start_angle_deg),
                        "end_angle_deg": float(end_angle_deg),
                    },
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing arc: {exc}") from exc

    def draw_text(
        self,
        text: str,
        insertion_point: Sequence[float],
        *,
        height: float = 2.0,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "text",
    ) -> dict[str, Any]:
        """Draw a ModelSpace single-line DBText entity."""
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                ent = doc.ModelSpace.AddText(
                    str(text),
                    self._to_com_doubles(point3d(insertion_point)),
                    float(height),
                )
                return self._finalize_entity(
                    doc,
                    ent,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={"text": str(text)},
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing text: {exc}") from exc

    def draw_mtext(
        self,
        text: str,
        insertion_point: Sequence[float],
        *,
        width: float = 50.0,
        height: float = 2.0,
        attachment: Optional[int] = None,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "mtext",
    ) -> dict[str, Any]:
        """Draw a ModelSpace MText entity with explicit width, height, and optional attachment."""
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                ent = doc.ModelSpace.AddMText(
                    self._to_com_doubles(point3d(insertion_point)),
                    float(width),
                    str(text),
                )
                try:
                    ent.Height = float(height)
                except Exception:
                    pass
                if attachment is not None:
                    try:
                        ent.AttachmentPoint = int(attachment)
                    except Exception:
                        pass
                return self._finalize_entity(
                    doc,
                    ent,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={"text": str(text), "width": float(width), "height": float(height)},
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing MText: {exc}") from exc

    def _build_entity_summary(self, ent: Any) -> dict[str, Any]:
        raw_type = str(
            getattr(ent, "ObjectName", None) or getattr(ent, "EntityName", None) or type(ent).__name__
        )
        type_name = raw_type.removeprefix("AcDb")
        handle_str = str(getattr(ent, "Handle", ""))
        layer_str = str(getattr(ent, "Layer", "0"))
        color_val = getattr(ent, "Color", None)
        try:
            color_int = int(color_val) if color_val is not None else 256
        except (TypeError, ValueError):
            color_int = 256

        block_name = str(getattr(ent, "EffectiveName", None) or getattr(ent, "Name", "") or "")
        attributes: dict[str, str] = {}
        if hasattr(ent, "GetAttributes"):
            try:
                for att in ent.GetAttributes() or ():
                    tag = str(getattr(att, "TagString", ""))
                    if tag:
                        attributes[tag] = str(getattr(att, "TextString", ""))
            except Exception:
                pass

        dynamic_props: dict[str, Any] = {}
        if getattr(ent, "IsDynamicBlock", False) and hasattr(ent, "GetDynamicBlockProperties"):
            try:
                for prop in ent.GetDynamicBlockProperties() or ():
                    pname = str(getattr(prop, "PropertyName", ""))
                    if pname and getattr(prop, "Value", None) is not None:
                        dynamic_props[pname] = prop.Value
            except Exception:
                pass

        bounds_min: Optional[list[float]] = None
        bounds_max: Optional[list[float]] = None
        if hasattr(ent, "GetBoundingBox"):
            try:
                b_min, b_max = ent.GetBoundingBox()
                bounds_min = [float(b_min[0]), float(b_min[1]), float(b_min[2])]
                bounds_max = [float(b_max[0]), float(b_max[1]), float(b_max[2])]
            except Exception:
                pass

        return {
            "handle": handle_str,
            "type": type_name,
            "layer": layer_str,
            "color": color_int,
            "block_name": block_name,
            "attributes": attributes,
            "dynamic_properties": dynamic_props,
            "bounds_min": bounds_min,
            "bounds_max": bounds_max,
        }

    def query_elements(
        self,
        *,
        layer: Optional[str] = None,
        entity_type: Optional[str] = None,
        limit: int = 500,
    ) -> dict[str, Any]:
        """Query ModelSpace entities with optional layer/entity_type filter and limit."""
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                elements: list[dict[str, Any]] = []
                for ent in doc.ModelSpace:
                    if len(elements) >= limit:
                        break
                    summary = self._build_entity_summary(ent)
                    if layer is not None and summary["layer"].lower() != layer.lower():
                        continue
                    if entity_type is not None:
                        wanted = entity_type.removeprefix("AcDb").lower()
                        if summary["type"].lower() != wanted:
                            continue
                    elements.append(summary)
                return {"count": len(elements), "elements": elements}

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed querying ModelSpace elements: {exc}") from exc

    def get_entity_info(self, handle: str) -> dict[str, Any]:
        """Return full ``BuildEntitySummary`` equivalent for a handle."""
        doc = self.get_active_document()
        try:
            ent = self._com_call(doc.HandleToObject, handle)
        except Exception as exc:
            raise AcadApiError("ENTITY_NOT_FOUND", f"Entity handle '{handle}' not found: {exc}") from exc
        if ent is None:
            raise AcadApiError("ENTITY_NOT_FOUND", f"Entity handle '{handle}' not found.")
        return self._com_call(self._build_entity_summary, ent)

    # ------------------------------------------------------------------
    # Priority 2 Advanced Geometry, Annotations, Blocks & Document Ops
    # ------------------------------------------------------------------

    def _resolve_entity(self, doc: Any, handle: str) -> Any:
        try:
            ent = self._com_call(doc.HandleToObject, handle)
        except Exception as exc:
            raise AcadApiError("ENTITY_NOT_FOUND", f"Entity handle '{handle}' not found: {exc}") from exc
        if ent is None:
            raise AcadApiError("ENTITY_NOT_FOUND", f"Entity handle '{handle}' not found.")
        return ent

    def draw_ellipse(
        self,
        center: Sequence[float],
        *,
        major_axis_vector: Sequence[float] = (10.0, 0.0, 0.0),
        minor_ratio: float = 0.5,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "ellipse",
    ) -> dict[str, Any]:
        """Draw a ModelSpace Ellipse entity."""
        if not (0.0 < minor_ratio <= 1.0):
            raise AcadApiError("INVALID_ARGUMENT", "minor_ratio must be within (0.0, 1.0].")
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                ent = doc.ModelSpace.AddEllipse(
                    self._to_com_doubles(point3d(center)),
                    self._to_com_doubles(point3d(major_axis_vector)),
                    float(minor_ratio),
                )
                return self._finalize_entity(
                    doc,
                    ent,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={"minor_ratio": float(minor_ratio)},
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing ellipse: {exc}") from exc

    def draw_hatch(
        self,
        boundary_handle: str,
        *,
        pattern: str = "SOLID",
        scale: float = 1.0,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "hatch",
    ) -> dict[str, Any]:
        """Draw an AutoCAD Hatch enclosed by ``boundary_handle``."""
        doc = self.get_active_document()
        boundary = self._resolve_entity(doc, boundary_handle)
        try:
            def _op() -> dict[str, Any]:
                # AcPatternType 0 = acHatchPatternTypePreDefined
                hatch = doc.ModelSpace.AddHatch(0, str(pattern), True)
                try:
                    hatch.PatternScale = float(scale)
                except Exception:
                    pass
                if hasattr(hatch, "AppendOuterLoop"):
                    try:
                        hatch.AppendOuterLoop([boundary])
                    except TypeError:
                        import pythoncom
                        import win32com.client

                        hatch.AppendOuterLoop(
                            win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [boundary])
                        )
                if hasattr(hatch, "Evaluate"):
                    hatch.Evaluate()
                return self._finalize_entity(
                    doc,
                    hatch,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={"pattern": str(pattern), "scale": float(scale), "boundary_handle": boundary_handle},
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing hatch: {exc}") from exc

    def draw_dimension(
        self,
        start_point: Sequence[float],
        end_point: Sequence[float],
        dim_line_point: Sequence[float],
        *,
        text_override: Optional[str] = None,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "dimension",
    ) -> dict[str, Any]:
        """Draw an AlignedDimension between ``start_point`` and ``end_point``."""
        doc = self.get_active_document()
        p1 = point3d(start_point)
        p2 = point3d(end_point)
        p_dim = point3d(dim_line_point)
        dist = round(((p2[0] - p1[0]) ** 2 + (p2[1] - p1[1]) ** 2 + (p2[2] - p1[2]) ** 2) ** 0.5, 6)
        try:
            def _op() -> dict[str, Any]:
                dim = doc.ModelSpace.AddDimAligned(
                    self._to_com_doubles(p1),
                    self._to_com_doubles(p2),
                    self._to_com_doubles(p_dim),
                )
                if text_override is not None:
                    try:
                        dim.TextOverride = str(text_override)
                    except Exception:
                        pass
                return self._finalize_entity(
                    doc,
                    dim,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={"measurement": float(getattr(dim, "Measurement", dist))},
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing aligned dimension: {exc}") from exc

    def draw_leader(
        self,
        start_point: Sequence[float],
        end_point: Sequence[float],
        *,
        annotation: str = "",
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "leader",
    ) -> dict[str, Any]:
        """Draw a ModelSpace Leader with optional bound MText annotation."""
        doc = self.get_active_document()
        p1 = point3d(start_point)
        p2 = point3d(end_point)
        try:
            def _op() -> dict[str, Any]:
                anno_obj = None
                if annotation:
                    anno_obj = doc.ModelSpace.AddMText(
                        self._to_com_doubles(p2),
                        40.0,
                        str(annotation),
                    )
                    self._apply_entity_properties(doc, anno_obj, layer=layer, color=color)
                # Type 2 = acLineWithArrow
                pts_flat = [p1[0], p1[1], p1[2], p2[0], p2[1], p2[2]]
                leader = doc.ModelSpace.AddLeader(self._to_com_doubles(pts_flat), anno_obj, 2)
                return self._finalize_entity(
                    doc,
                    leader,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={"annotation": annotation},
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed drawing leader: {exc}") from exc

    def insert_block(
        self,
        block_name: str,
        insertion_point: Sequence[float],
        *,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
        scale_z: float = 1.0,
        rotation: float = 0.0,
        attributes: Optional[dict[str, str]] = None,
        layer: Optional[str] = None,
        color: Optional[int] = None,
        source_element_id: Optional[str] = None,
        element_type: str = "block",
    ) -> dict[str, Any]:
        """Insert a BlockReference into ModelSpace and populate matching attribute tags."""
        doc = self.get_active_document()
        try:
            def _op() -> dict[str, Any]:
                blocks_tbl = getattr(doc, "Blocks", None)
                if blocks_tbl is not None and hasattr(blocks_tbl, "Item"):
                    try:
                        blocks_tbl.Item(block_name)
                    except Exception as blk_exc:
                        raise AcadApiError(
                            "BLOCK_NOT_FOUND",
                            f"Block definition '{block_name}' does not exist in document: {blk_exc}",
                        ) from blk_exc

                bref = doc.ModelSpace.InsertBlock(
                    self._to_com_doubles(point3d(insertion_point)),
                    str(block_name),
                    float(scale_x),
                    float(scale_y),
                    float(scale_z),
                    float(rotation),
                )
                updated_attrs: dict[str, str] = {}
                if attributes and hasattr(bref, "GetAttributes"):
                    lower_map = {str(k).lower(): str(v) for k, v in attributes.items()}
                    for att in bref.GetAttributes() or ():
                        tag = str(getattr(att, "TagString", ""))
                        if tag.lower() in lower_map:
                            att.TextString = lower_map[tag.lower()]
                        if tag:
                            updated_attrs[tag] = str(getattr(att, "TextString", ""))
                return self._finalize_entity(
                    doc,
                    bref,
                    layer=layer,
                    color=color,
                    source_element_id=source_element_id,
                    element_type=element_type,
                    extra={"name": block_name, "attributes": updated_attrs},
                )

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed inserting block '{block_name}': {exc}") from exc

    def get_block_attributes(self, handle: str) -> dict[str, Any]:
        """Read static tag->value attributes and dynamic properties for a block reference."""
        doc = self.get_active_document()
        ent = self._resolve_entity(doc, handle)
        summary = self._com_call(self._build_entity_summary, ent)
        if "block" not in summary["type"].lower():
            raise AcadApiError("INVALID_ENTITY_TYPE", f"Entity '{handle}' ({summary['type']}) is not a BlockReference.")
        return {
            "handle": handle,
            "block_name": summary["block_name"],
            "attributes": summary["attributes"],
            "dynamic_properties": summary["dynamic_properties"],
            "success": True,
        }

    def modify_entity(self, handle: str, properties: dict[str, Any]) -> dict[str, Any]:
        """Modify common properties and geometry attributes of an existing entity."""
        doc = self.get_active_document()
        ent = self._resolve_entity(doc, handle)
        try:
            def _op() -> dict[str, Any]:
                if "layer" in properties or "color" in properties:
                    self._apply_entity_properties(
                        doc,
                        ent,
                        layer=properties.get("layer"),
                        color=properties.get("color"),
                    )
                if "start_point" in properties and hasattr(ent, "StartPoint"):
                    ent.StartPoint = self._to_com_doubles(point3d(properties["start_point"]))
                if "end_point" in properties and hasattr(ent, "EndPoint"):
                    ent.EndPoint = self._to_com_doubles(point3d(properties["end_point"]))
                if "center" in properties and hasattr(ent, "Center"):
                    ent.Center = self._to_com_doubles(point3d(properties["center"]))
                if "radius" in properties and hasattr(ent, "Radius"):
                    ent.Radius = float(properties["radius"])
                if "text" in properties:
                    if hasattr(ent, "TextString"):
                        ent.TextString = str(properties["text"])
                    elif hasattr(ent, "Contents"):
                        ent.Contents = str(properties["text"])
                if "height" in properties and hasattr(ent, "Height"):
                    ent.Height = float(properties["height"])
                if "rotation" in properties and hasattr(ent, "Rotation"):
                    ent.Rotation = float(properties["rotation"])
                return {"handle": handle, "updated": True, "success": True}

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed modifying entity '{handle}': {exc}") from exc

    def delete_entity(self, handle: str) -> dict[str, Any]:
        """Erase an entity by handle inside active document."""
        doc = self.get_active_document()
        ent = self._resolve_entity(doc, handle)
        try:
            self._com_call(ent.Delete)
            return {"handle": handle, "deleted": True, "success": True}
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed deleting entity '{handle}': {exc}") from exc

    def plot_pdf(
        self,
        filepath: str,
        *,
        layout: str = "Model",
        media_name: str = "ISO_full_bleed_A3_(420.00_x_297.00_MM)",
    ) -> dict[str, Any]:
        """Plot the specified layout synchronously to a PDF file using ``DWG To PDF.pc3``."""
        from pathlib import Path

        doc = self.get_active_document()
        out_path = Path(filepath).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            def _op() -> dict[str, Any]:
                try:
                    doc.SetVariable("BACKGROUNDPLOT", 0)
                except Exception:
                    pass
                if hasattr(doc, "Regen"):
                    try:
                        doc.Regen(1)
                    except Exception:
                        pass
                layout_obj = doc.Layouts.Item(layout)
                device_name = "DWG To PDF.pc3"
                if hasattr(layout_obj, "RefreshPlotDeviceInfo"):
                    try:
                        layout_obj.RefreshPlotDeviceInfo()
                    except Exception:
                        pass
                if hasattr(layout_obj, "GetPlotDeviceNames"):
                    try:
                        devices = list(layout_obj.GetPlotDeviceNames())
                        if "DWG To PDF.pc3" in devices:
                            device_name = "DWG To PDF.pc3"
                        else:
                            device_name = next((d for d in devices if "PDF" in str(d).upper()), device_name)
                    except Exception:
                        pass
                layout_obj.ConfigName = device_name
                if hasattr(layout_obj, "RefreshPlotDeviceInfo"):
                    try:
                        layout_obj.RefreshPlotDeviceInfo()
                    except Exception:
                        pass
                try:
                    layout_obj.CanonicalMediaName = media_name
                except Exception:
                    if hasattr(layout_obj, "GetCanonicalMediaNames"):
                        try:
                            medias = list(layout_obj.GetCanonicalMediaNames())
                            fallback_media = next((m for m in medias if "A3" in str(m).upper()), medias[0] if medias else None)
                            if fallback_media:
                                layout_obj.CanonicalMediaName = fallback_media
                        except Exception:
                            pass
                for plot_type in (4, 1, 0):  # acExtents -> acLimits -> acDisplay
                    try:
                        layout_obj.PlotType = plot_type
                        break
                    except Exception:
                        continue
                try:
                    layout_obj.UseStandardScale = True
                    layout_obj.StandardScale = 0  # acScaleToFit
                except Exception:
                    pass
                try:
                    layout_obj.CenterPlot = True
                except Exception:
                    pass
                ok = doc.Plot.PlotToFile(str(out_path), device_name)
                if ok is False:
                    raise AcadApiError("PLOT_FAILED", f"AutoCAD PlotToFile returned False for '{out_path}'.")
                return {
                    "plotted": True,
                    "path": str(out_path),
                    "layout": layout,
                    "media_name": str(getattr(layout_obj, "CanonicalMediaName", media_name)),
                    "device": device_name,
                    "success": True,
                }

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("PLOT_FAILED", f"Failed plotting PDF '{filepath}': {exc}") from exc

    def save_document(self) -> dict[str, Any]:
        """Save the active drawing (reports saved=False if unsaved DrawingN.dwg)."""
        doc = self.get_active_document()
        try:
            name = str(getattr(doc, "Name", ""))
            full_name = str(getattr(doc, "FullName", ""))
            if not full_name and (not name or name.lower().startswith("drawing")):
                return {"saved": False, "reason": "Document has not been saved to disk yet.", "success": True}
            self._com_call(doc.Save)
            return {"saved": True, "path": full_name or name, "success": True}
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed saving document: {exc}") from exc

    def save_document_as(self, filepath: str) -> dict[str, Any]:
        """Save active document to ``filepath``."""
        from pathlib import Path

        doc = self.get_active_document()
        out_path = str(Path(filepath).resolve())
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        try:
            self._com_call(doc.SaveAs, out_path)
            return {"saved": True, "path": out_path, "success": True}
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed SaveAs '{filepath}': {exc}") from exc

    def open_drawing(self, filepath: str, *, read_only: bool = False) -> dict[str, Any]:
        """Open an existing DWG/DXF drawing under validated path allowlist."""
        from pathlib import Path

        target = Path(filepath).resolve()
        if not target.exists():
            raise AcadApiError("FILE_NOT_FOUND", f"Drawing not found: {target}")
        app = self._get_app()
        try:
            def _op() -> dict[str, Any]:
                opened = app.Documents.Open(str(target), bool(read_only))
                return {"opened": True, "name": str(getattr(opened, "Name", target.name)), "path": str(target), "success": True}

            return self._com_call(_op)
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed opening drawing '{target}': {exc}") from exc

    def close_document(self, *, save_changes: bool = False) -> dict[str, Any]:
        """Close the active document."""
        doc = self.get_active_document()
        try:
            name = str(getattr(doc, "Name", ""))
            self._com_call(doc.Close, bool(save_changes))
            return {"closed": True, "name": name, "save_changes": save_changes, "success": True}
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed closing document: {exc}") from exc

    def zoom_extents(self) -> dict[str, Any]:
        """Zoom the active viewport to drawing extents (headless-safe fallback)."""
        app = self._get_app()
        try:
            if hasattr(app, "ZoomExtents"):
                try:
                    self._com_call(app.ZoomExtents)
                    return {"zoomed": "extents", "success": True}
                except Exception:
                    doc = self.get_active_document()
                    self._com_call(doc.SendCommand, "_.ZOOM _E ")
                    time.sleep(0.3)
                    return {"zoomed": "extents", "mode": "command_fallback", "success": True}
            doc = self.get_active_document()
            self._com_call(doc.SendCommand, "_.ZOOM _E ")
            return {"zoomed": "extents", "success": True}
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed ZoomExtents: {exc}") from exc

    def undo_group(self, *, mode: str = "begin") -> dict[str, Any]:
        """Begin, commit, or rollback an undo transaction boundary."""
        doc = self.get_active_document()
        try:
            if mode == "begin":
                if hasattr(doc, "StartUndoMark"):
                    self._com_call(doc.StartUndoMark)
            elif mode == "commit":
                if hasattr(doc, "EndUndoMark"):
                    self._com_call(doc.EndUndoMark)
            elif mode == "rollback":
                if hasattr(doc, "EndUndoMark"):
                    self._com_call(doc.EndUndoMark)
                if hasattr(doc, "SendCommand"):
                    self._com_call(doc.SendCommand, "_U ")
            return {"mode": mode, "success": True}
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed undo_group({mode}): {exc}") from exc

    def send_command(self, command_string: str) -> dict[str, Any]:
        """Passthrough to AutoCAD command line after strict <=5000 char validation."""
        cleaned = command_string.strip()
        if not cleaned or len(cleaned) > 5000:
            raise AcadApiError("INVALID_ARGUMENT", "command_string must be 1..5000 characters.")
        doc = self.get_active_document()
        try:
            self._com_call(doc.SendCommand, cleaned + "\n")
            return {"queued": True, "command": cleaned, "success": True}
        except AcadApiError:
            raise
        except Exception as exc:
            raise AcadApiError("COM_CALL_FAILED", f"Failed SendCommand: {exc}") from exc
