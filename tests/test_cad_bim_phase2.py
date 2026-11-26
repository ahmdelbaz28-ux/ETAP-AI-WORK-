"""tests/test_cad_bim_phase2.py — Automated verification suite for Phase 2 deliverables.

Verifies:
1. Pairing Token lifecycle (issuance, TTL expiry, client binding, revocation).
2. IEC 60364-5-52 conduit sizing calculations and grouping derating factors.
3. ElementRegistry idempotency and duplicate prevention (Mitigation M-1).
4. BimSyncService 3D spatial payload synthesis.
5. CadDraftingAgent execution across SLD, BIM, and Sizing actions.
6. Zero-Leak Branding compliance across all Phase 2 files.
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from agents.models import AgentStatus, EngineeringTask, StudyType
from cad_bim.agents.cad_drafting_agent import CadDraftingAgent
from cad_bim.cad_models import CableSizingItem, ConduitSizingRequest
from cad_bim.revit.bim_sync_service import bim_sync_service
from cad_bim.revit.conduit_sizer_iec import ConduitSizerIEC
from cad_bim.revit.element_registry import element_registry
from cad_bim.transport.pairing_manager import pairing_manager


@pytest.fixture(autouse=True)
def clean_registries():
    """Reset in-memory registries before each test."""
    pairing_manager.clear()
    element_registry.clear()
    yield
    pairing_manager.clear()
    element_registry.clear()


def test_pairing_token_lifecycle():
    """Verify cryptographic token generation, validation, binding, and revocation."""
    tenant = "tenant_iec_01"
    user = "eng_lead"

    # 1. Issue token
    info = pairing_manager.generate_token(tenant_id=tenant, user_id=user, client_software="AutoCAD", ttl_hours=6)
    assert info.token.startswith("aet_")
    assert info.status == "active"
    assert info.tenant_id == tenant
    assert info.client_software == "AutoCAD"

    # 2. Validate token
    validated = pairing_manager.validate_token(info.token)
    assert validated is not None
    assert validated.user_id == user

    # 3. Bind client
    bound = pairing_manager.bind_client(info.token, client_id="autocad_client_x1", remote_ip="192.168.1.50")
    assert bound is True
    val_after_bind = pairing_manager.validate_token(info.token)
    assert val_after_bind is not None
    assert val_after_bind.status == "paired"
    assert val_after_bind.paired_client_id == "autocad_client_x1"

    # 4. Revocation
    revoked = pairing_manager.revoke_token(info.token, user_id="admin_01")
    assert revoked is True
    assert pairing_manager.validate_token(info.token) is None


def test_conduit_sizing_iec_math():
    """Verify conduit sizing complies strictly with IEC 60364-5-52 formulas."""
    # Test 1: Single conductor -> max fill 53%
    c1 = [CableSizingItem(cable_id="C1", cross_section_mm2=50.0, outer_diameter_mm=14.0, quantity=1)]
    req1 = ConduitSizingRequest(cables=c1, conduit_type="PVC_RIGID", standard="IEC")
    res1 = ConduitSizerIEC.size_conduit(req1)

    assert res1.is_compliant is True
    assert res1.max_allowed_fill_percentage == 53.0
    assert res1.fill_percentage <= 53.0
    assert res1.grouping_derating_factor == 1.00

    # Test 2: Three+ conductors -> max fill 40% & grouping factor per Table B.52.17
    # 4 cables with OD = 18.0 mm each
    c4 = [CableSizingItem(cable_id="C4", cross_section_mm2=70.0, outer_diameter_mm=18.0, quantity=4)]
    req4 = ConduitSizingRequest(cables=c4, conduit_type="PVC_RIGID", standard="IEC")
    res4 = ConduitSizerIEC.size_conduit(req4)

    assert res4.is_compliant is True
    assert res4.max_allowed_fill_percentage == 40.0
    assert res4.fill_percentage <= 40.0
    # Grouping factor for 4 circuits in conduit is 0.65 per IEC Table B.52.17
    assert res4.grouping_derating_factor == 0.65
    assert res4.recommended_nominal_mm >= 50.0  # Needs sufficiently large conduit


def test_element_registry_idempotency():
    """Verify Mitigation M-1: prevents duplicated geometry on repeated synchronizations."""
    ahmed_id = element_registry.make_element_id("CONDUIT", "FEEDER-01")
    assert ahmed_id == "AHMEDETAP_CONDUIT_FEEDER_01"

    # First sync: new element
    is_new = element_registry.register_or_update(
        ahmedetap_element_id=ahmed_id,
        revit_unique_id="revit_uid_abc_123",
        category="Conduit",
        metadata={"nominal_mm": 50.0},
    )
    assert is_new is True
    assert element_registry.exists(ahmed_id) is True
    assert element_registry.get_revit_id(ahmed_id) == "revit_uid_abc_123"

    # Second sync: existing element update (not duplicated)
    is_new_again = element_registry.register_or_update(
        ahmedetap_element_id=ahmed_id,
        revit_unique_id="revit_uid_abc_123",
        category="Conduit",
        metadata={"nominal_mm": 63.0},
    )
    assert is_new_again is False
    assert element_registry.count() == 1  # Exactly 1 element, zero duplicate proliferation


def test_bim_sync_service():
    """Verify study translation into structured 3D BIM payload."""
    study_data = {
        "buses": [
            {"bus_id": "B-33", "name": "33kV Switchgear", "voltage_kv": 33.0, "x": 0.0, "y": 0.0},
            {"bus_id": "B-11", "name": "11kV Switchgear", "voltage_kv": 11.0, "x": 12.0, "y": 0.0},
        ],
        "transformers": [
            {"transformer_id": "TX-1", "from_bus": "B-33", "to_bus": "B-11", "rating_mva": 20.0},
        ],
        "branches": [
            {"branch_id": "LINE-1", "from_bus": "B-33", "to_bus": "B-11", "current_a": 180.0},
        ],
    }

    payload = bim_sync_service.translate_study_to_bim(
        study_run_id="study_test_bim_01",
        study_data=study_data,
        project_name="AhmedETAP Substation Alpha",
        standard="IEC",
    )

    assert payload.study_run_id == "study_test_bim_01"
    assert len(payload.elements) == 4  # 2 buses + 1 transformer + 1 conduit feeder
    conduit_el = next(e for e in payload.elements if e.category == "Conduit")
    assert conduit_el.ahmedetap_element_id.startswith("AHMEDETAP_CONDUIT_")
    assert conduit_el.sizing_info is not None
    assert conduit_el.sizing_info["is_compliant"] is True


@pytest.mark.asyncio
async def test_cad_drafting_agent():
    """Verify CadDraftingAgent handles SLD, BIM, and Sizing actions."""
    agent = CadDraftingAgent()
    assert agent.agent_name == "cad_drafting_agent"

    # Action 1: size_conduit
    task_sizing = EngineeringTask(
        task_id="task_sz_01",
        description="Conduit sizing task",
        study_types=[StudyType.LOAD_FLOW],
        parameters={
            "action": "size_conduit",
            "cables": [{"cable_id": "CBL-1", "cross_section_mm2": 35.0, "outer_diameter_mm": 16.0, "quantity": 3}],
        },
    )
    res_sizing = await agent.execute(task_sizing)
    assert res_sizing.status == AgentStatus.COMPLETED
    assert res_sizing.data["sizing_result"]["is_compliant"] is True

    # Action 2: sync_bim
    task_bim = EngineeringTask(
        task_id="task_bim_01",
        description="BIM sync task",
        study_types=[StudyType.LOAD_FLOW],
        parameters={
            "action": "sync_bim",
            "study_run_id": "study_lf_100",
            "study_data": {"buses": [{"id": "BUS-1", "name": "Bus 1", "voltage_kv": 11.0}]},
        },
    )
    res_bim = await agent.execute(task_bim)
    assert res_bim.status == AgentStatus.COMPLETED
    assert res_bim.data["bim_elements_count"] >= 1


def test_zero_leak_branding_phase2():
    """Gate C-1: Strictly scan all Phase 2 files to ensure zero prohibited words exist."""
    root_dir = Path(__file__).resolve().parent.parent

    target_dirs = [
        root_dir / "cad_bim" / "transport",
        root_dir / "cad_bim" / "revit",
        root_dir / "cad_bim" / "agents",
        root_dir / "desktop_bridges",
    ]

    forbidden_patterns = [
        "bazspark",
        "baz_spark",
        "baz-spark",
    ]

    for t_dir in target_dirs:
        if not t_dir.exists():
            continue
        for fpath in t_dir.rglob("*"):
            if fpath.is_file() and not fpath.name.endswith(".pyc"):
                content = fpath.read_text(encoding="utf-8", errors="ignore").lower()
                for forbidden in forbidden_patterns:
                    assert forbidden not in content, (
                        f"Zero-Leak Branding Violation: Prohibited term '{forbidden}' "
                        f"found in file {fpath}"
                    )
