"""tests/test_arc_flash_simplified_block.py — review item 2: the simplified Arc Flash engine is quarantined.

The arc flash engine shipped today is the simplified educational screening model
(NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL). Until the certified IEEE 1584-2018 model is
implemented, none of its results may reach a user through chat, reports or the API.
Every consumer path is proven here by a test; the pure engine functions are untouched.
"""

from __future__ import annotations

import asyncio
import io
import json
import time
from pathlib import Path
from types import SimpleNamespace

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

from engine.arc_flash_policy import (
    ARC_FLASH_SIMPLIFIED_BLOCKED,
    ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE,
    is_arc_flash,
)

#: A persisted payload exactly as the simplified engine writes it (engine/engine.py::run_arc_flash).
SIMPLIFIED_RESULT = {
    "model_type": "simplified_empirical",
    "compliance_status": "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
    "incident_energy_cal_per_cm2": 6.83,
    "arc_flash_boundary_mm": 1250.4,
    "arc_flash_boundary_in": 49.2,
    "ppe_level": "2",
    "arc_current_ka": 9.87,
}

ARC_FLASH_PARAMS = {
    "voltage_kv": 13.8,
    "bolted_fault_current_ka": 12.5,
    "arc_duration_sec": 0.2,
    "working_distance_mm": 455.0,
    "electrode_config": "VCB",
    "enclosure_type": "box",
    "enclosure_width_mm": 508.0,
    "enclosure_height_mm": 508.0,
    "enclosure_depth_mm": 508.0,
    "arc_gap_mm": 32.0,
}


def _auth_headers(user_id: str = "test-user-id") -> dict[str, str]:
    from api.csrf import generate_csrf_token
    from api.dependencies import JWT_ALGORITHM, JWT_SECRET_KEY

    now = time.time()
    token = pyjwt.encode(
        {"sub": user_id, "type": "access", "iat": int(now), "exp": int(now + 600)},
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    return {"Authorization": f"Bearer {token}", "X-CSRF-Token": generate_csrf_token()}


@pytest.fixture(scope="module")
def client():
    from api.routes import app

    with TestClient(app) as c:
        yield c


def _pdf_text(pdf_bytes: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf_bytes)).pages)


# ── policy + registry ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("study", ["arc_flash", "ARC_FLASH", "arcflash", "Arc Flash", "arc-flash"])
def test_policy_recognises_every_spelling(study):
    assert is_arc_flash(study) is True


@pytest.mark.parametrize("study", ["load_flow", "short_circuit", "arc_flash_relay_coordination"])
def test_policy_leaves_other_studies_alone(study):
    assert is_arc_flash(study) is False


def test_registry_disables_arc_flash_and_no_flag_can_re_enable_it():
    from engine.capability_registry import LifecycleStatus, get_capability_registry

    cap = get_capability_registry().get("arc_flash")
    assert cap.lifecycle_status == LifecycleStatus.DISABLED
    assert cap.production_supported is False
    assert cap.is_production_eligible() is False
    assert cap.blocked_reason.startswith(ARC_FLASH_SIMPLIFIED_BLOCKED)


def test_study_types_endpoint_lists_arc_flash_as_disabled():
    from api.shared_handlers import build_study_types_catalog

    info = build_study_types_catalog()
    assert "arc_flash" not in info["study_types"]
    entry = next(s for s in info["disabled_studies"] if s["study_type"] == "arc_flash")
    assert entry["reason"] == "CAPABILITY_DISABLED"
    assert ARC_FLASH_SIMPLIFIED_BLOCKED in entry["description"]


# ── canonical orchestrator (API, worker, chat study intent all route through it) ──


@pytest.mark.asyncio
async def test_canonical_orchestrator_rejects_arc_flash_without_executing(monkeypatch):
    from services.execution_orchestrator import get_execution_orchestrator
    from services.execution_request import ExecutionRequest

    def _must_not_run(*_a, **_k):
        raise AssertionError("the simplified engine must not be reached")

    # Every execution primitive of the simplified model is booby-trapped: reaching any of them fails the test.
    monkeypatch.setattr("engine.engine.PowerSystemEngine.run_arc_flash", _must_not_run)
    monkeypatch.setattr("fault_analysis.arc_flash_engine.ArcFlashEngine.calculate", _must_not_run)
    monkeypatch.setattr("agents.arc_flash_agent.ArcFlashAgent.execute", _must_not_run)
    res = await get_execution_orchestrator().execute(
        ExecutionRequest(
            capability_id="arc_flash",
            tenant_id="tenant-1",
            user_id="user-1",
            user_role="engineer",
            input={"parameters": dict(ARC_FLASH_PARAMS)},
        )
    )
    assert res.status == "rejected"
    assert any(ARC_FLASH_SIMPLIFIED_BLOCKED in e for e in res.errors), res.errors
    assert not res.data or all(k not in res.data for k in SIMPLIFIED_RESULT)


def test_api_studies_run_refuses_arc_flash_with_403(client):
    resp = client.post(
        "/api/v1/studies/run",
        headers=_auth_headers(),
        json={"study_type": "arc_flash", "parameters": ARC_FLASH_PARAMS},
    )
    assert resp.status_code == 403, resp.text
    assert ARC_FLASH_SIMPLIFIED_BLOCKED in resp.text
    assert "incident_energy" not in resp.text and "1250" not in resp.text


def test_api_studies_run_still_serves_other_studies(client):
    """The quarantine is specific: a non-arc-flash study keeps working."""
    resp = client.post(
        "/api/v1/studies/run",
        headers=_auth_headers(),
        json={
            "study_type": "short_circuit",
            "system": {
                "base_mva": 100.0,
                "buses": [
                    {
                        "bus_id": 1,
                        "bus_type": "slack",
                        "voltage_magnitude": 1.0,
                        "voltage_angle": 0.0,
                        "base_kv": 110.0,
                    },
                    {
                        "bus_id": 2,
                        "bus_type": "pq",
                        "voltage_magnitude": 1.0,
                        "voltage_angle": 0.0,
                        "base_kv": 110.0,
                    },
                    {
                        "bus_id": 3,
                        "bus_type": "pq",
                        "voltage_magnitude": 1.0,
                        "voltage_angle": 0.0,
                        "base_kv": 10.0,
                    },
                ],
                "lines": [
                    {
                        "line_id": 1,
                        "from_bus_id": 1,
                        "to_bus_id": 2,
                        "r1": 0.0,
                        "x1": 0.05,
                        "r0": 0.0,
                        "x0": 0.05,
                        "bshunt1": 0.0,
                    }
                ],
                "transformers": [
                    {
                        "transformer_id": 1,
                        "from_bus_id": 2,
                        "to_bus_id": 3,
                        "r1": 0.0,
                        "x1": 0.1,
                        "vector_group": "Dyn11",
                    }
                ],
                "generators": [
                    {"generator_id": 1, "bus_id": 1, "r1": 0.0, "x1": 0.15, "r0": 0.0, "x0": 0.15}
                ],
            },
            "parameters": {"fault_type": "three_phase", "bus_id": 3},
        },
    )
    assert resp.status_code == 200, resp.text


# ── chat: study-intent path and the two chat tools ───────────────────────────


@pytest.mark.asyncio
async def test_chat_study_intent_path_reports_the_block_without_running_anything():
    from engine.unified_chat_core import UniversalSessionContext, dispatch_chat_to_orchestrator

    out = await dispatch_chat_to_orchestrator(
        prompt="run arc flash",
        context=UniversalSessionContext(session_id="s", tenant_id="t", user_id="u", project_id="p"),
        study_type="arc_flash",
        system_data=dict(ARC_FLASH_PARAMS),
    )
    assert out["orchestrated"] is False
    assert out["code"] == ARC_FLASH_SIMPLIFIED_BLOCKED
    assert ARC_FLASH_SIMPLIFIED_BLOCKED in out["reason"]
    assert "result" not in out


@pytest.mark.asyncio
async def test_chat_tools_refuse_arc_flash_even_when_a_result_is_persisted(monkeypatch):
    import api.chat_trust as chat_trust

    class _Ctx:
        tenant_id = "tenant-1"
        project_id = "proj-1"
        user_id = "user-1"
        user_role = "engineer"

    requested: list[dict] = []

    async def _no_pending(self, context, step):  # never reached
        requested.append(step.parameters)
        return "pa-should-not-exist"

    from engine.unified_chat_core import AgentRunStore

    monkeypatch.setattr(AgentRunStore, "create_pending_approval_for_step", _no_pending)
    out = await chat_trust.execute_chat_tool(
        "request_engineering_study", {"study_type": "arc_flash"}, context=_Ctx(), system_data=None
    )
    assert out["status"] == "ERROR" and out["code"] == ARC_FLASH_SIMPLIFIED_BLOCKED
    assert requested == []

    # A completed simplified result IS in the store — the read tool must still refuse it.
    class _FakeExec:
        def __init__(self, rows):
            self.rows = rows

        def scalars(self):
            return self

        def all(self):
            return list(self.rows)

        def one_or_none(self):
            return self.rows[0] if self.rows else None

        def where(self, *a, **k):  # the tenant/type filters are applied on a cloned statement
            return self

    class _FakeDB:
        """First execute(): the caller's own project; then the persisted study rows."""

        calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, stmt):
            _FakeDB.calls += 1
            if _FakeDB.calls == 1:
                return _FakeExec(
                    [
                        SimpleNamespace(
                            id="proj-1", created_by="user-1", tenant_id="tenant-1", status="active"
                        )
                    ]
                )
            captured["stmt"] = stmt
            return _FakeExec(
                [
                    SimpleNamespace(
                        study_type="arc_flash",
                        completed_at=None,
                        created_at=None,
                        results=dict(SIMPLIFIED_RESULT),
                    )
                ]
            )

    captured: dict = {}

    import api.database as db_mod

    monkeypatch.setattr(db_mod, "async_session", lambda: _FakeDB())
    out = await chat_trust.execute_chat_tool(
        "get_study_results", {"study_type": "arc_flash"}, context=_Ctx(), system_data=None
    )
    assert out["status"] == "ERROR" and out["code"] == ARC_FLASH_SIMPLIFIED_BLOCKED
    # Without a type filter the tool excludes arc-flash rows at the query level (never served).
    out = await chat_trust.execute_chat_tool(
        "get_study_results", {}, context=_Ctx(), system_data=None
    )
    assert "arc_flash" not in json.dumps(out)
    assert str(captured["stmt"]).lower().count("arc_flash") >= 1 or out["status"] == "NOT_FOUND"


# ── agents: ArcFlashAgent.execute and the DesignAgent cross-check ────────────


@pytest.mark.asyncio
async def test_arc_flash_agent_execute_is_blocked_before_any_calculation(monkeypatch):
    from agents.arc_flash_agent import ArcFlashAgent
    from agents.models import AgentStatus, EngineeringTask, StudyType
    from fault_analysis import arc_flash_engine

    def _must_not_run(*_a, **_k):
        raise AssertionError("the simplified engine must not be reached")

    monkeypatch.setattr(arc_flash_engine.ArcFlashEngine, "calculate", _must_not_run)
    monkeypatch.setattr(arc_flash_engine.ArcFlashEngine, "calculate_incident_energy", _must_not_run)
    res = await ArcFlashAgent().execute(
        EngineeringTask(
            task_id="af-1",
            description="arc flash",
            study_types=[StudyType.ARC_FLASH],
            parameters={"analysis_type": "full", **ARC_FLASH_PARAMS},
        )
    )
    assert res.status == AgentStatus.FAILED
    assert res.data.get("error_code") == ARC_FLASH_SIMPLIFIED_BLOCKED
    assert any(ARC_FLASH_SIMPLIFIED_BLOCKED in e for e in res.validation_errors)
    assert "incident_energy_cal_per_cm2" not in res.data and "arc_flash_boundary_mm" not in res.data


@pytest.mark.asyncio
async def test_design_agent_cross_check_reports_the_block_and_emits_no_arc_flash_numbers(
    monkeypatch,
):
    from agents.design_agent import DesignAgent
    from agents.models import EngineeringTask

    def _must_not_run(*_a, **_k):
        raise AssertionError("the simplified engine must not be reached")

    monkeypatch.setattr("agents.arc_flash_agent.ArcFlashAgent.execute", _must_not_run)
    monkeypatch.setattr(
        "agents.arc_flash_agent.ArcFlashAgent.calculate_incident_energy", _must_not_run
    )
    validations = await DesignAgent()._run_cross_agent_validations(
        task=EngineeringTask(task_id="gd-1", description="design", study_types=[], parameters={}),
        params={
            "primary_voltage_kv": 132.0,
            "secondary_voltage_kv": 33.0,
            "total_load_mva": 40.0,
            "pcc_fault_mva": 2500.0,
            "num_feeders": 4,
        },
        topology={"switchgear": {}},
        primary_kv=132.0,
        secondary_kv=33.0,
        selected_xfmr_mva=40.0,
        percent_z=12.0,
        num_transformers=2,
        i_secondary_a=700.0,
        i_feeder_a=175.0,
    )
    af = validations["arc_flash"]
    assert af["status"] == "blocked"
    assert af["code"] == ARC_FLASH_SIMPLIFIED_BLOCKED
    assert af["validation_status"] is not True
    assert (
        af["incident_energy_cal_cm2"] is None
        and af["arc_flash_boundary_mm"] is None
        and af["ppe_level"] is None
    )
    assert validations["blocked_checks"] == ["arc_flash"]
    # the other cross-checks still ran and are reported
    assert validations["short_circuit"]["secondary_bus_fault_ka"] > 0
    assert validations["cable_sizing"]["validation_status"] is True
    assert validations["protection_coordination"]["validation_status"] is True


def test_generative_design_chat_format_states_the_block_instead_of_numbers():
    from engine.arc_flash_policy import arc_flash_blocked_result
    from engine.unified_chat_core import format_generative_design_response

    text = format_generative_design_response(
        {
            "summary": {},
            "topology": {"transformers": []},
            "validations": {
                "short_circuit": {"validation_status": True},
                "arc_flash": {
                    **arc_flash_blocked_result(),
                    "status": "blocked",
                    "validation_status": False,
                },
                "cable_sizing": {},
                "protection_coordination": {},
                "overall_valid": True,
                "blocked_checks": ["arc_flash"],
            },
        }
    )
    assert "cal/cm" not in text
    assert "BLOCKED" in text and ARC_FLASH_SIMPLIFIED_BLOCKED in text
    assert "None" not in text.split("Arc Flash", 1)[1].split("\n", 1)[0]


# ── reports: PDF / Excel export and the PE stamp ─────────────────────────────


def _study(study_type: str, results: dict) -> dict:
    return {
        "study_type": study_type,
        "status": "completed",
        "created_at": "2026-12-29T10:00:00Z",
        "results": results,
    }


def test_pdf_export_withholds_simplified_arc_flash_results_and_says_so():
    from api.services.export_generator import generate_pdf_export

    studies = [
        _study("load_flow", {"converged": True, "iterations": 4}),
        _study(
            "arc_flash",
            {
                "locations": [
                    {
                        "equipment": "SWG-1",
                        "voltage_kv": 13.8,
                        "incident_energy_cal_cm2": 6.83,
                        "arc_flash_boundary_mm": 1250.4,
                        "ppe_category": "2",
                    }
                ]
            },
        ),
    ]
    text = _pdf_text(generate_pdf_export("Plant A", studies))
    assert "6.83" not in text and "1250" not in text and "SWG-1" not in text
    assert (
        "Category 2" not in text and "PPE" not in text.split("withheld")[0].split("Arc Flash")[-1]
    )
    assert ARC_FLASH_SIMPLIFIED_BLOCKED in text
    assert "Load Flow" in text  # the other study is still reported


def test_pdf_export_fails_closed_when_only_arc_flash_results_exist():
    from api.services.export_generator import generate_pdf_export

    with pytest.raises(ValueError, match="NO_STUDY_RESULTS"):
        generate_pdf_export("Plant B", [_study("arc_flash", dict(SIMPLIFIED_RESULT))])


def test_excel_export_withholds_simplified_arc_flash_results():
    from openpyxl import load_workbook

    from api.services.export_generator import generate_excel_export

    studies = [
        _study(
            "short_circuit", {"faults": [{"bus": "Bus 1", "ik_ss": 24.2, "ip": 61.5, "sk": 691.0}]}
        ),
        _study(
            "arc_flash",
            {
                "locations": [
                    {
                        "equipment": "SWG-1",
                        "incident_energy_cal_cm2": 6.83,
                        "arc_flash_boundary_mm": 1250.4,
                        "ppe_category": "2",
                    }
                ]
            },
        ),
    ]
    wb = load_workbook(io.BytesIO(generate_excel_export("Plant A", studies)))
    cells = [
        str(c.value)
        for ws in wb.worksheets
        for row in ws.iter_rows()
        for c in row
        if c.value is not None
    ]
    joined = "\n".join(cells)
    assert "6.83" not in joined and "1250.4" not in joined and "SWG-1" not in joined
    assert any(ARC_FLASH_SIMPLIFIED_BLOCKED in c for c in cells)
    assert any("24.2" in c for c in cells)  # short circuit still exported


def test_pe_stamp_refuses_to_certify_simplified_arc_flash_results():
    from api.pe_stamp import PEStamp

    with pytest.raises(ValueError, match=ARC_FLASH_SIMPLIFIED_BLOCKED):
        PEStamp.sign_study(
            [_study("load_flow", {"converged": True}), _study("arc_flash", dict(SIMPLIFIED_RESULT))]
        )
    with pytest.raises(ValueError, match=ARC_FLASH_SIMPLIFIED_BLOCKED):
        PEStamp.sign_study({"study_type": "arc_flash", "results": dict(SIMPLIFIED_RESULT)})


# ── API reads + benchmark export ─────────────────────────────────────────────


def test_projects_api_never_serves_persisted_arc_flash_numbers():
    from api.projects import StudyResultResponse

    row = SimpleNamespace(
        id="sr-1",
        project_id="p-1",
        study_type="arc_flash",
        status="completed",
        config={},
        results=dict(SIMPLIFIED_RESULT),
        error_message=None,
        created_at=None,
        completed_at=None,
        created_by="u",
        tenant_id="t",
    )
    out = StudyResultResponse.model_validate(row)
    assert out.results["blocked"] == ARC_FLASH_SIMPLIFIED_BLOCKED
    assert "incident_energy" not in json.dumps(out.results) and "6.83" not in json.dumps(
        out.results
    )

    other = StudyResultResponse.model_validate(
        SimpleNamespace(**{**vars(row), "study_type": "load_flow", "results": {"converged": True}})
    )
    assert other.results == {"converged": True}


def test_projects_api_refuses_to_queue_an_arc_flash_study(client):
    resp = client.post(
        "/api/v1/projects/any-project/studies",
        headers=_auth_headers(),
        json={"study_type": "arc_flash", "config": {}},
    )
    assert resp.status_code == 403, resp.text
    assert ARC_FLASH_SIMPLIFIED_BLOCKED in resp.text


@pytest.mark.asyncio
async def test_benchmark_export_never_calls_the_simplified_engine(monkeypatch):
    import api.export as export_mod
    from engine.engine import PowerSystemEngine

    def _must_not_run(*_a, **_k):
        raise AssertionError("the simplified engine must not be reached")

    monkeypatch.setattr(PowerSystemEngine, "run_arc_flash", _must_not_run)
    monkeypatch.setattr(export_mod, "_IEEE_STUDY_CACHE", {})
    studies = await export_mod._get_project_studies("ieee-9bus", db=None)
    results = studies[0].results
    assert "incident_energy_cal_per_cm2" not in results and "arc_flash_boundary_mm" not in results


def test_mastra_python_sandbox_cannot_import_the_engine():
    from security.secure_executor import ALLOWED_IMPORT_NAMES

    assert not {"engine", "fault_analysis", "agents", "services", "api"} & set(ALLOWED_IMPORT_NAMES)


def test_arc_flash_prompts_do_not_promise_simplified_results():
    """The arc flash prompt must tell the model that no value may be produced until certification."""
    text = (
        Path(__file__).resolve().parent.parent / "prompts" / "arcflash_agent.prompt.yaml"
    ).read_text(encoding="utf-8")
    assert ARC_FLASH_SIMPLIFIED_BLOCKED in text or "not certified" in text.lower()


# ── Review round 3: every export format ───────────────────────────────────────


def _study(study_type: str, results: dict):
    return SimpleNamespace(
        study_type=study_type,
        status="completed",
        results=results,
        created_at=None,
        completed_at=None,
        id=f"{study_type}-1",
        parameters={},
    )


async def _export(monkeypatch, studies, export_type: str):
    from api import export as export_mod

    monkeypatch.setattr(export_mod, "is_feature_enabled", lambda *a, **k: True)

    async def _studies(project_id, db, tenant_id=None):
        return list(studies)

    async def _owned(project_id, user, db):
        return SimpleNamespace(
            id="p1",
            name="Plant",
            tenant_id="t1",
            status="active",
            created_by="u1",
            system_config={},
        )

    captured: dict = {}

    async def _finalize(**kwargs):
        captured[kwargs["export_type"]] = kwargs["content"]
        return kwargs["content"]

    monkeypatch.setattr(export_mod, "_get_project_studies", _studies)
    monkeypatch.setattr(export_mod, "_load_owned_project", _owned)
    monkeypatch.setattr(export_mod, "_finalize_export_response", _finalize)
    user = SimpleNamespace(user_id="u1", tenant_id="t1", role="engineer")
    handler = {"csv": export_mod.export_csv, "json": export_mod.export_json}[export_type]
    await handler("p1", db=None, auth=user)
    return captured[export_type]


@pytest.mark.asyncio
async def test_csv_and_json_exports_never_serve_persisted_arc_flash_results(monkeypatch):
    """PDF and Excel dropped the quarantined study; the CSV and JSON routes still wrote the raw
    `results` of every completed study — incident energy, boundary and PPE included."""
    studies = [
        _study(
            "arc_flash",
            {
                "incident_energy_cal_per_cm2": 9.9,
                "arc_flash_boundary_mm": 1250.0,
                "ppe_category": 3,
            },
        ),
        _study("load_flow", {"converged": True, "total_losses_mw": 0.125}),
    ]
    for export_type in ("csv", "json"):
        content = await _export(monkeypatch, studies, export_type)
        text = content.decode("utf-8") if isinstance(content, bytes) else str(content)
        assert "9.9" not in text and "1250" not in text and "ppe_category" not in text, export_type
        assert "load_flow" in text and "0.125" in text, export_type


@pytest.mark.asyncio
async def test_csv_and_json_exports_fail_closed_when_only_arc_flash_results_exist(monkeypatch):
    from fastapi import HTTPException

    studies = [_study("arc_flash", {"incident_energy_cal_per_cm2": 9.9})]
    for export_type in ("csv", "json"):
        with pytest.raises(HTTPException) as exc_info:
            await _export(monkeypatch, studies, export_type)
        assert exc_info.value.status_code == 409, export_type
