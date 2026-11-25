"""cad_bim/autocad/command_dispatcher.py — Validated AutoCAD Command Dispatcher.

Validates incoming pipe commands against ``command_registry.py``, enforces
serialized asyncio.Lock execution in place of C# ``doc.LockDocument()``, and
dispatches Stage 1 + Stage 2 Priority 1 commands and SLD workflows with structured
reconciliation and explicit INSUFFICIENT_DATA truth annotations.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Optional

import structlog

from cad_bim.autocad.acad_api import AcadApi, AcadApiError
from cad_bim.autocad.commands.annotation import (
    execute_draw_dimension,
    execute_draw_hatch,
    execute_draw_leader,
    execute_draw_mtext,
    execute_draw_text,
)
from cad_bim.autocad.commands.basic_geometry import (
    execute_draw_arc,
    execute_draw_circle,
    execute_draw_ellipse,
    execute_draw_line,
    execute_draw_polyline,
)
from cad_bim.autocad.commands.blocks import (
    execute_get_block_attributes,
    execute_insert_block,
)
from cad_bim.autocad.commands.document import (
    execute_close_document,
    execute_open_document,
    execute_plot_pdf,
    execute_save,
    execute_save_as,
    execute_send_command,
    execute_undo_group,
    execute_zoom_extents,
)
from cad_bim.autocad.commands.layers import (
    ensure_standard_electrical_layers,
    execute_create_layer,
    execute_set_active_layer,
)
from cad_bim.autocad.commands.modify import execute_delete_entity, execute_modify_entity
from cad_bim.autocad.commands.query import execute_get_entity_info, execute_query_elements
from cad_bim.autocad.sld_translator import SldTranslator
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
            # Priority 1 AutoCAD Drawing Commands (Stage 2)
            "draw_line": lambda r: execute_draw_line(self._acad, r.params),
            "draw_polyline": lambda r: execute_draw_polyline(self._acad, r.params),
            "draw_circle": lambda r: execute_draw_circle(self._acad, r.params),
            "draw_arc": lambda r: execute_draw_arc(self._acad, r.params),
            "draw_text": lambda r: execute_draw_text(self._acad, r.params),
            "draw_mtext": lambda r: execute_draw_mtext(self._acad, r.params),
            "create_layer": lambda r: execute_create_layer(self._acad, r.params),
            "set_active_layer": lambda r: execute_set_active_layer(self._acad, r.params),
            "query_elements": lambda r: execute_query_elements(self._acad, r.params),
            "get_entity_info": lambda r: execute_get_entity_info(self._acad, r.params),
            # Priority 2 AutoCAD Advanced Commands (Stage 3)
            "draw_ellipse": lambda r: execute_draw_ellipse(self._acad, r.params),
            "draw_hatch": lambda r: execute_draw_hatch(self._acad, r.params),
            "draw_dimension": lambda r: execute_draw_dimension(self._acad, r.params),
            "draw_leader": lambda r: execute_draw_leader(self._acad, r.params),
            "insert_block": lambda r: execute_insert_block(self._acad, r.params),
            "insert_block_instance": lambda r: execute_insert_block(self._acad, r.params),
            "get_block_attributes": lambda r: execute_get_block_attributes(self._acad, r.params),
            "modify_entity": lambda r: execute_modify_entity(self._acad, r.params),
            "delete_entity": lambda r: execute_delete_entity(self._acad, r.params),
            "plot_pdf": lambda r: execute_plot_pdf(self._acad, r.params),
            "save": lambda r: execute_save(self._acad, r.params),
            "save_as": lambda r: execute_save_as(self._acad, r.params),
            "open_document": lambda r: execute_open_document(self._acad, r.params),
            "open_drawing": lambda r: execute_open_document(self._acad, r.params),
            "close_document": lambda r: execute_close_document(self._acad, r.params),
            "zoom_extents": lambda r: execute_zoom_extents(self._acad, r.params),
            "undo_group": lambda r: execute_undo_group(self._acad, r.params),
            "send_command": lambda r: execute_send_command(self._acad, r.params),
            # Electrical SLD workflow built on P1/P2 primitives
            "draw_sld": self._handle_draw_sld,
            "draw_network": self._handle_draw_sld,
        }

    def register_handler(self, action: str, handler: CommandHandlerFn) -> None:
        """Register or extend an AutoCAD command handler dynamically across stages."""
        self._handlers[action] = handler

    @property
    def acad(self) -> AcadApi:
        """Expose underlying ``AcadApi`` wrapper."""
        return self._acad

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

    def _handle_draw_sld(self, request: PipeCommandRequest) -> dict[str, Any]:
        """Render a complete electrical SLD inside AutoCAD using Stage 2 P1 primitives."""
        params = request.params
        study_run_id = str(params.get("study_run_id") or "SLD-RUN-001")
        sld_req = SldTranslator.translate_study_to_sld(
            study_run_id=study_run_id,
            study_data=params,
            project_name=str(params.get("project_name") or "AhmedETAP Substation"),
            client_name=str(params.get("client_name") or "Industrial Utility"),
        )
        ensure_standard_electrical_layers(self._acad)

        # Title border & verification stamp
        border = self._acad.draw_polyline(
            [[0.0, 0.0], [240.0, 0.0], [240.0, 170.0], [0.0, 170.0]],
            closed=True,
            const_width=0.5,
            layer="E-BORDER-TITLE",
            source_element_id=f"{study_run_id}:border",
            element_type="title_border",
        )
        tb = sld_req.title_block
        stamp_text = (
            f"{tb.project_name if tb else 'AhmedETAP'} | {study_run_id}\n"
            f"{tb.verification_stamp if tb else 'INCOMPLETE'}"
        )
        self._acad.draw_mtext(
            stamp_text,
            [172.0, 18.0, 0.0],
            width=64.0,
            height=2.2,
            layer="E-BORDER-TITLE",
            source_element_id=f"{study_run_id}:title_stamp",
            element_type="title_block",
        )

        handles: list[str] = [border["handle"]]
        bus_positions: dict[str, tuple[float, float]] = {}

        if sld_req.is_empty_study:
            res = self._acad.draw_mtext(
                "EMPTY_STUDY_NO_ELEMENTS",
                [40.0, 90.0, 0.0],
                width=120.0,
                height=3.0,
                layer="E-TEXT-ANNO",
                source_element_id=f"{study_run_id}:empty",
                element_type="data_gap",
            )
            handles.append(res["handle"])
        else:
            for bus in sld_req.buses:
                layer = "E-POWR-BUS-MV" if bus.voltage_kv >= 1.0 else "E-POWR-BUS-LV"
                half_len = bus.length / 2.0
                bus_positions[bus.bus_id] = (bus.x, bus.y)
                b_res = self._acad.draw_polyline(
                    [[bus.x - half_len, bus.y], [bus.x + half_len, bus.y]],
                    closed=False,
                    const_width=0.8,
                    layer=layer,
                    source_element_id=bus.bus_id,
                    element_type="bus",
                )
                v_pu_label = (
                    f"{bus.voltage_pu:.3f} pu"
                    if bus.voltage_pu is not None
                    else "INSUFFICIENT_DATA:voltage_pu"
                )
                t_res = self._acad.draw_mtext(
                    f"{bus.name} | {bus.voltage_kv}kV ({v_pu_label})",
                    [bus.x - half_len, bus.y + 4.0, 0.0],
                    width=55.0,
                    height=2.0,
                    layer="E-TEXT-ANNO",
                    source_element_id=bus.bus_id,
                    element_type="bus",
                )
                handles.extend([b_res["handle"], t_res["handle"]])

            for tx in sld_req.transformers:
                p1 = bus_positions.get(tx.from_bus)
                p2 = bus_positions.get(tx.to_bus)
                if p1 and p2:
                    tx_x = (p1[0] + p2[0]) / 2.0
                    tx_y = (p1[1] + p2[1]) / 2.0
                    c1 = self._acad.draw_circle(
                        [tx_x, tx_y + 2.5, 0.0],
                        4.0,
                        layer="E-POWR-XFMR",
                        source_element_id=tx.transformer_id,
                        element_type="transformer",
                    )
                    c2 = self._acad.draw_circle(
                        [tx_x, tx_y - 2.5, 0.0],
                        4.0,
                        layer="E-POWR-XFMR",
                        source_element_id=tx.transformer_id,
                        element_type="transformer",
                    )
                    l1 = self._acad.draw_line(
                        [p1[0], p1[1], 0.0],
                        [tx_x, tx_y + 6.5, 0.0],
                        layer="E-POWR-FEED",
                        source_element_id=tx.transformer_id,
                        element_type="transformer",
                    )
                    l2 = self._acad.draw_line(
                        [tx_x, tx_y - 6.5, 0.0],
                        [p2[0], p2[1], 0.0],
                        layer="E-POWR-FEED",
                        source_element_id=tx.transformer_id,
                        element_type="transformer",
                    )
                    handles.extend([c1["handle"], c2["handle"], l1["handle"], l2["handle"]])

            for br in sld_req.branches:
                p1 = bus_positions.get(br.from_bus)
                p2 = bus_positions.get(br.to_bus)
                if p1 and p2:
                    l_res = self._acad.draw_line(
                        [p1[0], p1[1], 0.0],
                        [p2[0], p2[1], 0.0],
                        layer="E-POWR-FEED",
                        source_element_id=br.branch_id,
                        element_type="branch",
                    )
                    handles.append(l_res["handle"])

            for brk in sld_req.breakers:
                bx, by = bus_positions.get(brk.bus_id, (40.0, 90.0))
                sw_res = self._acad.draw_polyline(
                    [
                        [bx - 2.0, by - 4.0],
                        [bx + 2.0, by - 4.0],
                        [bx + 2.0, by - 8.0],
                        [bx - 2.0, by - 8.0],
                    ],
                    closed=True,
                    layer="E-POWR-SWGR",
                    source_element_id=brk.breaker_id,
                    element_type="breaker",
                )
                handles.append(sw_res["handle"])

        for idx, gap in enumerate(sld_req.data_gaps[:10]):
            gap_text = gap if "INSUFFICIENT_DATA:" in gap or "EMPTY_STUDY" in gap else f"INSUFFICIENT_DATA:{gap}"
            g_res = self._acad.draw_text(
                gap_text,
                [12.0, 26.0 - (idx * 3.0), 0.0],
                height=1.8,
                layer="E-TEXT-ANNO",
                source_element_id=f"{study_run_id}:gap:{idx}",
                element_type="data_gap",
            )
            handles.append(g_res["handle"])

        return {
            "study_run_id": study_run_id,
            "entities_created": len(handles),
            "handles": handles,
            "verification_stamp": tb.verification_stamp if tb else "INCOMPLETE",
            "data_gaps": list(sld_req.data_gaps),
            "reconciliation_map": self._acad.reconciliation.to_list(),
            "success": True,
        }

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
            except (AcadApiError, ScreenCaptureError, ValueError) as exc:
                code = getattr(exc, "code", "INVALID_ARGUMENT" if isinstance(exc, ValueError) else "CAPTURE_FAILED")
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
