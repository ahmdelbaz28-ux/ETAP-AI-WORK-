"""End-to-End integration tests for Phase 3-5:
- Feature Flags API activation (`generative_design`, `zenon_import`, `zenon_live_values`, `etap_rest_draw`, `etap_draw_full_network`)
- Project creation with `system_config.zenon_network` (`SUBSTATION_001`)
- Zenon Live Values enrichment & atomic rollback
- Unified Chat Stream (`POST /api/v1/chat/stream`) routing for Generative Design (Format A / Format B) and Zenon/SCADA Draw (Dual-Control / Format B)
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from api.chat_stream import router as chat_router
from api.database import Base, get_db
from api.dependencies import (
    CurrentUser,
    get_api_key,
    get_current_user_from_header,
    get_optional_current_user_from_header,
)
from api.etap_draw import router as etap_draw_router
from api.feature_flags import router as ff_router
from api.projects import router as projects_router
from core_model.bus import Bus
from core_model.load import Load
from core_model.system import System
from etap_integration.draw_plan_builder import build_draw_plan, execute_draw_plans_atomic
from etap_integration.etap_rest import DrawResult, ETAPRestError
from etap_integration.post_draw_verifier import BusVerificationDetail, NetworkVerificationResult
from integrations.zenon_network_export.contract import (
    ZenonNetworkExport,
    ZenonProjectMetadata,
)
from integrations.zenon_network_export.live_values import enrich_zenon_live_values
from integrations.zenon_network_export.reader import ZenonImportResult

TENANT = "tenant_phase345"


def _sample_zenon_network() -> dict:
    return {
        "contract_version": "1.0.0",
        "project": {"name": "SUBSTATION_001", "source_system": "zenon"},
        "buses": [
            {"id": "BUS_132", "name": "132kV Main", "base_kv": 132.0, "v_mag": 1.0, "v_ang": 0.0, "bus_type": "slack"},
            {"id": "BUS_33", "name": "33kV Switchboard", "base_kv": 33.0, "v_mag": 0.99, "v_ang": -2.0, "bus_type": "pq"},
        ],
        "transformers": [
            {
                "id": "TR_1",
                "name": "T1 50MVA",
                "from_bus": "BUS_132",
                "to_bus": "BUS_33",
                "rating_mva": 50.0,
                "prim_kv": 132.0,
                "sec_kv": 33.0,
                "r_pu": 0.005,
                "x_pu": 0.10,
                "tap_ratio": 1.0,
            }
        ],
        "breakers": [
            {
                "id": "BRK_1",
                "name": "Incomer CB1",
                "from_bus": "BUS_132",
                "to_bus": "BUS_33",
                "status": "closed",
                "rated_a": 1250.0,
                "breaking_capacity_ka": 31.5,
            }
        ],
        "lines": [],
        "loads": [],
    }


@pytest.fixture
async def phase345_db() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        yield session
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
def phase345_client(phase345_db: AsyncSession, tmp_path, monkeypatch: pytest.MonkeyPatch):
    import api.dependencies as deps
    import api.feature_flags as ff

    flags_file = tmp_path / "phase345-flags.json"
    monkeypatch.setenv("FEATURE_FLAGS_PATH", str(flags_file))
    monkeypatch.setenv("ETAP_REST_ALLOWLIST", TENANT)
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "test-api-key")
    monkeypatch.setattr(deps, "API_KEY", "test-api-key")
    monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {})
    monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)

    app = FastAPI()
    app.include_router(ff_router)
    app.include_router(projects_router)
    app.include_router(etap_draw_router)
    app.include_router(chat_router)

    active_user = {
        "user": CurrentUser(
            user_id="admin_maker",
            username="admin_maker",
            email="maker@etap.local",
            role="admin",
            tenant_id=TENANT,
        )
    }

    async def _override_get_db():
        yield phase345_db

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_api_key] = lambda: "test-api-key"
    app.dependency_overrides[get_current_user_from_header] = lambda: active_user["user"]
    app.dependency_overrides[get_optional_current_user_from_header] = lambda: active_user["user"]

    with TestClient(app) as client:
        yield client, active_user, phase345_db


def test_feature_flags_api_activates_all_five_flags(phase345_client):
    client, _, _ = phase345_client
    target_flags = [
        "generative_design",
        "zenon_import",
        "zenon_live_values",
        "etap_rest_draw",
        "etap_draw_full_network",
    ]

    for key in target_flags:
        resp = client.put(
            f"/api/v1/feature-flags/{key}",
            json={"enabled": True, "status": "ga", "rollout_percentage": 100},
        )
        assert resp.status_code == 200, f"Failed to toggle {key}: {resp.text}"
        body = resp.json()
        assert body["enabled"] is True
        assert body["effective_enabled"] is True

    listing = client.get("/api/v1/feature-flags")
    assert listing.status_code == 200
    by_key = {item["key"]: item for item in listing.json()["data"]}
    for key in target_flags:
        assert by_key[key]["enabled"] is True
        assert by_key[key]["effective_enabled"] is True


def test_project_zenon_creation_dual_control_draw_and_verification(
    phase345_client, monkeypatch: pytest.MonkeyPatch
):
    client, active_user, _ = phase345_client

    for key in ("zenon_import", "etap_rest_draw", "etap_draw_full_network"):
        r = client.put(f"/api/v1/feature-flags/{key}", json={"enabled": True, "status": "ga", "rollout_percentage": 100})
        assert r.status_code == 200

    # Create project SUBSTATION_001 with zenon_network in system_config
    proj_resp = client.post(
        "/api/v1/projects",
        json={
            "name": "SUBSTATION_001",
            "description": "132/33 kV Zenon Substation Topology",
            "system_config": {"zenon_network": _sample_zenon_network()},
        },
    )
    assert proj_resp.status_code in (200, 201), proj_resp.text
    proj_data = proj_resp.json().get("project") or proj_resp.json().get("data") or proj_resp.json()
    project_id = proj_data["id"]

    get_proj = client.get(f"/api/v1/projects/{project_id}")
    assert get_proj.status_code == 200
    fetched = get_proj.json().get("project") or get_proj.json().get("data") or get_proj.json()
    assert "zenon_network" in (fetched.get("system_config") or {})

    # Propose Full-Network Draw (Maker)
    propose = client.post(
        "/api/v1/etap/draw/from-project",
        json={"project_id": project_id, "reason": "Automated Zenon to ETAP full substation build"},
    )
    assert propose.status_code == 202, propose.text
    action_id = propose.json()["action_id"]

    # Self-approval MUST fail closed
    self_approve = client.post(
        f"/api/v1/etap/draw/{action_id}/resolve",
        json={"decision": "approve", "reason": "self-approve test"},
    )
    assert self_approve.status_code == 403
    assert self_approve.json()["detail"]["code"] == "MAKER_CHECKER_VIOLATION"

    # Checker admin approves -> executes + runs post-draw Load Flow verification
    import api.etap_draw as draw_mod

    mock_rest = AsyncMock()
    mock_rest.apply_draw = AsyncMock(
        return_value=DrawResult(created_ids=["E1", "E2", "E3", "E4"], drawing_id="DRW-ZENON-01", readback_verified=True)
    )
    monkeypatch.setattr(draw_mod, "get_rest_client_from_env", lambda: mock_rest)
    monkeypatch.setattr(
        draw_mod,
        "dispatch_load_flow_verification",
        AsyncMock(
            return_value=NetworkVerificationResult(
                passed=True,
                status="verified",
                max_voltage_diff_pct=0.25,
                bus_comparisons={
                    "BUS_132": BusVerificationDetail(
                        bus_id="BUS_132",
                        expected_v_pu=1.0,
                        calculated_v_pu=1.0,
                        diff_pct=0.0,
                        passed=True,
                        message="OK",
                    )
                },
            )
        ),
    )

    active_user["user"] = CurrentUser(
        user_id="admin_checker",
        username="admin_checker",
        email="checker@etap.local",
        role="admin",
        tenant_id=TENANT,
    )
    approved = client.post(
        f"/api/v1/etap/draw/{action_id}/resolve",
        json={"decision": "approve", "reason": "Verified by second engineering admin"},
    )
    assert approved.status_code == 200, approved.text
    res_body = approved.json()
    assert res_body["success"] is True
    assert res_body["drawing_completed"] is True
    assert res_body["verification_passed"] is True


@pytest.mark.asyncio
async def test_zenon_live_values_enrichment_and_atomic_rollback(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FEATURE_FLAG_ZENON_LIVE_VALUES", "true")
    sys = System(base_mva=100.0)
    b1 = Bus(bus_id="BUS_132", base_kv=132.0, voltage_magnitude=1.0)
    b2 = Bus(bus_id="BUS_33", base_kv=33.0, voltage_magnitude=1.0)
    sys.add_bus(b1)
    sys.add_bus(b2)
    sys.add_load(Load(load_id="LD_1", bus=b2, load_power=complex(10.0, 4.0)))
    imp = ZenonImportResult(
        system=sys,
        contract=ZenonNetworkExport(project=ZenonProjectMetadata(name="SUBSTATION_001", source_system="zenon")),
        extra_elements={"breakers": [{"id": "BRK_1", "status": 0}]},
        warnings=[],
        errors=[],
        incomplete=[],
    )

    enriched = await enrich_zenon_live_values(
        imp,
        live_data={
            "voltages": {"BUS_132": 1.015, "BUS_33": 0.992},
            "loads": {"LD_1": 12.5},
            "status": {"BRK_1": 1},
        },
    )
    assert enriched.system.buses["BUS_132"].voltage_magnitude == pytest.approx(1.015)
    assert enriched.system.buses["BUS_33"].voltage_magnitude == pytest.approx(0.992)
    assert enriched.system.loads[0].load_power.real == pytest.approx(12.5)
    assert enriched.extra_elements["breakers"][0]["status"] == 1

    # Verify atomic rollback on second chunk failure
    plans = build_draw_plan(sys, project_id="SUBSTATION_001", max_items=2)
    assert len(plans) == 2

    delete_calls = []

    class _FailSecondChunkClient:
        def __init__(self):
            self.calls = 0

        async def apply_draw(self, plan):
            self.calls += 1
            if self.calls == 1:
                return DrawResult(created_ids=["C1_E1", "C1_E2"], drawing_id="D1", readback_verified=True)
            raise ETAPRestError(code="CHUNK_FAILED", message="Simulated chunk 2 failure")

        async def delete_elements(self, project_id, ids):
            delete_calls.append((project_id, ids))
            return len(ids)

    rollback_client = _FailSecondChunkClient()
    with pytest.raises(ETAPRestError):
        await execute_draw_plans_atomic(rollback_client, plans)
    assert delete_calls == [("SUBSTATION_001", ["C1_E1", "C1_E2"])]


def test_unified_chat_generative_design_and_zenon_routing(
    phase345_client, monkeypatch: pytest.MonkeyPatch
):
    client, _, _ = phase345_client
    for key in ("generative_design", "zenon_import", "etap_rest_draw", "etap_draw_full_network"):
        client.put(f"/api/v1/feature-flags/{key}", json={"enabled": True, "status": "ga", "rollout_percentage": 100})

    # Patch api.database global session engine in chat_stream lookup to use in-memory test DB
    import api.chat_stream as cs_mod

    monkeypatch.setattr(
        cs_mod,
        "_resolve_project_system_data",
        AsyncMock(return_value=("SUBSTATION_001", {"zenon_network": _sample_zenon_network()})),
    )

    # 1. Generative Design Complete -> Format A
    gd_resp = client.post(
        "/api/v1/chat/stream",
        json={
            "session_id": "sess-chat-gd-1",
            "messages": [
                {
                    "role": "user",
                    "content": "صمم محطة توزيع 132/33 kV بحمل 40 MVA، N-1 redundancy، 4 فيدرات، growth margin 20%",
                }
            ],
        },
    )
    assert gd_resp.status_code == 200
    assert "✅ REQUEST ANALYSIS: COMPLETE" in gd_resp.text
    assert "INTERNAL SIMULATION" in gd_resp.text
    assert "ETAP STEPS" in gd_resp.text
    assert "VALIDATION" in gd_resp.text

    # 2. Generative Design Incomplete -> Format B
    gd_missing = client.post(
        "/api/v1/chat/stream",
        json={
            "session_id": "sess-chat-gd-2",
            "messages": [{"role": "user", "content": "صمم محطة توزيع جديدة"}],
        },
    )
    assert gd_missing.status_code == 200
    assert "event: disambiguation" in gd_missing.text
    assert '"format": "Format B"' in gd_missing.text

    # 3. Zenon Import + Draw -> parses Zenon and halts at Dual-Control PENDING_APPROVAL
    zn_resp = client.post(
        "/api/v1/chat/stream",
        json={
            "session_id": "sess-chat-zenon-1",
            "project_id": "SUBSTATION_001",
            "messages": [{"role": "user", "content": "استورد شبكة zenon من المشروع SUBSTATION_001 وارسمها في ETAP"}],
        },
    )
    assert zn_resp.status_code == 200
    assert "PENDING_APPROVAL" in zn_resp.text
    assert "Zenon network parsed:" in zn_resp.text

    # 4. Zenon without project/topology -> Format B disambiguation
    monkeypatch.setattr(cs_mod, "_resolve_project_system_data", AsyncMock(return_value=(None, None)))
    zn_missing = client.post(
        "/api/v1/chat/stream",
        json={
            "session_id": "sess-chat-zenon-2",
            "messages": [{"role": "user", "content": "استورد شبكة zenon وارسمها في ETAP"}],
        },
    )
    assert zn_missing.status_code == 200
    assert "event: disambiguation" in zn_missing.text
    assert '"format": "Format B"' in zn_missing.text
