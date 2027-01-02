"""tests/test_arc_flash_reference_consumers.py — every consumer of arc flash results on the
IEEE 1584-2018 reference path (owner round 4, stage 3).

While the reference path is closed every consumer behaves exactly as before (the simplified model
stays quarantined — tests/test_arc_flash_simplified_block.py). When it is open, a result that
carries every marker of the reference reaches the user through the capability policy, the studies
API, the projects API, the chat tools, the PDF and Excel reports, the label and the PE stamp —
with incident energy and arc flash boundary only and no PPE category anywhere. A simplified
payload is still withheld on every one of these paths.
"""

from __future__ import annotations

import asyncio
import importlib
import io
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.test_arc_flash_reference_path import D2, FLAG_ENV, RECORD_ENV, _record

SIMPLIFIED_RESULT = {
    "model_type": "simplified_empirical",
    "compliance_status": "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
    "incident_energy_cal_per_cm2": 6.83,
    "arc_flash_boundary_mm": 1250.4,
    "ppe_level": "2",
}
ADMIN_TENANT = "00000000-0000-0000-0000-000000000000"
PE_KEY = "unit-test-pe-stamp-key-0123456789"


@pytest.fixture
def reference_open(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(FLAG_ENV, "1")
    monkeypatch.setenv(RECORD_ENV, json.dumps(_record()))
    monkeypatch.delenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", raising=False)


@pytest.fixture
def reference_closed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(FLAG_ENV, raising=False)
    monkeypatch.delenv(RECORD_ENV, raising=False)
    monkeypatch.setenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", str(Path(__file__).parent / "no-such-record.json"))


def _reference_result(**params: Any) -> dict[str, Any]:
    from fault_analysis.arc_flash_reference import calculate_reference_arc_flash

    return calculate_reference_arc_flash({**D2, **params})


def _grant_store(grants: set[tuple[str, str, str]]):
    """A pilot store that holds exactly the given (user, tenant, capability) grants."""

    class _Store:
        def verify_grant(self, user_id, tenant_id, capability_id):
            if (user_id, tenant_id, capability_id) in grants:
                return True, "granted", None
            return False, "PILOT_GRANT_REQUIRED: no grant for this user", None

    return _Store()


def _patch_pilot_store(monkeypatch: pytest.MonkeyPatch, grants: set[tuple[str, str, str]]) -> None:
    """The grant store at its source and under every name it was imported by."""
    import services.pilot_entitlements

    store = lambda: _grant_store(grants)  # noqa: E731
    monkeypatch.setattr(services.pilot_entitlements, "get_pilot_store", store)
    for name in ("services.execution_policy", "services.execution_orchestrator"):
        module = importlib.import_module(name)
        if hasattr(module, "get_pilot_store"):
            monkeypatch.setattr(module, "get_pilot_store", store)


# ── capability lifecycle and execution policy ────────────────────────────────


def test_closed_the_capability_stays_disabled_and_the_policy_refuses(reference_closed):
    from engine.arc_flash_policy import arc_flash_lifecycle_status
    from services.execution_policy import evaluate_canonical_execution_policy

    assert arc_flash_lifecycle_status("arc_flash", "disabled") == "disabled"
    assert arc_flash_lifecycle_status("load_flow", "production") == "production"
    allowed, reason, _message, cap = evaluate_canonical_execution_policy("arc_flash", user_role="admin")
    assert allowed is False and reason == "CAPABILITY_DISABLED"
    assert cap is not None and cap.capability_id == "arc_flash"


def test_open_the_capability_runs_as_pilot_and_nothing_else_changes(reference_open):
    from engine.arc_flash_policy import arc_flash_lifecycle_status

    assert arc_flash_lifecycle_status("arc_flash", "disabled") == "pilot"
    assert arc_flash_lifecycle_status("something_else", "disabled") == "disabled"
    assert arc_flash_lifecycle_status("load_flow", "production") == "production"


def test_open_the_pilot_rules_apply_role_then_grant(reference_open, monkeypatch: pytest.MonkeyPatch):
    from services.execution_policy import evaluate_canonical_execution_policy

    _patch_pilot_store(monkeypatch, set())
    # an engineer is not a pilot role: refused before any grant is consulted
    allowed, reason, _message, _cap = evaluate_canonical_execution_policy(
        "arc_flash", user_id="u1", tenant_id="t1", user_role="engineer"
    )
    assert allowed is False and reason == "AUTHORIZATION_DENIED"
    # a pilot role without a grant: the grant is required
    allowed, reason, _message, _cap = evaluate_canonical_execution_policy(
        "arc_flash", user_id="u1", tenant_id="t1", user_role="lead_engineer"
    )
    assert allowed is False and reason == "PILOT_GRANT_REQUIRED"
    # a pilot role with the grant passes the policy
    _patch_pilot_store(monkeypatch, {("u1", "t1", "arc_flash")})
    allowed, reason, _message, _cap = evaluate_canonical_execution_policy(
        "arc_flash", user_id="u1", tenant_id="t1", user_role="lead_engineer"
    )
    assert allowed is True, reason


def test_open_a_pilot_with_a_grant_executes_the_reference(reference_open, monkeypatch: pytest.MonkeyPatch):
    from services.execution_orchestrator import get_execution_orchestrator
    from services.execution_request import ExecutionRequest

    _patch_pilot_store(monkeypatch, {("u1", "t1", "arc_flash")})

    def _no_simplified(*_a, **_k):
        raise AssertionError("the simplified model must not run on the reference path")

    monkeypatch.setattr("fault_analysis.arc_flash_engine.ArcFlashEngine.calculate", _no_simplified)

    res = asyncio.run(
        get_execution_orchestrator().execute(
            ExecutionRequest(
                capability_id="arc_flash",
                tenant_id="t1",
                user_id="u1",
                user_role="lead_engineer",
                input={"parameters": dict(D2)},
            )
        )
    )
    assert res.status != "rejected", getattr(res, "errors", None)
    data = res.data if isinstance(res.data, dict) else {}
    assert data.get("model_type") == "ieee1584_2018_reference"
    assert data["incident_energy_cal_cm2"] == pytest.approx(53.156 / 4.184, abs=2e-3)
    assert "ppe_level" not in data and "ppe_category" not in data


def test_open_without_a_grant_the_orchestrator_demands_one(reference_open, monkeypatch: pytest.MonkeyPatch):
    from services.execution_orchestrator import get_execution_orchestrator
    from services.execution_request import ExecutionRequest

    _patch_pilot_store(monkeypatch, set())
    res = asyncio.run(
        get_execution_orchestrator().execute(
            ExecutionRequest(
                capability_id="arc_flash",
                tenant_id="t1",
                user_id="u1",
                user_role="lead_engineer",
                input={"parameters": dict(D2)},
            )
        )
    )
    assert res.status == "rejected"
    assert any("PILOT_GRANT_REQUIRED" in e for e in res.errors), res.errors


def test_closed_the_catalog_still_lists_it_as_disabled(reference_closed):
    from api.shared_handlers import build_study_types_catalog

    info = build_study_types_catalog()
    entry = next(s for s in info["disabled_studies"] if s["study_type"] == "arc_flash")
    assert entry["reason"] == "CAPABILITY_DISABLED"


def test_open_the_catalog_no_longer_lists_it_as_capability_disabled(reference_open, monkeypatch: pytest.MonkeyPatch):
    from api.shared_handlers import build_study_types_catalog

    info = build_study_types_catalog()
    disabled = {s["study_type"]: s for s in info["disabled_studies"]}
    assert disabled.get("arc_flash", {}).get("reason") != "CAPABILITY_DISABLED"


# ── studies API ─────────────────────────────────────────────────────────────


def _auth_headers(user_id: str = "test-admin-id") -> dict[str, str]:
    import jwt as pyjwt

    from api.csrf import generate_csrf_token
    from api.dependencies import JWT_ALGORITHM, JWT_SECRET_KEY

    now = time.time()
    token = pyjwt.encode(
        {"sub": user_id, "type": "access", "iat": int(now), "exp": int(now) + 600},
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    return {"Authorization": f"Bearer {token}", "X-CSRF-Token": generate_csrf_token()}


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    from api.routes import app

    with TestClient(app) as c:
        yield c


def test_closed_studies_api_refuses_arc_flash(client, reference_closed):
    resp = client.post("/api/v1/studies/run", headers=_auth_headers(), json={"study_type": "arc_flash", "parameters": D2})
    assert resp.status_code == 403
    assert "incident_energy" not in resp.text


def test_open_studies_api_serves_the_reference_result(client, reference_open, monkeypatch: pytest.MonkeyPatch):
    _patch_pilot_store(monkeypatch, {("test-admin-id", ADMIN_TENANT, "arc_flash")})
    resp = client.post("/api/v1/studies/run", headers=_auth_headers(), json={"study_type": "arc_flash", "parameters": D2})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    data = body.get("result") if isinstance(body.get("result"), dict) else body
    assert data["model_type"] == "ieee1584_2018_reference"
    assert data["incident_energy_cal_cm2"] == pytest.approx(53.156 / 4.184, abs=2e-3)
    assert data["incident_energy_at_full_arc_current"] == pytest.approx(2.7689, abs=2e-3)
    assert data["arc_flash_boundary_mm"] == pytest.approx(2669, abs=1)
    text = json.dumps(body)
    assert "ppe_level" not in text and "ppe_category" not in text and "PPE Cat" not in text
    chart = data.get("chart_payload") or {}
    if chart:
        assert chart.get("ppe_category") is None
        assert chart.get("governing_case") == "reduced"


def test_open_studies_api_refuses_an_incomplete_input(client, reference_open, monkeypatch: pytest.MonkeyPatch):
    _patch_pilot_store(monkeypatch, {("test-admin-id", ADMIN_TENANT, "arc_flash")})
    incomplete = {k: v for k, v in D2.items() if k != "arc_gap_mm"}
    resp = client.post("/api/v1/studies/run", headers=_auth_headers(), json={"study_type": "arc_flash", "parameters": incomplete})
    assert resp.status_code in (400, 422), resp.text
    assert "arc_gap_mm" in resp.text
    assert "incident_energy" not in resp.text


# ── projects API ────────────────────────────────────────────────────────────


def test_projects_response_serves_a_reference_result_while_open(reference_open):
    from api.projects import StudyResultResponse

    row = StudyResultResponse(
        id="r1",
        project_id="p1",
        study_type="arc_flash",
        status="completed",
        config={"parameters": D2},
        results=_reference_result(),
        created_by="u1",
    )
    assert row.results["model_type"] == "ieee1584_2018_reference"
    assert row.results["incident_energy_cal_cm2"] == pytest.approx(53.156 / 4.184, abs=2e-3)


def test_projects_response_withholds_everything_while_closed(reference_closed):
    from api.projects import StudyResultResponse
    from engine.arc_flash_policy import ARC_FLASH_SIMPLIFIED_BLOCKED

    for results in (_reference_result(), SIMPLIFIED_RESULT, None):
        row = StudyResultResponse(
            id="r1", project_id="p1", study_type="arc_flash", status="completed",
            config={"x": 1}, results=results, created_by="u1",
        )
        assert row.results["blocked"] == ARC_FLASH_SIMPLIFIED_BLOCKED
        assert "incident_energy" not in json.dumps(row.results)


def test_projects_response_keeps_a_simplified_result_withheld_while_open(reference_open):
    from api.projects import StudyResultResponse
    from engine.arc_flash_policy import ARC_FLASH_SIMPLIFIED_BLOCKED

    row = StudyResultResponse(
        id="r1", project_id="p1", study_type="arc_flash", status="completed",
        config={"x": 1}, results=SIMPLIFIED_RESULT, created_by="u1",
    )
    assert row.results["blocked"] == ARC_FLASH_SIMPLIFIED_BLOCKED


def test_projects_queue_endpoint_follows_the_gate(client):
    body = {"study_type": "arc_flash", "config": {}}
    headers = _auth_headers()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv(FLAG_ENV, "1")
        mp.setenv(RECORD_ENV, json.dumps(_record()))
        mp.delenv("ARC_FLASH_REFERENCE_APPROVAL_FILE", raising=False)
        opened = client.post("/api/v1/projects/no-such-project/studies", headers=headers, json=body)
    assert "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED" not in opened.text
    closed = client.post("/api/v1/projects/no-such-project/studies", headers=headers, json=body)
    assert closed.status_code == 403 and "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED" in closed.text


# ── chat ─────────────────────────────────────────────────────────────────────


class _ChatContext:
    active_revision = "r1"
    session_id = "s1"
    tenant_id = "tenant-1"
    user_id = "user-1"
    project_id = "proj-1"
    user_role = "lead_engineer"


class _RecordingOrchestrator:
    executed: list[str] = []
    last_parameters: dict | None = None

    async def execute_study(self, **kwargs):
        from services.execution_request import CanonicalExecutionResult

        self.executed.append("executed")
        _RecordingOrchestrator.last_parameters = kwargs.get("parameters")
        # the real result type: the chat serialises it with model_dump (PR #837)
        return CanonicalExecutionResult(
            execution_id="exec-1",
            request_id="req-1",
            capability_id=str(kwargs.get("study_type") or "arc_flash"),
            tenant_id=str(kwargs.get("tenant_id") or "tenant-1"),
            user_id=str(kwargs.get("user_id") or "user-1"),
            data={"recorded": True},
        )


def test_chat_study_intent_follows_the_gate(reference_open, monkeypatch):
    import agents.orchestrator as orchestrator_module
    from engine import unified_chat_core as core
    from tests.test_arc_flash_reference_path import D2

    monkeypatch.setattr(orchestrator_module, "ChiefEngineeringOrchestrator", _RecordingOrchestrator)
    monkeypatch.setattr(core, "validate_study_inputs_zero_guessing", lambda *a, **k: (True, []))
    _RecordingOrchestrator.executed = []
    _RecordingOrchestrator.last_parameters = None
    out = asyncio.run(
        core.dispatch_chat_to_orchestrator(
            # owner item 3d: the study runs on the inputs the user wrote explicitly, nothing else
            prompt="Run the arc flash study:\n" + "\n".join(f"{k}: {v}" for k, v in D2.items()),
            context=_ChatContext(),
            study_type="arc_flash",
            system_data={"buses": [1]},
        )
    )
    assert out.get("code") != "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED"
    assert _RecordingOrchestrator.executed == ["executed"]
    # the explicit pairs of the prompt are what the study receives — nothing was assumed
    assert _RecordingOrchestrator.last_parameters["bolted_fault_current_ka"] == D2["bolted_fault_current_ka"]
    assert _RecordingOrchestrator.last_parameters["clearing_time_reduced_s"] == D2["clearing_time_reduced_s"]
    assert out["result"]["data"]["recorded"] is True


def test_chat_study_intent_with_no_written_inputs_never_runs(reference_open, monkeypatch):
    """A bare request carries no input: the study is not run and nothing is assumed."""
    import agents.orchestrator as orchestrator_module
    from engine import unified_chat_core as core

    monkeypatch.setattr(orchestrator_module, "ChiefEngineeringOrchestrator", _RecordingOrchestrator)
    _RecordingOrchestrator.executed = []
    out = asyncio.run(
        core.dispatch_chat_to_orchestrator(
            prompt="arc flash", context=_ChatContext(), study_type="arc_flash", system_data={"buses": [1]}
        )
    )
    assert out["orchestrated"] is False
    assert "voltage_kv" in out["missing_fields"] and "clearing_time_reduced_s" in out["missing_fields"]
    assert "result" not in out
    assert _RecordingOrchestrator.executed == []


def test_chat_study_intent_is_blocked_while_closed(reference_closed, monkeypatch):
    import agents.orchestrator as orchestrator_module
    from engine import unified_chat_core as core

    monkeypatch.setattr(orchestrator_module, "ChiefEngineeringOrchestrator", _RecordingOrchestrator)
    _RecordingOrchestrator.executed = []
    out = asyncio.run(
        core.dispatch_chat_to_orchestrator(
            prompt="arc flash", context=_ChatContext(), study_type="arc_flash", system_data={"buses": [1]}
        )
    )
    assert out.get("code") == "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED"
    assert _RecordingOrchestrator.executed == []


class _ToolContext:
    tenant_id = "tenant-1"
    project_id = "proj-1"
    user_id = "user-1"
    user_role = "engineer"


def test_chat_tools_are_blocked_while_closed(reference_closed, monkeypatch):
    import api.chat_trust as chat_trust
    from engine.unified_chat_core import AgentRunStore

    async def _no_pending(self, context, step):
        raise AssertionError("no approval may be created while the path is closed")

    monkeypatch.setattr(AgentRunStore, "create_pending_approval_for_step", _no_pending)
    out = asyncio.run(
        chat_trust.execute_chat_tool("request_engineering_study", {"study_type": "arc_flash"}, context=_ToolContext(), system_data=None)
    )
    assert out["status"] == "ERROR" and out["code"] == "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED"


def test_open_chat_study_request_is_not_blocked_by_the_quarantine(reference_open):
    import api.chat_trust as chat_trust

    out = asyncio.run(
        chat_trust.execute_chat_tool("request_engineering_study", {"study_type": "arc_flash"}, context=_ToolContext(), system_data=None)
    )
    assert out.get("code") != "ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED"


# ── PE stamp ─────────────────────────────────────────────────────────────────


def test_open_pe_stamp_signs_a_reference_result_and_says_what_it_is(reference_open, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PE_STAMP_HMAC_KEY", PE_KEY)
    from api.pe_stamp import PEStamp

    payload = {"study_type": "arc_flash", **_reference_result()}
    record = PEStamp.sign_study(payload, certified_date="2027-01-02 00:00:00 UTC")
    assert record.standards_statement.startswith("Calculations executed")
    assert "incident energy method" in record.standards_statement
    assert "no PPE category is assigned" in record.standards_statement
    assert PEStamp.verify(payload, record) is True
    # a list payload (the export path) is stamped the same way
    listed = PEStamp.sign_study([payload], certified_date="2027-01-02 00:00:00 UTC")
    assert "no PPE category is assigned" in listed.standards_statement


def test_pe_stamp_still_refuses_simplified_results_while_open(reference_open, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PE_STAMP_HMAC_KEY", PE_KEY)
    from api.pe_stamp import PEStamp

    with pytest.raises(ValueError, match="CANNOT_CERTIFY_ARC_FLASH"):
        PEStamp.sign_study({"study_type": "arc_flash", **SIMPLIFIED_RESULT})
    with pytest.raises(ValueError, match="CANNOT_CERTIFY_ARC_FLASH"):
        PEStamp.sign_study([{"study_type": "load_flow"}, {"study_type": "arc_flash", **SIMPLIFIED_RESULT}])


def test_pe_stamp_refuses_a_stored_reference_result_while_closed(reference_closed, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PE_STAMP_HMAC_KEY", PE_KEY)
    from api.pe_stamp import PEStamp

    with pytest.raises(ValueError, match="CANNOT_CERTIFY_ARC_FLASH"):
        PEStamp.sign_study({"study_type": "arc_flash", **_reference_result()})


def test_pe_stamp_statement_is_unchanged_for_other_studies(reference_open, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PE_STAMP_HMAC_KEY", PE_KEY)
    from api.pe_stamp import DEFAULT_STANDARDS_STATEMENT, PEStamp

    record = PEStamp.sign_study({"study_type": "load_flow", "converged": True}, certified_date="2027-01-02 00:00:00 UTC")
    assert record.standards_statement == DEFAULT_STANDARDS_STATEMENT


# ── reports (PDF, Excel) ─────────────────────────────────────────────────────


def _pdf_text(pdf_bytes: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf_bytes)).pages)


def _study(results: dict[str, Any]) -> dict[str, Any]:
    return {"study_type": "arc_flash", "status": "completed", "created_at": datetime.now(UTC), "results": results}


def test_open_pdf_report_prints_the_reference_values_and_no_ppe_category(reference_open):
    from api.services.export_generator import generate_pdf_export

    text = _pdf_text(generate_pdf_export("Reference project", [_study(_reference_result())]))
    assert "12.705" in text  # governing incident energy (53.156 J/cm²)
    assert "2.769" in text  # full-current case
    assert "2669" in text  # arc flash boundary
    assert "no PPE category is assigned" in text
    assert "PPE Category" not in text and "WITHHELD" not in text


def test_open_excel_report_has_the_reference_sheet_without_a_ppe_column(reference_open):
    import openpyxl

    from api.services.export_generator import generate_excel_export

    workbook = openpyxl.load_workbook(io.BytesIO(generate_excel_export("Reference project", [_study(_reference_result())])))
    assert "Arc Flash (IEEE 1584)" in workbook.sheetnames
    rows = list(workbook["Arc Flash (IEEE 1584)"].iter_rows(values_only=True))
    header = [str(c) for c in rows[0]]
    assert not any("PPE" in h for h in header)
    assert "Governing incident energy (cal/cm²)" in header
    values = dict(zip(header, rows[1]))
    assert values["Governing incident energy (cal/cm²)"] == pytest.approx(53.156 / 4.184, abs=2e-3)
    assert values["Governing case"] == "reduced"
    assert values["Incident energy, full current case (cal/cm²)"] == pytest.approx(2.7689, abs=2e-3)


def test_reports_still_drop_simplified_results_while_open(reference_open):
    """A simplified result alone never makes a report (review item 2) — unchanged on the open path."""
    from api.services.export_generator import generate_pdf_export

    with pytest.raises(ValueError, match="NO_STUDY_RESULTS"):
        generate_pdf_export("Quarantined project", [_study(SIMPLIFIED_RESULT)])


# ── label ────────────────────────────────────────────────────────────────────


def test_open_label_from_a_reference_result_has_no_ppe_category(reference_open):
    from fault_analysis.arc_flash_labels import ArcFlashLabelSpec

    spec = ArcFlashLabelSpec.from_reference_result("MCC-1", _reference_result())
    assert spec.incident_energy_cal_cm2 == pytest.approx(53.156 / 4.184, abs=2e-3)
    assert spec.governing_case == "reduced"
    assert spec.reference["commit"].startswith("2a4bd82")
    svg = spec.to_svg()
    assert "PPE Category" not in svg
    assert "no PPE category assigned" in svg and "reference 2a4bd82" in svg
    assert "12.70" in svg
    data = spec.to_dict()
    assert data["ppe_level"] == "" and data["reference"]["commit"].startswith("2a4bd82")


def test_label_refuses_a_simplified_result_while_open(reference_open):
    from fault_analysis.arc_flash_labels import ArcFlashLabelSpec

    with pytest.raises(ValueError, match="not a result of the IEEE 1584-2018 reference path"):
        ArcFlashLabelSpec.from_reference_result("MCC-1", SIMPLIFIED_RESULT)


def test_label_refuses_a_reference_result_while_closed(reference_closed):
    from fault_analysis.arc_flash_labels import ArcFlashLabelSpec

    with pytest.raises(ValueError):
        ArcFlashLabelSpec.from_reference_result("MCC-1", _reference_result())


def test_certified_label_path_is_unchanged(reference_open):
    """The legacy certified-label entry point still refuses anything but a certified result."""
    from fault_analysis.arc_flash_labels import ArcFlashLabelSpec

    with pytest.raises(ValueError):
        ArcFlashLabelSpec.from_calculation_result("MCC-1", _reference_result())


# ── study executor ───────────────────────────────────────────────────────────


def test_open_executor_needs_an_explicit_voltage(reference_open):
    from services.study_executor import STUDY_DISPATCH, StudyExecutor

    params = {k: v for k, v in D2.items() if k != "voltage_kv"}
    with pytest.raises(ValueError, match="voltage_kv is required"):
        StudyExecutor()._dispatch_native(STUDY_DISPATCH["arc_flash"], None, params)


def test_reference_chart_payload_carries_no_category(reference_open):
    from services.study_executor import _build_chart_payload

    payload = _build_chart_payload("arc_flash", _reference_result())
    assert payload["kind"] == "arc_flash"
    assert payload["ppe_category"] is None
    assert payload["governing_case"] == "reduced"
    assert payload["calculation_engine"] == "arcflash@2a4bd82"
