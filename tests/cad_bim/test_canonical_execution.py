"""Stage 8 — Verification suite for canonical CAD/BIM capability registration & agent_executor routing."""

from __future__ import annotations

import time

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

import api.agent_executor as agent_exec
from api.approvals import _session_auto_approve
from api.dependencies import (
    JWT_ALGORITHM,
    JWT_SECRET_KEY,
    CurrentUser,
    get_current_user_from_header,
)
from api.routes import app
from api.session_ownership import _flags as _session_flags
from engine.capability_registry import get_capability_registry


@pytest.fixture(autouse=True)
def _register_canonical_executors():
    agent_exec.reset_agent_exec_state()
    agent_exec.register_executor("run_python", agent_exec._run_python_executor)
    agent_exec.register_executor("canonical_orchestrator", agent_exec._canonical_orchestrator_executor)
    agent_exec.register_executor("execution_orchestrator", agent_exec._canonical_orchestrator_executor)
    agent_exec.register_executor("cad_bim_export", agent_exec._cad_bim_export_executor)
    agent_exec.register_executor("cad_sld_dxf_export", agent_exec._cad_bim_export_executor)
    yield
    agent_exec.reset_agent_exec_state()

_ENGINEER_USER = CurrentUser(
    user_id="eng_s8_01",
    username="eng_s8_01",
    email="eng_s8_01@ahmedetap.com",
    tenant_id="tenant_s8_alpha",
    role="engineer",
    is_active=True,
)

_VIEWER_USER = CurrentUser(
    user_id="viewer_s8_01",
    username="viewer_s8_01",
    email="viewer_s8_01@ahmedetap.com",
    tenant_id="tenant_s8_alpha",
    role="viewer",
    is_active=True,
)


def _auth_headers(user: CurrentUser) -> dict[str, str]:
    token = pyjwt.encode(
        {
            "sub": user.user_id,
            "user_id": user.user_id,
            "username": user.username,
            "email": user.email,
            "tenant_id": user.tenant_id,
            "role": user.role,
        },
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    return {"Authorization": f"Bearer {token}"}


def test_capability_registry_contains_cad_and_revit_capabilities():
    reg = get_capability_registry()
    for cap_id in ("CAD_SLD_DXF_EXPORT", "BIM_REVIT_EXPORT", "AUTOCAD_DRAWING", "REVIT_SYNC"):
        cap = reg.get_capability_definition(cap_id)
        assert cap is not None, f"Missing capability {cap_id}"
        assert cap.capability_id == cap_id


def test_canonical_execution_routes_autocad_panel_schedule():
    session_id = "sess_s8_panel_01"
    # Security hardening (audit 2026-12) binds auto-approve + session flags to
    # (tenant, user, session) — a bare session key never grants auto-approval.
    _session_auto_approve[(str(_ENGINEER_USER.tenant_id), str(_ENGINEER_USER.user_id), session_id)] = True
    _session_flags[(str(_ENGINEER_USER.tenant_id), str(_ENGINEER_USER.user_id), session_id)] = True
    app.dependency_overrides[get_current_user_from_header] = lambda: _ENGINEER_USER
    try:
        with TestClient(app) as client:
            plan_resp = client.post(
                "/api/v1/agent-exec/plan",
                json={
                    "session_id": session_id,
                    "tool": "canonical_orchestrator",
                    "requested_tool": "canonical_orchestrator",
                    "args": {
                        "capability_id": "AUTOCAD_DRAWING",
                        "goal": "Create MDB-1 panel schedule",
                        "parameters": {
                            "action": "create_panel_schedule",
                            "panel_name": "MDB-S8",
                            "circuits": [
                                {"circuit_id": "Q1", "description": "Chiller", "load_kva": 85.0, "breaker_amps": 160}
                            ],
                        },
                    },
                    "source": {"kind": "user_input", "ref": "chat_prompt_s8"},
                },
                headers=_auth_headers(_ENGINEER_USER),
            )
            assert plan_resp.status_code == 200, plan_resp.text
            plan_id = plan_resp.json()["plan_id"]

            exec_resp = client.post(
                "/api/v1/agent-exec/execute",
                json={"plan_id": plan_id},
                headers={
                    **_auth_headers(_ENGINEER_USER),
                    "Idempotency-Key": f"idem_s8_panel_{time.time()}",
                },
            )
            assert exec_resp.status_code == 200, exec_resp.text
            body = exec_resp.json()
            result = body.get("data", body).get("result", body.get("data", body))
            assert result["capability_id"] == "AUTOCAD_DRAWING"
            assert result["action"] == "create_panel_schedule"
            assert result["success"] is True
            assert result["data"]["total_connected_kva"] == 85.0
    finally:
        app.dependency_overrides.pop(get_current_user_from_header, None)


def test_canonical_execution_routes_revit_sync_respecting_flag(monkeypatch):
    session_id = "sess_s8_revit_01"
    _session_auto_approve[(str(_ENGINEER_USER.tenant_id), str(_ENGINEER_USER.user_id), session_id)] = True
    _session_flags[(str(_ENGINEER_USER.tenant_id), str(_ENGINEER_USER.user_id), session_id)] = True
    monkeypatch.setattr("cad_bim.feature_flags.is_cad_feature_enabled", lambda _k: True)
    app.dependency_overrides[get_current_user_from_header] = lambda: _ENGINEER_USER
    try:
        with TestClient(app) as client:
            plan_resp = client.post(
                "/api/v1/agent-exec/plan",
                json={
                    "session_id": session_id,
                    "tool": "canonical_orchestrator",
                    "requested_tool": "canonical_orchestrator",
                    "args": {
                        "capability_id": "REVIT_SYNC",
                        "goal": "Sync electrical panel to ETAP",
                        "parameters": {
                            "action": "sync_revit_model",
                            "project_id": "revit_s8_proj",
                            "elements": [
                                {
                                    "id": "pnl-01",
                                    "category": "Electrical Equipment",
                                    "name": "MDP-01",
                                    "parameters": {"Voltage": 400.0},
                                }
                            ],
                        },
                    },
                    "source": {"kind": "project_data", "ref": "revit_s8_proj"},
                },
                headers=_auth_headers(_ENGINEER_USER),
            )
            assert plan_resp.status_code == 200, plan_resp.text
            plan_id = plan_resp.json()["plan_id"]

            exec_resp = client.post(
                "/api/v1/agent-exec/execute",
                json={"plan_id": plan_id},
                headers={
                    **_auth_headers(_ENGINEER_USER),
                    "Idempotency-Key": f"idem_s8_revit_{time.time()}",
                },
            )
            assert exec_resp.status_code == 200, exec_resp.text
            result = exec_resp.json().get("data", {}).get("result", {})
            assert result["capability_id"] == "REVIT_SYNC"
            assert result["success"] is True
            assert result["data"]["synced_elements"] == 1
    finally:
        app.dependency_overrides.pop(get_current_user_from_header, None)


def test_viewer_rejected_on_autocad_and_revit_capabilities():
    session_id = "sess_s8_viewer_403"
    app.dependency_overrides[get_current_user_from_header] = lambda: _VIEWER_USER
    try:
        with TestClient(app) as client:
            for cap in ("AUTOCAD_DRAWING", "REVIT_SYNC"):
                resp = client.post(
                    "/api/v1/agent-exec/plan",
                    json={
                        "session_id": session_id,
                        "tool": "canonical_orchestrator",
                        "requested_tool": "canonical_orchestrator",
                        "args": {"capability_id": cap, "goal": "Unauthorized drawing"},
                        "source": {"kind": "user_input", "ref": "test"},
                    },
                    headers=_auth_headers(_VIEWER_USER),
                )
                assert resp.status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user_from_header, None)
