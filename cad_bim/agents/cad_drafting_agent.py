"""cad_bim/agents/cad_drafting_agent.py — AI specialist agent for CAD drafting & BIM routing.

Conforms to AhmedETAP BaseAgent pattern. Handles SLD generation, Title Block
stamping, IEC 60364-5-52 conduit sizing, and 3D BIM payload synthesis with
strict zero-hallucination compliance.
"""

from __future__ import annotations

import logging
from typing import Any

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

    def __init__(self, agent_name: str = "cad_drafting_agent") -> None:
        super().__init__(agent_name)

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

        try:
            if action in ("generate_sld", "dxf_export"):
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

                self.status = AgentStatus.COMPLETED
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=task.study_types[0] if task.study_types else StudyType.LOAD_FLOW,
                    status=AgentStatus.COMPLETED,
                    data={
                        "action": action,
                        "study_run_id": study_run_id,
                        "dxf_size_bytes": len(dxf_bytes),
                        "preview_size_bytes": len(preview_png_bytes),
                        "buses_drawn": len(sld_req.buses),
                        "transformers_drawn": len(sld_req.transformers),
                        "branches_drawn": len(sld_req.branches),
                        "is_empty_study": sld_req.is_empty_study,
                        "data_gaps": sld_req.data_gaps,
                        "assumptions": sld_req.assumptions,
                        "entity_count": dxf_meta["entity_count"],
                        "feeder_id_rendered": dxf_meta["feeder_id_rendered"],
                        "reconciliation": dxf_meta["reconciliation"],
                        "verification_stamp": dxf_meta["verification_stamp"],
                    },
                    execution_time=0.5,
                )

            elif action in ("sync_bim", "bim_payload"):
                standard = params.get("standard", "IEC")
                bim_payload = bim_sync_service.translate_study_to_bim(
                    study_run_id=study_run_id,
                    study_data=study_data,
                    project_name=project_name,
                    standard=standard,
                )

                self.status = AgentStatus.COMPLETED
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=task.study_types[0] if task.study_types else StudyType.LOAD_FLOW,
                    status=AgentStatus.COMPLETED,
                    data={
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
                    self.status = AgentStatus.FAILED
                    return AgentResult(
                        agent_name=self.agent_name,
                        study_type=task.study_types[0] if task.study_types else StudyType.LOAD_FLOW,
                        status=AgentStatus.FAILED,
                        data={"data_gaps": ["INSUFFICIENT_DATA:cables"]},
                        validation_errors=["INSUFFICIENT_DATA:cables — explicit cable sizing inputs required."],
                    )
                cables = [CableSizingItem(**c) for c in cables_raw]
                req = ConduitSizingRequest(
                    cables=cables,
                    conduit_type=params.get("conduit_type", "PVC_RIGID"),
                    standard=params.get("standard", "IEC"),
                )
                sizing_res = ConduitSizerIEC.size_conduit(req)

                self.status = AgentStatus.COMPLETED
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=task.study_types[0] if task.study_types else StudyType.LOAD_FLOW,
                    status=AgentStatus.COMPLETED,
                    data={
                        "action": action,
                        "sizing_result": sizing_res.model_dump(),
                    },
                    execution_time=0.1,
                )

            else:
                self.status = AgentStatus.FAILED
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=task.study_types[0] if task.study_types else StudyType.LOAD_FLOW,
                    status=AgentStatus.FAILED,
                    data={},
                    validation_errors=[f"Unsupported CAD drafting action: '{action}'."],
                )

        except Exception as e:
            logger.exception("CadDraftingAgent execution error: %s", e)
            self.status = AgentStatus.FAILED
            return AgentResult(
                agent_name=self.agent_name,
                study_type=task.study_types[0] if task.study_types else StudyType.LOAD_FLOW,
                status=AgentStatus.FAILED,
                data={},
                validation_errors=[f"CadDraftingAgent failed with error: {str(e)}"],
            )
