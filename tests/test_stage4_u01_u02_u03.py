"""Stage 4 tests covering U-01 (per-node progress), U-02 (UI build parity), and U-03 (chart_payload)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agents.base import BaseAgent
from agents.models import (
    AgentResult,
    AgentStatus,
    EngineeringTask,
    StudyType,
)
from agents.registry import get_study_type_mapping
from agents.workflow import WorkflowEngine
from api.dependencies import CurrentUser, get_current_user_from_header
from api.routes import app
from api.session_stream import get_hub
from scripts.check_ui_build_sync import check_ui_build_sync
from services.execution_request import ExecutionRequest
from services.study_executor import StudyExecutor


class _StubNodeAgent(BaseAgent):
    agent_key = "stub_lf_agent"

    def __init__(self, key: str) -> None:
        self.agent_key = key

    async def execute(self, task: EngineeringTask) -> AgentResult:
        return AgentResult(
            agent_name=self.agent_key,
            study_type=str(task.study_types[0]),
            status=AgentStatus.COMPLETED,
            data={"ok": True},
            validation_status=True,
        )


@pytest.mark.asyncio
async def test_u01_workflow_emits_per_node_progress_and_supports_after_seq_replay() -> None:
    hub = get_hub()
    session_id = "u01-test-session"
    mapping = get_study_type_mapping()
    lf_key = mapping["load_flow"]
    sc_key = mapping["short_circuit"]
    engine = WorkflowEngine(
        agents={
            lf_key: _StubNodeAgent(lf_key),
            sc_key: _StubNodeAgent(sc_key),
        }
    )

    task = EngineeringTask(
        task_id="task-u01",
        description="U-01 progress streaming check",
        study_types=[StudyType.LOAD_FLOW, StudyType.SHORT_CIRCUIT],
        parameters={"session_id": session_id},
    )

    last_seq_before = hub.last_seq(session_id)

    results = await engine.execute_workflow(task)
    assert len(results) >= 2
    assert {"load_flow", "short_circuit"}.issubset({str(r.study_type) for r in results})

    replayed = hub.replay(session_id, after_seq=last_seq_before)
    progress_msgs = [
        ev["payload"]
        for ev in replayed
        if ev.get("type") == "job_progress"
    ]
    assert any("Running load_flow via" in str(p.get("message", "")) for p in progress_msgs)
    assert any("Completed load_flow" in str(p.get("message", "")) for p in progress_msgs)
    assert any(p.get("agent_key") == lf_key for p in progress_msgs)
    assert any(p.get("agent_key") == sc_key for p in progress_msgs)

    # Verify partial after_seq replay skips earlier events cleanly
    if len(replayed) >= 2:
        mid_seq = replayed[0]["seq"]
        tail = hub.replay(session_id, after_seq=mid_seq)
        assert len(tail) == len(replayed) - 1
        assert all(ev["seq"] > mid_seq for ev in tail)


def test_u02_diagnostics_ui_build_rbac_and_sync_script() -> None:
    app.dependency_overrides.pop(get_current_user_from_header, None)
    with TestClient(app) as client:
        unauth = client.get("/api/v1/diagnostics/ui-build")
        assert unauth.status_code == 401

        app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
            user_id="u02-guest",
            username="u02_guest",
            email="guest@ahmedetap.test",
            role="guest",
            tenant_id="tenant-u02",
            is_active=True,
        )
        forbidden = client.get("/api/v1/diagnostics/ui-build")
        assert forbidden.status_code == 403

        app.dependency_overrides[get_current_user_from_header] = lambda: CurrentUser(
            user_id="u02-viewer",
            username="u02_viewer",
            email="viewer@ahmedetap.test",
            role="viewer",
            tenant_id="tenant-u02",
            is_active=True,
        )
        ok = client.get("/api/v1/diagnostics/ui-build")
        assert ok.status_code == 200
        body = ok.json()
        assert body["backend_version"]
        assert body["ui_dist_present"] is True
        assert body["ui_dist_fingerprint"]
        assert body["ui_dist_entry_file"]
        assert body["ui_dist_entry_hash"]
    app.dependency_overrides.pop(get_current_user_from_header, None)

    synced, info = check_ui_build_sync(require_dist=False)
    assert info["computed_ui_dist"]
    assert isinstance(synced, bool)


def test_u03_study_executor_chart_payload_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    executor = StudyExecutor()
    monkeypatch.setattr(executor, "_apply_post_execution_checks", lambda *_a, **_kw: "success")

    # 1) Load flow chart_payload
    monkeypatch.setattr(
        executor,
        "_dispatch",
        lambda *_a, **_kw: {
            "converged": True,
            "bus_voltages": {"Bus1": {"vm_pu": 1.0}, "Bus2": {"vm_pu": 0.94}},
            "line_flows": {"L1": {"loading_pct": 85.5}},
        },
    )
    lf_res = executor.execute_native(ExecutionRequest(capability_id="load_flow", tenant_id="t1", parameters={}))
    cp = lf_res.data["chart_payload"]
    assert cp["kind"] == "load_flow"
    assert len(cp["voltage_profile"]) == 2
    assert cp["branch_loading"][0]["loading_pct"] == pytest.approx(85.5)

    # 2) Protection coordination TCC curve (ONLY from explicit pickup_a & tds)
    monkeypatch.setattr(
        executor,
        "_dispatch",
        lambda *_a, **_kw: {
            "relays": [{"device": "R1", "pickup_a": 200.0, "tds": 0.25, "curve_type": "IEC_SI"}],
        },
    )
    tcc_res = executor.execute_native(
        ExecutionRequest(capability_id="protection_coordination", tenant_id="t1", parameters={})
    )
    assert tcc_res.data["chart_payload"]["kind"] == "tcc"
    assert len(tcc_res.data["chart_payload"]["curves"][0]["points"]) >= 5

    # 3) Zero fabrication when relay parameters are absent
    monkeypatch.setattr(executor, "_dispatch", lambda *_a, **_kw: {"status": "ok"})
    empty_tcc = executor.execute_native(
        ExecutionRequest(capability_id="protection_coordination", tenant_id="t1", parameters={})
    )
    assert "chart_payload" not in empty_tcc.data

    # 4) Arc Flash chart_payload
    monkeypatch.setattr(
        executor,
        "_dispatch",
        lambda *_a, **_kw: {
            "incident_energy_cal_cm2": 6.4,
            "working_distance_mm": 495,
            "arc_flash_boundary_mm": 1240,
            "ppe_category": "2",
        },
    )
    af_res = executor.execute_native(ExecutionRequest(capability_id="arc_flash", tenant_id="t1", parameters={}))
    af_cp = af_res.data["chart_payload"]
    assert af_cp["kind"] == "arc_flash"
    assert af_cp["working_distance_mm"] == 495.0
    assert af_cp["ppe_category"] == "2"
