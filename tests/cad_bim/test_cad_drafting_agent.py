"""Stage 8 — Verification suite for expanded CadDraftingAgent actions."""

from __future__ import annotations

import os
from unittest.mock import MagicMock

import pytest

from agents.models import AgentStatus, EngineeringTask, StudyType
from cad_bim.agents.cad_drafting_agent import CadDraftingAgent
from cad_bim.autocad.acad_api import AcadApi
from cad_bim.autocad.command_dispatcher import AutoCADCommandDispatcher


def _sample_study_data() -> dict:
    return {
        "buses": [
            {"id": "BUS-MV", "name": "11kV Main", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
            {"id": "BUS-LV", "name": "0.4kV MCC", "voltage_kv": 0.4, "voltage_pu": 0.99, "angle_deg": -1.5},
        ],
        "transformers": [
            {
                "id": "TX-1",
                "from_bus": "BUS-MV",
                "to_bus": "BUS-LV",
                "rating_mva": 1.6,
                "primary_kv": 11.0,
                "secondary_kv": 0.4,
            }
        ],
        "branches": [
            {"id": "FDR-1", "from_bus": "BUS-MV", "to_bus": "BUS-LV", "length_km": 0.25, "current_ka": 0.21}
        ],
        "breakers": [
            {"breaker_id": "CB-1", "bus_id": "BUS-MV", "rating_ka": 25.0}
        ],
        "relays": [
            {"id": "RLY-51", "ansi_code": "50/51"},
            {"id": "RLY-87T", "ansi_code": "87T"},
        ],
    }


def _mock_acad_com() -> AcadApi:
    doc = MagicMock()
    ms = MagicMock()
    ms.AddLine.side_effect = lambda s, e: MagicMock(Handle="H_LINE")
    ms.AddLightWeightPolyline.side_effect = lambda pts: MagicMock(Handle="H_PL")
    ms.AddCircle.side_effect = lambda c, r: MagicMock(Handle="H_CIR")
    ms.AddText.side_effect = lambda txt, p, h: MagicMock(Handle="H_TXT")
    ms.AddMText.side_effect = lambda p, w, txt: MagicMock(Handle="H_MTXT")
    layer_obj = MagicMock()
    doc.Layers.Add.return_value = layer_obj
    doc.ModelSpace = ms
    doc.Name = "Stage8_Test.dwg"
    acad = AcadApi(app_instance=MagicMock(ActiveDocument=doc, Version="24.0"))
    return acad


@pytest.mark.asyncio
async def test_draw_sld_detailed_with_dispatcher(monkeypatch):
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)
    dispatcher = AutoCADCommandDispatcher(acad_api=_mock_acad_com())
    agent = CadDraftingAgent(autocad_dispatcher=dispatcher)

    res = await agent.execute(
        EngineeringTask(
            task_id="t_sld_det_1",
            description="Draw detailed SLD",
            study_types=[StudyType.LOAD_FLOW],
            parameters={
                "action": "draw_sld_detailed",
                "study_run_id": "STUDY_S8_SLD",
                "study_data": _sample_study_data(),
                "dispatch_desktop": True,
            },
        )
    )
    assert res.status == AgentStatus.COMPLETED
    assert res.data["dxf_size_bytes"] > 0
    assert res.data["desktop_dispatched"] is True
    assert res.data["desktop_result"]["success"] is True


@pytest.mark.asyncio
async def test_draw_protection_schematic_and_fail_closed():
    dispatcher = AutoCADCommandDispatcher(acad_api=_mock_acad_com())
    agent = CadDraftingAgent(autocad_dispatcher=dispatcher)

    # Empty fails closed
    empty_res = await agent.execute(
        EngineeringTask(
            task_id="t_prot_empty",
            description="Empty schematic",
            study_types=[StudyType.PROTECTION_COORDINATION],
            parameters={"action": "draw_protection_schematic", "study_data": {}},
        )
    )
    assert empty_res.status == AgentStatus.FAILED
    assert "INSUFFICIENT_DATA:schematic_elements" in empty_res.data["data_gaps"]

    # Explicit relays + breakers succeeds
    ok_res = await agent.execute(
        EngineeringTask(
            task_id="t_prot_ok",
            description="Protection schematic",
            study_types=[StudyType.PROTECTION_COORDINATION],
            parameters={
                "action": "draw_protection_schematic",
                "study_data": _sample_study_data(),
                "dispatch_desktop": True,
                "require_flag": False,
            },
        )
    )
    assert ok_res.status == AgentStatus.COMPLETED
    assert ok_res.data["relays_count"] == 2
    assert ok_res.data["desktop_dispatched"] is True


@pytest.mark.asyncio
async def test_create_panel_and_cable_schedules():
    dispatcher = AutoCADCommandDispatcher(acad_api=_mock_acad_com())
    agent = CadDraftingAgent(autocad_dispatcher=dispatcher)

    panel_res = await agent.execute(
        EngineeringTask(
            task_id="t_panel_1",
            description="Create panel schedule",
            study_types=[StudyType.LOAD_FLOW],
            parameters={
                "action": "create_panel_schedule",
                "panel_name": "LP-1",
                "circuits": [
                    {"circuit_id": "C1", "description": "Lighting", "load_kva": 12.5, "breaker_amps": 32},
                    {"circuit_id": "C2", "description": "HVAC", "load_kva": 45.0, "breaker_amps": 100},
                ],
                "require_flag": False,
            },
        )
    )
    assert panel_res.status == AgentStatus.COMPLETED
    assert panel_res.data["total_connected_kva"] == 57.5
    assert panel_res.data["circuits_count"] == 2

    cable_res = await agent.execute(
        EngineeringTask(
            task_id="t_cable_1",
            description="Create cable schedule",
            study_types=[StudyType.CABLE_SIZING],
            parameters={
                "action": "create_cable_schedule",
                "cables": [
                    {"cable_id": "CBL-1", "from_bus": "BUS-MV", "to_bus": "BUS-LV", "size_mm2": 95, "length_m": 120},
                ],
                "require_flag": False,
            },
        )
    )
    assert cable_res.status == AgentStatus.COMPLETED
    assert cable_res.data["cables_count"] == 1
    assert cable_res.data["data_gaps"] == []


@pytest.mark.asyncio
async def test_export_dwg_and_sync_revit_model_flag_guards(monkeypatch, tmp_path):
    # Fail closed when flags are False and no mocked service injected
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: False)
    agent = CadDraftingAgent()

    dwg_fail = await agent.execute(
        EngineeringTask(
            task_id="t_dwg_fail",
            description="Export DWG disabled",
            study_types=[StudyType.LOAD_FLOW],
            parameters={
                "action": "export_dwg",
                "output_path": str(tmp_path / "out.dwg"),
                "study_data": _sample_study_data(),
            },
        )
    )
    assert dwg_fail.status == AgentStatus.FAILED
    assert dwg_fail.data["reason"] == "flag_disabled"

    revit_fail = await agent.execute(
        EngineeringTask(
            task_id="t_revit_fail",
            description="Sync Revit disabled",
            study_types=[StudyType.LOAD_FLOW],
            parameters={"action": "sync_revit_model", "elements": []},
        )
    )
    assert revit_fail.status == AgentStatus.FAILED
    assert revit_fail.data["reason"] == "flag_disabled"

    # Now enable flag and verify real Stage 7 RevitSyncService integration
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)
    revit_ok = await agent.execute(
        EngineeringTask(
            task_id="t_revit_ok",
            description="Sync Revit model",
            study_types=[StudyType.LOAD_FLOW],
            parameters={
                "action": "sync_revit_model",
                "project_id": "proj_s8",
                "elements": [
                    {
                        "id": "revit-xfmr-1",
                        "category": "Transformers",
                        "family_name": "Dry Type Transformer",
                        "type_name": "1600kVA",
                        "name": "TX-1",
                        "parameters": {"Power": 1600.0},
                    }
                ],
            },
        )
    )
    assert revit_ok.status == AgentStatus.COMPLETED
    assert revit_ok.data["synced_elements"] == 1


@pytest.mark.asyncio
async def test_create_conduit_layout():
    agent = CadDraftingAgent()
    res = await agent.execute(
        EngineeringTask(
            task_id="t_conduit_1",
            description="Create conduit layout",
            study_types=[StudyType.CABLE_SIZING],
            parameters={
                "action": "create_conduit_layout",
                "runs": [
                    {
                        "run_id": "RUN-A",
                        "start": [0.0, 0.0, 3.0],
                        "end": [15.0, 0.0, 3.0],
                        "cables": [
                            {"cable_id": "C1", "cross_section_mm2": 50.0, "outer_diameter_mm": 18.5, "quantity": 3}
                        ],
                    }
                ],
            },
        )
    )
    assert res.status == AgentStatus.COMPLETED
    assert res.data["runs_count"] == 1
    assert res.data["layout_runs"][0]["sizing"]["is_compliant"] is True


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cad_drafting_agent_live_autocad_integration(monkeypatch, tmp_path):
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)
    host_acad = AcadApi(allow_launch=True, visible_on_launch=False)
    host_acad.connect()
    host_acad.get_active_document(wait_ready_sec=25.0)
    try:
        dispatcher = AutoCADCommandDispatcher(acad_api=AcadApi(allow_launch=False))
        agent = CadDraftingAgent(autocad_dispatcher=dispatcher)
        res = await agent.execute(
            EngineeringTask(
                task_id="t_live_acad_s8",
                description="Live AutoCAD SLD via CadDraftingAgent",
                study_types=[StudyType.LOAD_FLOW],
                parameters={
                    "action": "draw_sld_detailed",
                    "study_run_id": "STUDY_LIVE_S8",
                    "study_data": _sample_study_data(),
                    "dispatch_desktop": True,
                },
            )
        )
        assert res.status == AgentStatus.COMPLETED
        assert res.data["desktop_dispatched"] is True
        assert res.data["desktop_result"]["data"]["entities_created"] > 0

        dwg_path = os.path.abspath(str(tmp_path / "stage8_live.dwg"))
        dwg_res = await agent.execute(
            EngineeringTask(
                task_id="t_live_dwg_s8",
                description="Live DWG save",
                study_types=[StudyType.LOAD_FLOW],
                parameters={
                    "action": "export_dwg",
                    "study_run_id": "STUDY_LIVE_S8",
                    "study_data": _sample_study_data(),
                    "output_path": dwg_path,
                    "project_root": str(tmp_path),
                    "approved": True,
                },
            )
        )
        assert dwg_res.status == AgentStatus.COMPLETED
        assert dwg_res.data["desktop_dispatched"] is True
    finally:
        host_acad.disconnect(quit_if_launched=True)
