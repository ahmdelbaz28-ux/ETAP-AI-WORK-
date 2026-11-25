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
                if hresult in (-2147418111, -2147417846) and attempt + 1 < max_attempts:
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

    # ------------------------------------------------------------------
    # Priority 1 Layer, Drawing & Query Helpers (Stage 2)
    # ------------------------------------------------------------------

    def _find_layer(self, doc: Any, name: str) -> Any | None:
        layers = doc.Layers
        try:
            return layers.Item(name)
        except Exception:
            pass
        for layer in layers:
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
            entity.Layer = layer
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
