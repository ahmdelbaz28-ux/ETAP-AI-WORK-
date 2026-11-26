"""Stage 8 — Unified Chat Integration Tests (Intent -> ExecutionPlan -> CadDraftingAgent)."""

from __future__ import annotations

import pytest

from agents.models import AgentStatus, EngineeringTask, StudyType
from cad_bim.agents.cad_drafting_agent import CadDraftingAgent
from cad_bim.autocad.acad_api import AcadApi
from cad_bim.autocad.command_dispatcher import AutoCADCommandDispatcher
from engine.unified_chat_core import (
    CompositeWorkflowDAG,
    DAGStep,
    UniversalSessionContext,
    parse_chat_study_intent,
)


def test_parse_chat_intent_detects_cad_and_revit():
    sld_intent = parse_chat_study_intent("Generate SLD DXF for Substation A")
    assert sld_intent is not None
    assert sld_intent.study_type == "cad_drafting"

    revit_intent = parse_chat_study_intent("Sync Revit electrical model to ETAP")
    assert revit_intent is not None
    assert revit_intent.study_type == "cad_drafting"

    panel_intent = parse_chat_study_intent("Create panel schedule for MDB-1")
    assert panel_intent is not None
    assert panel_intent.study_type == "cad_drafting"


@pytest.mark.asyncio
async def test_composite_dag_chat_to_cad_and_bim_workflow(monkeypatch):
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)
    ctx = UniversalSessionContext(
        session_id="chat-s8-1",
        tenant_id="tenant-alpha",
        user_id="eng-1",
        project_id="substation-alpha",
        active_revision="Rev-1",
    )
    dag = CompositeWorkflowDAG(
        [
            DAGStep(step_id="step_load_flow", action="load_flow", requires_approval=False),
            DAGStep(step_id="step_sld", action="cad_drafting", depends_on=["step_load_flow"], requires_approval=False),
            DAGStep(step_id="step_revit", action="sync_revit_model", depends_on=["step_sld"], requires_approval=False),
        ]
    )
    plan = dag.prepare_execution_plan()
    assert [p["step_id"] for p in plan] == ["step_load_flow", "step_sld", "step_revit"]
    assert all(p["status"] == "READY" for p in plan)

    agent = CadDraftingAgent()
    res = await agent.execute(
        EngineeringTask(
            task_id="chat_sld_exec_1",
            description="Chat initiated detailed SLD + cable schedule",
            study_types=[StudyType.LOAD_FLOW],
            parameters={
                "action": "draw_sld_detailed",
                "study_run_id": f"{ctx.project_id}_{ctx.active_revision}",
                "study_data": {
                    "buses": [
                        {"id": "B1", "name": "11kV Incomer", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
                        {"id": "B2", "name": "0.4kV Main", "voltage_kv": 0.4, "voltage_pu": 0.99, "angle_deg": -1.0},
                    ],
                    "branches": [
                        {"id": "F1", "from_bus": "B1", "to_bus": "B2", "length_km": 0.2, "current_ka": 0.25}
                    ],
                },
            },
        )
    )
    assert res.status == AgentStatus.COMPLETED
    assert res.data["dxf_size_bytes"] > 0
    assert res.data["feeder_id_rendered"]["F1"] is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_chat_to_autocad_live_drawing(monkeypatch):
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)
    intent = parse_chat_study_intent("Draw SLD in AutoCAD for 11kV Feeder F1")
    assert intent is not None and intent.study_type == "cad_drafting"

    host_acad = AcadApi(allow_launch=True, visible_on_launch=False)
    host_acad.connect()
    host_acad.get_active_document(wait_ready_sec=30.0)
    host_acad.get_info()
    try:
        agent = CadDraftingAgent(autocad_dispatcher=AutoCADCommandDispatcher(acad_api=AcadApi(allow_launch=False)))
        res = await agent.execute(
            EngineeringTask(
                task_id="chat_live_s8",
                description="Live chat SLD draw in AutoCAD",
                study_types=[StudyType.LOAD_FLOW],
                parameters={
                    "action": "draw_sld_detailed",
                    "study_run_id": "CHAT_LIVE_S8",
                    "dispatch_desktop": True,
                    "study_data": {
                        "buses": [
                            {"id": "B1", "name": "11kV", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
                            {"id": "B2", "name": "0.4kV", "voltage_kv": 0.4, "voltage_pu": 0.98, "angle_deg": -2.0},
                        ],
                        "branches": [
                            {"id": "F1", "from_bus": "B1", "to_bus": "B2", "length_km": 0.3, "current_ka": 0.15}
                        ],
                    },
                },
            )
        )
        assert res.status == AgentStatus.COMPLETED
        assert res.data["desktop_dispatched"] is True
        assert res.data["desktop_result"]["data"]["entities_created"] > 0
    finally:
        host_acad.disconnect(quit_if_launched=True)
