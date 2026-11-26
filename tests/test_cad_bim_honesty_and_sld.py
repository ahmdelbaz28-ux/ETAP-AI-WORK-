"""Track B Verification Suite: CAD No-Guessing Policy (F-PA-3), SLD Feeders (F-PA-4), & Reconciliation MVP."""

from __future__ import annotations

import io
import json

import ezdxf
import pytest

from agents.models import AgentStatus, EngineeringTask, StudyType
from cad_bim.agents.cad_drafting_agent import CadDraftingAgent
from cad_bim.autocad.dxf_cloud_generator import DxfCloudGenerator
from cad_bim.autocad.sld_translator import SldTranslator
from cad_bim.cad_models import STAMP_INCOMPLETE, STAMP_PRELIMINARY, STAMP_VERIFIED
from cad_bim.revit.bim_sync_service import bim_sync_service


def test_empty_study_produces_zero_elements_and_incomplete_stamp():
    """Empty study must emit zero fabricated buses/transformers/breakers and mark EMPTY_STUDY_NO_ELEMENTS."""
    sld_req = SldTranslator.translate_study_to_sld(
        study_run_id="STUDY_EMPTY_001",
        study_data={},
    )
    assert sld_req.is_empty_study is True
    assert sld_req.buses == []
    assert sld_req.transformers == []
    assert sld_req.branches == []
    assert sld_req.breakers == []
    assert "EMPTY_STUDY_NO_ELEMENTS" in sld_req.data_gaps
    assert sld_req.title_block is not None
    assert sld_req.title_block.verification_stamp == STAMP_INCOMPLETE

    gen = DxfCloudGenerator()
    dxf_bytes, meta = gen.generate_sld_dxf_with_metadata(sld_req)
    assert meta["is_empty_study"] is True
    assert meta["verification_stamp"] == STAMP_INCOMPLETE

    doc = ezdxf.read(io.StringIO(dxf_bytes.decode("utf-8")))
    texts = [e.dxf.text for e in doc.modelspace().query("TEXT")]
    assert any("EMPTY_STUDY_NO_ELEMENTS" in t for t in texts)
    assert any(STAMP_INCOMPLETE in t for t in texts)
    # Zero equipment entities drawn on equipment layers
    equip_layers = {"E-POWR-BUS-MV", "E-POWR-BUS-LV", "E-POWR-XFMR", "E-POWR-FEED", "E-POWR-SWGR"}
    equip_entities = [e for e in doc.modelspace() if e.dxf.layer in equip_layers]
    assert equip_entities == []


def test_verification_stamp_three_states():
    """Verify stamp strictly reflects verified vs preliminary (assumptions) vs incomplete (data gaps)."""
    # 1. Verified: all inputs explicit
    verified_data = {
        "buses": [
            {"id": "B1", "name": "11kV Bus", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
            {"id": "B2", "name": "0.4kV Bus", "voltage_kv": 0.4, "voltage_pu": 0.99, "angle_deg": -2.0},
        ],
        "transformers": [
            {
                "id": "TX1",
                "from_bus": "B1",
                "to_bus": "B2",
                "rating_mva": 1.6,
                "primary_kv": 11.0,
                "secondary_kv": 0.4,
                "loading_pct": 55.0,
            }
        ],
        "branches": [
            {"id": "FDR-101", "from_bus": "B1", "to_bus": "B2", "length_km": 0.5, "current_ka": 0.18}
        ],
        "breakers": [
            {"breaker_id": "CB-B1", "bus_id": "B1", "rating_ka": 31.5}
        ],
    }
    req_v = SldTranslator.translate_study_to_sld("STUDY_V", verified_data)
    assert req_v.data_gaps == []
    assert req_v.assumptions == []
    assert req_v.title_block.verification_stamp == STAMP_VERIFIED

    # 2. Preliminary: optional voltage_pu/angle_deg omitted -> explicit ASSUMPTION marker
    prelim_data = {
        "buses": [
            {"id": "B1", "name": "11kV Bus", "voltage_kv": 11.0},
            {"id": "B2", "name": "0.4kV Bus", "voltage_kv": 0.4},
        ],
        "branches": [
            {"id": "FDR-201", "from_bus": "B1", "to_bus": "B2", "length_km": 0.5, "current_ka": 0.18}
        ],
    }
    req_p = SldTranslator.translate_study_to_sld("STUDY_P", prelim_data)
    assert req_p.data_gaps == []
    assert any("ASSUMPTION:" in a for a in req_p.assumptions)
    assert req_p.title_block.verification_stamp == STAMP_PRELIMINARY

    # Render DXF and confirm ASSUMPTION appears on drawing
    gen = DxfCloudGenerator()
    dxf_p, meta_p = gen.generate_sld_dxf_with_metadata(req_p)
    doc_p = ezdxf.read(io.StringIO(dxf_p.decode("utf-8")))
    texts_p = [e.dxf.text for e in doc_p.modelspace().query("TEXT")]
    assert any("ASSUMPTION:" in t for t in texts_p)
    assert meta_p["verification_stamp"] == STAMP_PRELIMINARY

    # 3. Incomplete: essential field missing (bus without voltage_kv, tx without rating_mva)
    incomplete_data = {
        "buses": [
            {"id": "B_NO_KV", "name": "Missing kV Bus"},
            {"id": "B1", "name": "11kV Bus", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
        ],
        "transformers": [
            {"id": "TX_BAD", "from_bus": "B1", "to_bus": "B_NO_KV"},
        ],
    }
    req_i = SldTranslator.translate_study_to_sld("STUDY_I", incomplete_data)
    assert len(req_i.buses) == 1  # B_NO_KV was NOT fabricated as 11.0 kV
    assert len(req_i.transformers) == 0  # TX_BAD was NOT fabricated as 1.5 MVA
    assert "B_NO_KV:INSUFFICIENT_DATA:voltage_kv" in req_i.data_gaps
    assert "TX_BAD:INSUFFICIENT_DATA:rating_mva" in req_i.data_gaps
    assert req_i.title_block.verification_stamp == STAMP_INCOMPLETE


def test_sld_renders_feeders_with_feeder_id_and_reconciliation_mvp():
    """All branches must render on E-POWR-FEED with FEEDER_ID and appear in reconciliation mapping."""
    study_data = {
        "buses": [
            {"id": "BUS-MV", "name": "11kV Bus", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
            {"id": "BUS-LV", "name": "0.4kV Bus", "voltage_kv": 0.4, "voltage_pu": 0.98, "angle_deg": -1.2},
        ],
        "branches": [
            {"id": "FDR-A1", "from_bus": "BUS-MV", "to_bus": "BUS-LV", "length_km": 0.45, "current_ka": 0.32},
            {"id": "FDR-ORPHAN", "from_bus": "BUS-MV", "to_bus": "BUS-MISSING", "length_km": 0.2, "current_ka": 0.1},
        ],
    }
    sld_req = SldTranslator.translate_study_to_sld("STUDY_RECON_01", study_data)
    gen = DxfCloudGenerator()
    dxf_bytes, meta = gen.generate_sld_dxf_with_metadata(sld_req)

    assert meta["feeder_id_rendered"]["FDR-A1"] is True
    assert meta["feeder_id_rendered"]["FDR-ORPHAN"] is False
    assert meta["entity_count"] > 0

    recon = meta["reconciliation"]
    assert "FDR-A1" in recon["matched"]
    assert "BUS-MV" in recon["matched"]
    assert "BUS-LV" in recon["matched"]
    assert "FDR-ORPHAN" in recon["source_without_drawing"]
    assert recon["drawing_without_source"] == []

    doc = ezdxf.read(io.StringIO(dxf_bytes.decode("utf-8")))
    texts = [e.dxf.text for e in doc.modelspace().query("TEXT")]
    assert any("FEEDER_ID:FDR-A1" in t for t in texts)


def test_bim_sync_never_fabricates_missing_fields():
    """BimSyncService skips elements with missing essential fields rather than fabricating 11kV/2.5MVA/120A."""
    payload = bim_sync_service.translate_study_to_bim(
        study_run_id="STUDY_BIM_HONEST",
        study_data={
            "buses": [{"id": "B-BAD"}],
            "transformers": [{"id": "T-BAD", "from_bus": "A", "to_bus": "B"}],
            "branches": [{"id": "F-BAD", "from_bus": "A", "to_bus": "B"}],
        },
    )
    assert payload.elements == []


@pytest.mark.asyncio
async def test_cad_drafting_agent_size_conduit_fails_closed_without_cables():
    agent = CadDraftingAgent()
    res = await agent.execute(
        EngineeringTask(
            task_id="task_no_cables",
            description="Missing cables",
            study_types=[StudyType.LOAD_FLOW],
            parameters={"action": "size_conduit", "cables": []},
        )
    )
    assert res.status == AgentStatus.FAILED
    assert "INSUFFICIENT_DATA:cables" in res.data["data_gaps"]


@pytest.mark.asyncio
async def test_bim_sync_endpoint_fails_closed_on_stale_unless_acknowledged():
    from unittest.mock import MagicMock

    from fastapi import HTTPException

    from api.cad_bim_routes import ExportFromStudyPayload, generate_bim_payload
    from cad_bim.autocad.sld_translator import STAMP_VERIFIED
    from cad_bim.revit.bim_sync_service import _TRUTH_TRACKERS

    _TRUTH_TRACKERS.pop("STUDY_TA5_CLEAN", None)
    _TRUTH_TRACKERS.pop("STUDY_TA5_STALE", None)
    user = MagicMock(user_id="eng-ta5")

    # 1. Clean study -> 200 without acknowledge_stale
    clean_req = ExportFromStudyPayload(
        study_data={"buses": [{"id": "B1", "bus_voltage_kv": 13.8, "voltage_kv": 13.8}]}
    )
    clean_res = await generate_bim_payload(
        "STUDY_TA5_CLEAN", clean_req, acknowledge_stale=False, current_user=user
    )
    assert clean_res.verification_stamp == STAMP_VERIFIED

    # 2. Mutated study without acknowledge_stale -> 409 STALE_STUDY_REQUIRES_RECOMPUTATION
    init_req = ExportFromStudyPayload(
        study_data={"buses": [{"id": "B1", "bus_voltage_kv": 13.8, "voltage_kv": 13.8}]}
    )
    await generate_bim_payload("STUDY_TA5_STALE", init_req, acknowledge_stale=False, current_user=user)
    mutated_req = ExportFromStudyPayload(
        study_data={"buses": [{"id": "B1", "bus_voltage_kv": 33.0, "voltage_kv": 33.0}], "bus_voltage_kv": 33.0}
    )
    with pytest.raises(HTTPException) as exc_409:
        await generate_bim_payload("STUDY_TA5_STALE", mutated_req, acknowledge_stale=False, current_user=user)
    assert exc_409.value.status_code == 409
    assert exc_409.value.detail["code"] == "STALE_STUDY_REQUIRES_RECOMPUTATION"

    # 3. Mutated study WITH acknowledge_stale=True -> 200 with REQUIRES_RECOMPUTATION
    ack_res = await generate_bim_payload(
        "STUDY_TA5_STALE", mutated_req, acknowledge_stale=True, current_user=user
    )
    assert "REQUIRES_RECOMPUTATION" in ack_res.data_gaps
    assert ack_res.verification_stamp != STAMP_VERIFIED
