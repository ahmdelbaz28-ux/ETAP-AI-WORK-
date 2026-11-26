"""cad_bim/agents/cad_drafting_agent.py — AI specialist agent for CAD drafting & BIM routing.

Conforms to AhmedETAP BaseAgent pattern. Handles SLD generation, Title Block
stamping, IEC 60364-5-52 conduit sizing, and 3D BIM payload synthesis with
strict zero-hallucination compliance.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from agents.base import BaseAgent
from agents.models import AgentResult, AgentStatus, EngineeringTask, StudyType
from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator
from cad_bim.autocad.server_preview_renderer import ServerPreviewRenderer
from cad_bim.autocad.sld_translator import SldTranslator
from cad_bim.cad_models import CableSizingItem, ConduitSizingRequest
from cad_bim.revit.bim_sync_service import bim_sync_service
from cad_bim.revit.conduit_sizer_iec import ConduitSizerIEC

logger = logging.getLogger(__name__)


class CadDraftingAgent(BaseAgent):
    """Specialist engineering agent for Single-Line Diagram drafting and BIM synthesis."""

    prompt_handle = "design_agent"

    SUPPORTED_ACTIONS: tuple[str, ...] = (
        "generate_sld",
        "dxf_export",
        "sync_bim",
        "bim_payload",
        "size_conduit",
        "conduit_fill",
        "draw_sld_detailed",
        "draw_schematic",
        "draw_protection_schematic",
        "create_panel_schedule",
        "create_cable_schedule",
        "export_dwg",
        "sync_revit_model",
        "create_conduit_layout",
    )

    def __init__(
        self,
        agent_name: str = "cad_drafting_agent",
        *,
        autocad_bridge: Any = None,
        autocad_dispatcher: Any = None,
        revit_bridge: Any = None,
        revit_sync_service: Any = None,
    ) -> None:
        super().__init__(agent_name)
        self._autocad_bridge = autocad_bridge
        self._autocad_dispatcher = autocad_dispatcher
        self._revit_bridge = revit_bridge
        self._revit_sync_service = revit_sync_service

    def _get_revit_sync_service(self) -> Any:
        if self._revit_sync_service is None:
            from cad_bim.revit.sync_service import RevitSyncService

            self._revit_sync_service = RevitSyncService()
        return self._revit_sync_service

    async def _dispatch_autocad_command(
        self,
        action: str,
        cmd_params: dict[str, Any],
        *,
        user_id: str,
        tenant_id: str,
        require_flag: bool = True,
        pipe_principal: Any = None,
        approved: bool = False,
        file_path: Optional[str] = None,
        project_root: Optional[str] = None,
    ) -> dict[str, Any]:
        """Dispatch an AutoCAD command over dispatcher or bridge with fail-closed flag guard."""
        from cad_bim.feature_flags import is_cad_feature_enabled
        from cad_bim.transport.named_pipe_protocol import PipeCommandRequest, PipeTargetSoftware

        if (
            require_flag
            and self._autocad_bridge is None
            and self._autocad_dispatcher is None
            and not (is_cad_feature_enabled("cad_desktop_bridge") and is_cad_feature_enabled("autocad_drawing"))
        ):
            return {
                "dispatched": False,
                "status": "flag_disabled",
                "reason": "Feature flag 'autocad_drawing' or 'cad_desktop_bridge' is disabled.",
            }

        req = PipeCommandRequest(
            target_software=PipeTargetSoftware.AUTOCAD,
            action=action,
            params=cmd_params,
            approved=approved,
            file_path=file_path,
            project_root=project_root,
            tenant_id=tenant_id,
        )
        if self._autocad_dispatcher is not None:
            resp = await self._autocad_dispatcher.dispatch(req)
            if hasattr(resp, "model_dump"):
                dumped = resp.model_dump()
                dumped["dispatched"] = bool(dumped.get("success", False))
                return dumped
            return {"dispatched": True, "response": resp}

        if self._autocad_bridge is not None:
            from cad_bim.transport.security import BUILTIN_ADMINISTRATORS_SID, PipeCallerPrincipal

            principal = pipe_principal
            if isinstance(principal, dict):
                principal = PipeCallerPrincipal(**principal)
            elif principal is None:
                principal = PipeCallerPrincipal(
                    username=user_id,
                    sid=BUILTIN_ADMINISTRATORS_SID,
                    is_admin=True,
                )
            resp = await self._autocad_bridge.send_command(req, principal=principal)
            if hasattr(resp, "model_dump"):
                dumped = resp.model_dump()
                dumped["dispatched"] = bool(dumped.get("success", False))
                return dumped
            return {"dispatched": True, "response": resp}

        return {
            "dispatched": False,
            "status": "desktop_unavailable",
            "reason": "No active AutoCAD pipe bridge or dispatcher configured in current session.",
        }

    def _completed_result(
        self,
        task: EngineeringTask,
        data: dict[str, Any],
        execution_time: float = 0.2,
    ) -> AgentResult:
        self.status = AgentStatus.COMPLETED
        return AgentResult(
            agent_name=self.agent_name,
            study_type=task.study_types[0] if task.study_types else StudyType.LOAD_FLOW,
            status=AgentStatus.COMPLETED,
            data=data,
            execution_time=execution_time,
        )

    def _failed_result(
        self,
        task: EngineeringTask,
        error_msg: str,
        *,
        data_gaps: Optional[list[str]] = None,
        extra_data: Optional[dict[str, Any]] = None,
    ) -> AgentResult:
        self.status = AgentStatus.FAILED
        payload: dict[str, Any] = dict(extra_data or {})
        if data_gaps is not None:
            payload["data_gaps"] = data_gaps
        return AgentResult(
            agent_name=self.agent_name,
            study_type=task.study_types[0] if task.study_types else StudyType.LOAD_FLOW,
            status=AgentStatus.FAILED,
            data=payload,
            validation_errors=[error_msg],
        )

    async def execute(self, task: EngineeringTask) -> AgentResult:
        """Execute CAD drafting or BIM synthesis task."""
        self.status = AgentStatus.RUNNING
        self.log_execution(f"Starting CAD/BIM task: {task.task_id}")

        params = task.parameters or {}
        action = params.get("action", "generate_sld")
        study_run_id = params.get("study_run_id") or task.task_id
        project_name = params.get("project_name", "AhmedETAP Substation")
        client_name = params.get("client_name", "Industrial Utility")
        study_data = params.get("study_data") or {}
        user_id = str(params.get("user_id") or "cad_drafting_agent")
        tenant_id = str(params.get("tenant_id") or "default_tenant")

        try:
            if action in ("generate_sld", "dxf_export", "draw_sld_detailed"):
                # 1. Translate study data to SLD request
                sld_req = SldTranslator.translate_study_to_sld(
                    study_run_id=study_run_id,
                    study_data=study_data,
                    project_name=project_name,
                    client_name=client_name,
                    designed_by="AhmedETAP CAD Specialist",
                )

                # 2. Generate DXF drawing with reconciliation metadata
                dxf_version = params.get("dxf_version", "R2018")
                gen = DxfCloudGenerator(dxf_version=dxf_version)
                dxf_bytes, dxf_meta = gen.generate_sld_dxf_with_metadata(sld_req)

                # 3. Render server preview PNG
                preview_png_bytes = ServerPreviewRenderer.render_dxf_to_png(dxf_bytes)

                result_data: dict[str, Any] = {
                    "action": action,
                    "study_run_id": study_run_id,
                    "dxf_size_bytes": len(dxf_bytes),
                    "preview_size_bytes": len(preview_png_bytes),
                    "buses_drawn": len(sld_req.buses),
                    "transformers_drawn": len(sld_req.transformers),
                    "branches_drawn": len(sld_req.branches),
                    "breakers_drawn": len(sld_req.breakers),
                    "is_empty_study": sld_req.is_empty_study,
                    "data_gaps": sld_req.data_gaps,
                    "assumptions": sld_req.assumptions,
                    "entity_count": dxf_meta["entity_count"],
                    "feeder_id_rendered": dxf_meta["feeder_id_rendered"],
                    "reconciliation": dxf_meta["reconciliation"],
                    "verification_stamp": dxf_meta["verification_stamp"],
                }

                if action == "draw_sld_detailed" and params.get("dispatch_desktop"):
                    desktop_res = await self._dispatch_autocad_command(
                        "draw_sld",
                        {
                            **(study_data if isinstance(study_data, dict) else {}),
                            "study_run_id": study_run_id,
                            "project_name": project_name,
                            "client_name": client_name,
                        },
                        user_id=user_id,
                        tenant_id=tenant_id,
                        require_flag=bool(params.get("require_flag", True)),
                        pipe_principal=params.get("pipe_principal"),
                    )
                    if desktop_res.get("status") == "flag_disabled":
                        return self._failed_result(
                            task,
                            str(desktop_res["reason"]),
                            extra_data={"reason": "flag_disabled", "action": action},
                        )
                    result_data["desktop_dispatched"] = bool(desktop_res.get("dispatched", False))
                    result_data["desktop_result"] = desktop_res

                return self._completed_result(task, result_data, execution_time=0.5)

            elif action in ("sync_bim", "bim_payload"):
                standard = params.get("standard", "IEC")
                bim_payload = bim_sync_service.translate_study_to_bim(
                    study_run_id=study_run_id,
                    study_data=study_data,
                    project_name=project_name,
                    standard=standard,
                )

                return self._completed_result(
                    task,
                    {
                        "action": action,
                        "study_run_id": study_run_id,
                        "bim_elements_count": len(bim_payload.elements),
                        "bim_payload": bim_payload.model_dump(),
                    },
                    execution_time=0.3,
                )

            elif action in ("size_conduit", "conduit_fill"):
                cables_raw = params.get("cables") or []
                if not cables_raw:
                    return self._failed_result(
                        task,
                        "INSUFFICIENT_DATA:cables — explicit cable sizing inputs required.",
                        data_gaps=["INSUFFICIENT_DATA:cables"],
                    )
                cables = [CableSizingItem(**c) for c in cables_raw]
                req = ConduitSizingRequest(
                    cables=cables,
                    conduit_type=params.get("conduit_type", "PVC_RIGID"),
                    standard=params.get("standard", "IEC"),
                )
                sizing_res = ConduitSizerIEC.size_conduit(req)

                return self._completed_result(
                    task,
                    {"action": action, "sizing_result": sizing_res.model_dump()},
                    execution_time=0.1,
                )

            elif action in ("draw_schematic", "draw_protection_schematic"):
                return await self._execute_protection_schematic(
                    task, action, study_run_id, study_data, params, user_id, tenant_id
                )

            elif action == "create_panel_schedule":
                return await self._execute_panel_schedule(
                    task, study_run_id, project_name, params, study_data, user_id, tenant_id
                )

            elif action == "create_cable_schedule":
                return await self._execute_cable_schedule(
                    task, study_run_id, project_name, params, study_data, user_id, tenant_id
                )

            elif action == "export_dwg":
                return await self._execute_export_dwg(
                    task, study_run_id, project_name, client_name, study_data, params, user_id, tenant_id
                )

            elif action == "sync_revit_model":
                return await self._execute_sync_revit_model(
                    task, study_run_id, project_name, study_data, params
                )

            elif action == "create_conduit_layout":
                return await self._execute_conduit_layout(task, study_run_id, params)

            else:
                return self._failed_result(
                    task,
                    f"Unsupported CAD drafting action: '{action}'.",
                )

        except Exception as e:
            logger.exception("CadDraftingAgent execution error: %s", e)
            return self._failed_result(task, f"CadDraftingAgent failed with error: {str(e)}")

    async def _execute_protection_schematic(
        self,
        task: EngineeringTask,
        action: str,
        study_run_id: str,
        study_data: dict[str, Any],
        params: dict[str, Any],
        user_id: str,
        tenant_id: str,
    ) -> AgentResult:
        relays = list(params.get("relays") or study_data.get("relays") or [])
        breakers = list(params.get("breakers") or study_data.get("breakers") or [])
        elements = list(params.get("schematic_elements") or [])
        buses = list(params.get("buses") or study_data.get("buses") or [])

        if not (relays or breakers or elements or buses):
            return self._failed_result(
                task,
                "INSUFFICIENT_DATA:schematic_elements — explicit relays, breakers, or schematic elements required.",
                data_gaps=["INSUFFICIENT_DATA:schematic_elements"],
            )

        data_gaps: list[str] = []
        draw_commands: list[dict[str, Any]] = [
            {"action": "create_layer", "params": {"name": "E-POWR-PROT", "color": 1}},
            {"action": "create_layer", "params": {"name": "E-POWR-CTRL", "color": 5}},
        ]
        x_cursor = 20.0
        for idx, relay in enumerate(relays):
            rid = str(relay.get("id") or relay.get("relay_id") or f"RLY-{idx + 1}")
            ansi_code = relay.get("ansi_code") or relay.get("function")
            if not ansi_code:
                data_gaps.append(f"{rid}:INSUFFICIENT_DATA:ansi_code")
            draw_commands.append(
                {
                    "action": "draw_circle",
                    "params": {
                        "center": [x_cursor, 60.0, 0.0],
                        "radius": 3.5,
                        "layer": "E-POWR-PROT",
                        "source_element_id": rid,
                        "element_type": "relay",
                    },
                }
            )
            label = f"{rid} ({ansi_code})" if ansi_code else f"{rid} [UNSPECIFIED]"
            draw_commands.append(
                {
                    "action": "draw_text",
                    "params": {
                        "text": label,
                        "insertion_point": [x_cursor - 3.0, 54.0, 0.0],
                        "height": 1.8,
                        "layer": "E-TEXT-ANNO",
                        "source_element_id": rid,
                        "element_type": "relay",
                    },
                }
            )
            x_cursor += 25.0

        for idx, brk in enumerate(breakers):
            bid = str(brk.get("breaker_id") or brk.get("id") or f"CB-{idx + 1}")
            draw_commands.append(
                {
                    "action": "draw_line",
                    "params": {
                        "start_point": [20.0 + idx * 25.0, 63.5, 0.0],
                        "end_point": [20.0 + idx * 25.0, 78.0, 0.0],
                        "layer": "E-POWR-CTRL",
                        "source_element_id": bid,
                        "element_type": "trip_circuit",
                    },
                }
            )

        desktop_results: list[dict[str, Any]] = []
        if params.get("dispatch_desktop") or self._autocad_dispatcher is not None or self._autocad_bridge is not None:
            for cmd in draw_commands:
                desktop_results.append(
                    await self._dispatch_autocad_command(
                        cmd["action"],
                        cmd["params"],
                        user_id=user_id,
                        tenant_id=tenant_id,
                        require_flag=bool(params.get("require_flag", True)),
                    )
                )
                if desktop_results[-1].get("status") == "flag_disabled":
                    return self._failed_result(
                        task,
                        str(desktop_results[-1]["reason"]),
                        extra_data={"reason": "flag_disabled", "action": action},
                    )

        return self._completed_result(
            task,
            {
                "action": action,
                "study_run_id": study_run_id,
                "relays_count": len(relays),
                "breakers_count": len(breakers),
                "commands_planned": len(draw_commands),
                "draw_commands": draw_commands,
                "desktop_results": desktop_results,
                "desktop_dispatched": any(r.get("dispatched") for r in desktop_results),
                "data_gaps": data_gaps,
            },
            execution_time=0.2,
        )

    async def _execute_panel_schedule(
        self,
        task: EngineeringTask,
        study_run_id: str,
        project_name: str,
        params: dict[str, Any],
        study_data: dict[str, Any],
        user_id: str,
        tenant_id: str,
    ) -> AgentResult:
        circuits = list(params.get("circuits") or study_data.get("circuits") or [])
        panels = list(params.get("panels") or study_data.get("panels") or [])
        if not circuits and panels:
            for p in panels:
                circuits.extend(p.get("circuits") or [])
        if not circuits:
            return self._failed_result(
                task,
                "INSUFFICIENT_DATA:circuits — explicit panel circuits required.",
                data_gaps=["INSUFFICIENT_DATA:circuits"],
            )

        panel_name = str(params.get("panel_name") or (panels[0].get("name") if panels else "MDB-1"))
        data_gaps: list[str] = []
        rows: list[dict[str, Any]] = []
        total_kva = 0.0
        draw_commands: list[dict[str, Any]] = [
            {"action": "create_layer", "params": {"name": "E-TEXT-ANNO", "color": 7}},
            {
                "action": "draw_text",
                "params": {
                    "text": f"PANEL SCHEDULE: {panel_name} ({project_name})",
                    "insertion_point": [10.0, 200.0, 0.0],
                    "height": 2.5,
                    "layer": "E-TEXT-ANNO",
                    "source_element_id": panel_name,
                    "element_type": "panel_schedule",
                },
            },
        ]

        for idx, ckt in enumerate(circuits):
            cid = str(ckt.get("circuit_id") or ckt.get("id") or f"CKT-{idx + 1}")
            load_kva = ckt.get("load_kva")
            breaker_a = ckt.get("breaker_amps") or ckt.get("breaker_a")
            if load_kva is None:
                data_gaps.append(f"{cid}:INSUFFICIENT_DATA:load_kva")
            else:
                total_kva += float(load_kva)
            if breaker_a is None:
                data_gaps.append(f"{cid}:INSUFFICIENT_DATA:breaker_amps")
            row = {
                "circuit_id": cid,
                "description": ckt.get("description") or "Unspecified Load",
                "load_kva": float(load_kva) if load_kva is not None else None,
                "breaker_amps": float(breaker_a) if breaker_a is not None else None,
                "phase": ckt.get("phase"),
            }
            rows.append(row)
            draw_commands.append(
                {
                    "action": "draw_text",
                    "params": {
                        "text": f"{cid} | {row['description']} | {row['load_kva']} kVA | {row['breaker_amps']} A",
                        "insertion_point": [10.0, 192.0 - (idx * 5.0), 0.0],
                        "height": 1.8,
                        "layer": "E-TEXT-ANNO",
                        "source_element_id": cid,
                        "element_type": "panel_circuit",
                    },
                }
            )

        desktop_results: list[dict[str, Any]] = []
        if params.get("dispatch_desktop") or self._autocad_dispatcher is not None or self._autocad_bridge is not None:
            for cmd in draw_commands:
                res = await self._dispatch_autocad_command(
                    cmd["action"],
                    cmd["params"],
                    user_id=user_id,
                    tenant_id=tenant_id,
                    require_flag=bool(params.get("require_flag", True)),
                )
                desktop_results.append(res)
                if res.get("status") == "flag_disabled":
                    return self._failed_result(
                        task,
                        str(res["reason"]),
                        extra_data={"reason": "flag_disabled", "action": "create_panel_schedule"},
                    )

        return self._completed_result(
            task,
            {
                "action": "create_panel_schedule",
                "study_run_id": study_run_id,
                "panel_name": panel_name,
                "circuits_count": len(rows),
                "total_connected_kva": round(total_kva, 3),
                "rows": rows,
                "data_gaps": data_gaps,
                "draw_commands": draw_commands,
                "desktop_dispatched": any(r.get("dispatched") for r in desktop_results),
            },
        )

    async def _execute_cable_schedule(
        self,
        task: EngineeringTask,
        study_run_id: str,
        project_name: str,
        params: dict[str, Any],
        study_data: dict[str, Any],
        user_id: str,
        tenant_id: str,
    ) -> AgentResult:
        cables = list(params.get("cables") or study_data.get("cables") or [])
        if not cables:
            return self._failed_result(
                task,
                "INSUFFICIENT_DATA:cables — explicit cable schedule entries required.",
                data_gaps=["INSUFFICIENT_DATA:cables"],
            )

        data_gaps: list[str] = []
        rows: list[dict[str, Any]] = []
        draw_commands: list[dict[str, Any]] = [
            {
                "action": "draw_text",
                "params": {
                    "text": f"CABLE SCHEDULE: {project_name}",
                    "insertion_point": [10.0, 180.0, 0.0],
                    "height": 2.5,
                    "layer": "E-TEXT-ANNO",
                    "source_element_id": study_run_id,
                    "element_type": "cable_schedule",
                },
            }
        ]
        for idx, cbl in enumerate(cables):
            cid = str(cbl.get("cable_id") or cbl.get("id") or f"CBL-{idx + 1}")
            size_mm2 = cbl.get("size_mm2") or cbl.get("cross_section_mm2")
            length_m = cbl.get("length_m")
            if size_mm2 is None:
                data_gaps.append(f"{cid}:INSUFFICIENT_DATA:size_mm2")
            if length_m is None:
                data_gaps.append(f"{cid}:INSUFFICIENT_DATA:length_m")
            row = {
                "cable_id": cid,
                "from_bus": cbl.get("from_bus"),
                "to_bus": cbl.get("to_bus"),
                "size_mm2": float(size_mm2) if size_mm2 is not None else None,
                "cores": cbl.get("cores"),
                "length_m": float(length_m) if length_m is not None else None,
            }
            rows.append(row)
            draw_commands.append(
                {
                    "action": "draw_text",
                    "params": {
                        "text": f"{cid} | {row['from_bus']}->{row['to_bus']} | {row['size_mm2']} mm2 | {row['length_m']} m",
                        "insertion_point": [10.0, 172.0 - (idx * 5.0), 0.0],
                        "height": 1.8,
                        "layer": "E-TEXT-ANNO",
                        "source_element_id": cid,
                        "element_type": "cable",
                    },
                }
            )

        desktop_results: list[dict[str, Any]] = []
        if params.get("dispatch_desktop") or self._autocad_dispatcher is not None or self._autocad_bridge is not None:
            for cmd in draw_commands:
                res = await self._dispatch_autocad_command(
                    cmd["action"],
                    cmd["params"],
                    user_id=user_id,
                    tenant_id=tenant_id,
                    require_flag=bool(params.get("require_flag", True)),
                )
                desktop_results.append(res)
                if res.get("status") == "flag_disabled":
                    return self._failed_result(
                        task,
                        str(res["reason"]),
                        extra_data={"reason": "flag_disabled", "action": "create_cable_schedule"},
                    )

        return self._completed_result(
            task,
            {
                "action": "create_cable_schedule",
                "study_run_id": study_run_id,
                "cables_count": len(rows),
                "rows": rows,
                "data_gaps": data_gaps,
                "draw_commands": draw_commands,
                "desktop_dispatched": any(r.get("dispatched") for r in desktop_results),
            },
        )

    async def _execute_export_dwg(
        self,
        task: EngineeringTask,
        study_run_id: str,
        project_name: str,
        client_name: str,
        study_data: dict[str, Any],
        params: dict[str, Any],
        user_id: str,
        tenant_id: str,
    ) -> AgentResult:
        output_path = params.get("output_path")
        if not output_path:
            return self._failed_result(
                task,
                "INSUFFICIENT_DATA:output_path — explicit DWG output_path required.",
                data_gaps=["INSUFFICIENT_DATA:output_path"],
            )

        sld_req = SldTranslator.translate_study_to_sld(
            study_run_id=study_run_id,
            study_data=study_data,
            project_name=project_name,
            client_name=client_name,
            designed_by="AhmedETAP CAD Specialist",
        )
        gen = DxfCloudGenerator(dxf_version=params.get("dxf_version", "R2018"))
        dxf_bytes, dxf_meta = gen.generate_sld_dxf_with_metadata(sld_req)

        desktop_res = await self._dispatch_autocad_command(
            "save_as",
            {"filepath": str(output_path), "file_path": str(output_path), "file_format": "dwg"},
            user_id=user_id,
            tenant_id=tenant_id,
            require_flag=bool(params.get("require_flag", True)),
            approved=bool(params.get("approved", False)),
            file_path=str(output_path),
            project_root=str(params["project_root"]) if params.get("project_root") else None,
        )
        if desktop_res.get("status") == "flag_disabled":
            return self._failed_result(
                task,
                str(desktop_res["reason"]),
                extra_data={
                    "reason": "flag_disabled",
                    "action": "export_dwg",
                    "dxf_fallback_bytes": len(dxf_bytes),
                },
            )

        return self._completed_result(
            task,
            {
                "action": "export_dwg",
                "study_run_id": study_run_id,
                "output_path": str(output_path),
                "dxf_fallback_bytes": len(dxf_bytes),
                "verification_stamp": dxf_meta["verification_stamp"],
                "desktop_dispatched": bool(desktop_res.get("dispatched", False)),
                "desktop_result": desktop_res,
            },
        )

    async def _execute_sync_revit_model(
        self,
        task: EngineeringTask,
        study_run_id: str,
        project_name: str,
        study_data: dict[str, Any],
        params: dict[str, Any],
    ) -> AgentResult:
        from cad_bim.feature_flags import is_cad_feature_enabled
        from cad_bim.revit.dto import RevitElementDTO, RevitProjectDTO

        require_flag = bool(params.get("require_flag", True))
        if require_flag and self._revit_sync_service is None and not is_cad_feature_enabled("revit_sync"):
            return self._failed_result(
                task,
                "Feature flag 'revit_sync' is disabled (fail-closed).",
                extra_data={"reason": "flag_disabled", "action": "sync_revit_model"},
            )

        raw_elements = params.get("elements")
        if raw_elements:
            project_dto = RevitProjectDTO(
                project_id=str(params.get("project_id") or study_run_id),
                project_name=project_name,
                revit_file_path=params.get("file_path") or params.get("revit_file_path"),
            )
            dto_elements = [
                el if isinstance(el, RevitElementDTO) else RevitElementDTO(**el)
                for el in raw_elements
            ]
            svc = self._get_revit_sync_service()
            sync_status = await svc.sync_project(project_dto, elements=dto_elements)
            return self._completed_result(
                task,
                {
                    "action": "sync_revit_model",
                    "study_run_id": study_run_id,
                    "sync_status": sync_status.model_dump(mode="json"),
                    "synced_elements": sync_status.successful_elements,
                    "failed_elements": sync_status.failed_elements,
                    "unsupported_elements": sync_status.unsupported_elements,
                    "fidelity": sync_status.fidelity,
                },
                execution_time=0.3,
            )

        if study_data:
            bim_payload = bim_sync_service.translate_study_to_bim(
                study_run_id=study_run_id,
                study_data=study_data,
                project_name=project_name,
                standard=str(params.get("standard") or "IEC"),
            )
            return self._completed_result(
                task,
                {
                    "action": "sync_revit_model",
                    "study_run_id": study_run_id,
                    "bim_elements_count": len(bim_payload.elements),
                    "bim_payload": bim_payload.model_dump(),
                    "verification_stamp": bim_payload.verification_stamp,
                },
                execution_time=0.3,
            )

        return self._failed_result(
            task,
            "INSUFFICIENT_DATA:revit_elements_or_study_data — explicit Revit elements or study_data required.",
            data_gaps=["INSUFFICIENT_DATA:revit_elements_or_study_data"],
        )

    async def _execute_conduit_layout(
        self,
        task: EngineeringTask,
        study_run_id: str,
        params: dict[str, Any],
    ) -> AgentResult:
        runs = list(params.get("runs") or [])
        if not runs and params.get("cables"):
            runs = [
                {
                    "run_id": params.get("run_id") or "CONDUIT-RUN-1",
                    "start": params.get("start") or [0.0, 0.0, 3.0],
                    "end": params.get("end") or [10.0, 0.0, 3.0],
                    "cables": params["cables"],
                    "conduit_type": params.get("conduit_type", "PVC_RIGID"),
                    "standard": params.get("standard", "IEC"),
                }
            ]
        if not runs:
            return self._failed_result(
                task,
                "INSUFFICIENT_DATA:conduit_runs — explicit conduit runs with cables and coordinates required.",
                data_gaps=["INSUFFICIENT_DATA:conduit_runs"],
            )

        layout_runs: list[dict[str, Any]] = []
        data_gaps: list[str] = []
        for idx, run in enumerate(runs):
            rid = str(run.get("run_id") or f"CONDUIT-RUN-{idx + 1}")
            cables_raw = run.get("cables") or []
            start = run.get("start")
            end = run.get("end")
            if not cables_raw:
                data_gaps.append(f"{rid}:INSUFFICIENT_DATA:cables")
                continue
            if not start or not end:
                data_gaps.append(f"{rid}:INSUFFICIENT_DATA:coordinates")
                continue
            cables = [CableSizingItem(**c) for c in cables_raw]
            req = ConduitSizingRequest(
                cables=cables,
                conduit_type=run.get("conduit_type", "PVC_RIGID"),
                standard=run.get("standard", "IEC"),
            )
            sizing_res = ConduitSizerIEC.size_conduit(req)
            layout_runs.append(
                {
                    "run_id": rid,
                    "start": [float(v) for v in start],
                    "end": [float(v) for v in end],
                    "sizing": sizing_res.model_dump(),
                }
            )

        if not layout_runs:
            return self._failed_result(
                task,
                "INSUFFICIENT_DATA:conduit_layout — no complete conduit runs supplied.",
                data_gaps=data_gaps or ["INSUFFICIENT_DATA:conduit_layout"],
            )

        return self._completed_result(
            task,
            {
                "action": "create_conduit_layout",
                "study_run_id": study_run_id,
                "runs_count": len(layout_runs),
                "layout_runs": layout_runs,
                "data_gaps": data_gaps,
            },
            execution_time=0.2,
        )
