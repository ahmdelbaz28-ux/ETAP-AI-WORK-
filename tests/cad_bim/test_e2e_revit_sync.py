"""Stage 10 E2E — Revit Extraction -> 69-Category Mapper -> M-1 Registry -> BimSync -> Conduit Layout."""

from __future__ import annotations

import platform

import pytest

from agents.models import AgentStatus, EngineeringTask, StudyType
from cad_bim.agents.cad_drafting_agent import CadDraftingAgent
from cad_bim.revit.category_mapper import CATEGORY_TO_MODEL_MAP, CategoryMapper, ETAPModelType
from cad_bim.revit.dto import RevitElementDTO, RevitProjectDTO
from cad_bim.revit.sync_service import RevitSyncService
from cad_bim.truth import ExportFidelity


@pytest.mark.asyncio
async def test_e2e_revit_69_category_sync_and_conduit_sizing(monkeypatch):
    """Verify full offline Revit BIM sync workflow, idempotency, fidelity, and IEC conduit layout."""
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)

    mapper = CategoryMapper()
    assert len(CATEGORY_TO_MODEL_MAP) == 69

    revit_elements = [
        RevitElementDTO(
            id="rev-bus-100",
            category="Switchgear",
            family_name="MV Metalclad",
            type_name="11kV 2500A",
            name="SWGR-11KV",
            parameters={"VoltageRating": 11000.0, "CurrentRating": 2500.0, "ShortCircuitRating": 31.5},
            location={"x": 0.0, "y": 0.0, "z": 0.0},
        ),
        RevitElementDTO(
            id="rev-tx-100",
            category="Transformers",
            family_name="Cast Resin",
            type_name="2000kVA",
            name="TX-MAIN",
            parameters={
                "VoltageRating": 11000.0,
                "PowerRating": 2000000.0,
                "Efficiency": 98.5,
                "Impedance": 6.0,
            },
            location={"x": 4.0, "y": 0.0, "z": 0.0},
        ),
        RevitElementDTO(
            id="rev-cnd-100",
            category="Conduit",
            family_name="Rigid PVC",
            type_name="110mm",
            name="CND-FDR-01",
            parameters={"Voltage": 400.0, "Power": 100000.0, "ModelNumber": "PVC-110", "Length": 45.0},
            location={"x": 8.0, "y": 0.0, "z": 3.0},
        ),
    ]

    sync_svc = RevitSyncService(category_mapper=mapper)
    project_dto = RevitProjectDTO(project_id="e2e_revit_proj", project_name="E2E Revit Substation")

    # Run twice to confirm M-1 element_registry idempotency
    status_1 = await sync_svc.sync_project(project_dto, elements=revit_elements)
    status_2 = await sync_svc.sync_project(project_dto, elements=revit_elements)

    assert status_1.status == "completed"
    assert status_1.successful_elements == 3
    assert status_1.fidelity == ExportFidelity.LOSSLESS.value
    assert status_2.successful_elements == 3

    sync_id_map_1 = sync_svc.sync_records[0].elements[1].ahmedetap_element_id
    sync_id_map_2 = sync_svc.sync_records[1].elements[1].ahmedetap_element_id
    assert sync_id_map_1 == sync_id_map_2
    assert sync_id_map_1.startswith("AHMEDETAP_TRANSFORMERS_")
    assert sync_svc.synced_assets["rev-tx-100"].ahmedetap_element_id.startswith("AHMEDETAP_TRANSFORMER_")
    assert mapper.get_target_model("Transformers") == ETAPModelType.ELECTRICAL

    # Execute via CadDraftingAgent for unified Chat compatibility
    agent = CadDraftingAgent(revit_sync_service=sync_svc)
    agent_sync_res = await agent.execute(
        EngineeringTask(
            task_id="e2e_revit_agent_1",
            description="Sync Revit elements",
            study_types=[StudyType.LOAD_FLOW],
            parameters={
                "action": "sync_revit_model",
                "project_id": "e2e_revit_proj",
                "elements": [el.model_dump() for el in revit_elements],
            },
        )
    )
    assert agent_sync_res.status == AgentStatus.COMPLETED
    assert agent_sync_res.data["synced_elements"] == 3

    layout_res = await agent.execute(
        EngineeringTask(
            task_id="e2e_conduit_layout_1",
            description="Compute conduit layout",
            study_types=[StudyType.CABLE_SIZING],
            parameters={
                "action": "create_conduit_layout",
                "runs": [
                    {
                        "run_id": "CND-FDR-01",
                        "start": [0.0, 0.0, 3.0],
                        "end": [45.0, 0.0, 3.0],
                        "cables": [
                            {"cable_id": "C1", "cross_section_mm2": 95.0, "outer_diameter_mm": 24.0, "quantity": 3}
                        ],
                    }
                ],
            },
        )
    )
    assert layout_res.status == AgentStatus.COMPLETED
    assert layout_res.data["layout_runs"][0]["sizing"]["is_compliant"] is True


@pytest.mark.integration
def test_e2e_live_revit_desktop_host():
    """Live Revit COM/Add-in E2E — explicitly blocked/skipped when Autodesk Revit is absent."""
    if platform.system() != "Windows":
        pytest.skip("Revit desktop automation requires Windows.")
    try:
        import win32com.client

        win32com.client.GetActiveObject("Revit.Application")
    except Exception:
        pytest.skip("BLOCKED: Autodesk Revit desktop application is not installed on workstation EWS-01.")
