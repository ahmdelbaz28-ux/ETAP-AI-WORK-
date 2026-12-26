"""tests/test_cad_bim_chat_e2e.py — Acceptance Proof for Gate K: Unified Chat Integration for CAD/BIM.

Verifies:
- K-1: Canonical capability registration (CAD_SLD_DXF_EXPORT).
- K-2: Execution via registered executor in agent_executor.py without advisory bypass.
- K-3: Natural language intent planning in Arabic ("ارسم مخطط أوتوكاد أحادي الخط") and English ("draw AutoCAD single line diagram").
- K-4: Result surfacing in chat via ResultCard / cad_artifact_card (preview PNG, DXF link, study_run_id, title block).
- K-5: Bilingual chat locale key parity 1:1 (ar.json == en.json for chat.cad).
- K-6: RBAC floor enforcement (engineer+ permitted; viewer rejected with HTTP 403).
- Gate C-2: Advisory run_python hard-blocks CAD drawing requests.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

import api.agent_executor as agent_exec
from api.agent_executor import register_executor, reset_agent_exec_state
from api.approvals import _session_auto_approve
from api.csrf import generate_csrf_token
from api.dependencies import (
    JWT_ALGORITHM,
    JWT_SECRET_KEY,
    CurrentUser,
    get_current_user_from_header,
)
from api.routes import app
from api.session_ownership import _flags as _session_flags
from engine.capability_registry import get_capability_registry

# Standard test users
_ENGINEER_USER = CurrentUser(
    user_id="lead-engineer-01",
    username="lead_engineer",
    email="lead.engineer@ahmedetap.test",
    role="engineer",
    tenant_id="tenant-substation-alpha",
    is_active=True,
)

_VIEWER_USER = CurrentUser(
    user_id="read-only-viewer-01",
    username="site_viewer",
    email="viewer@ahmedetap.test",
    role="viewer",
    tenant_id="tenant-substation-alpha",
    is_active=True,
)

def _bind_auto_approve(session_id: str) -> None:
    """Bind the session auto-approve flag to (tenant, owner, session) — the
    production key format (security-audit 2026-12 fail-closed binding).
    Bare-string keys are ignored by is_auto_approve reads."""
    key = (_ENGINEER_USER.tenant_id, _ENGINEER_USER.user_id, session_id)
    _session_auto_approve[key] = True
    _session_flags[key] = True



def _make_auth_header(user: CurrentUser) -> dict:
    now = time.time()
    token = pyjwt.encode(
        {
            "sub": user.user_id,
            "role": user.role,
            "tenant_id": user.tenant_id,
            "type": "access",
            "iat": int(now),
            "exp": int(now + 600),
        },
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    return {
        "Authorization": f"Bearer {token}",
        "X-CSRF-Token": generate_csrf_token(),
    }


@pytest.fixture(autouse=True)
def _setup_exec_state():
    reset_agent_exec_state()
    register_executor("run_python", agent_exec._run_python_executor)
    register_executor("canonical_orchestrator", agent_exec._canonical_orchestrator_executor)
    register_executor("cad_bim_export", agent_exec._cad_bim_export_executor)
    register_executor("cad_sld_dxf_export", agent_exec._cad_bim_export_executor)
    _session_auto_approve.clear()
    _session_flags.clear()
    yield
    _session_auto_approve.clear()
    _session_flags.clear()
    reset_agent_exec_state()


# ---------------------------------------------------------------------------
# Test Cases
# ---------------------------------------------------------------------------


def test_k1_canonical_capability_registered():
    """Verify CAD_SLD_DXF_EXPORT is registered in the canonical CapabilityRegistry."""
    registry = get_capability_registry()
    cap = registry.get_capability_definition("CAD_SLD_DXF_EXPORT")
    assert cap is not None
    assert cap.capability_id == "CAD_SLD_DXF_EXPORT"
    assert cap.authorization_policy == "engineer"
    assert cap.benchmark_status == "VERIFIED_CANONICAL"


def test_k3_k4_chat_execution_arabic():
    """Simulate Arabic user chat request: 'ارسم مخطط أوتوكاد أحادي الخط للدراسة study_demo_ar_01'."""
    session_id = "sess_chat_ar_001"
    _bind_auto_approve(session_id)
    app.dependency_overrides[get_current_user_from_header] = lambda: _ENGINEER_USER

    with TestClient(app) as client:
        # 1. Natural language planning phase (Arabic intent)
        plan_body = {
            "session_id": session_id,
            "tool": "cad_bim_export",
            "requested_tool": "cad_bim_export",
            "args": {
                "goal": "ارسم مخطط أوتوكاد أحادي الخط للدراسة study_demo_ar_01",
                "study_run_id": "study_demo_ar_01",
                "project_name": "محطة التوزيع الرئيسية - الجيزة",
                "client_name": "شركة الكهرباء الصناعية",
                "dxf_version": "R2018",
                "study_data": {
                    "buses": [
                        {"id": "B-11", "name": "11kV Bus", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
                        {"id": "B-04", "name": "0.4kV Bus", "voltage_kv": 0.4, "voltage_pu": 0.99, "angle_deg": -1.0},
                    ],
                    "branches": [
                        {"id": "FDR-AR-01", "from_bus": "B-11", "to_bus": "B-04", "length_km": 0.5, "current_ka": 0.2},
                    ],
                },
            },
            "source": {
                "kind": "user_input",
                "ref": "chat_message_intent_ar",
            },
        }
        plan_resp = client.post(
            "/api/v1/agent-exec/plan",
            json=plan_body,
            headers=_make_auth_header(_ENGINEER_USER),
        )
        assert plan_resp.status_code == 200, plan_resp.text
        plan_data = plan_resp.json()
        assert plan_data["decision"] == "auto_approved"
        plan_id = plan_data["plan_id"]

        # 2. Execution phase
        exec_resp = client.post(
            "/api/v1/agent-exec/execute",
            json={"plan_id": plan_id},
            headers={
                **_make_auth_header(_ENGINEER_USER),
                "Idempotency-Key": f"idem_ar_{time.time()}",
            },
        )
        assert exec_resp.status_code == 200, exec_resp.text
        exec_data = exec_resp.json()
        data = exec_data.get("data", exec_data)
        assert data["status"] == "completed"

        result = data["result"]
        # K-4: Result Card surfacing in chat
        assert result["card_type"] == "cad_artifact_card"
        assert result["study_run_id"] == "study_demo_ar_01"
        assert result["is_study_bound"] is True
        assert "/artifacts/file/" in result["dxf_url"]
        assert "/artifacts/file/" in result["preview_url"]
        assert "verification_stamp" in result
        assert result["verification_stamp"]["status"] == "AUTHORITATIVE_CAD_BIM"
        assert result["title_block"]["project_name"] == "محطة التوزيع الرئيسية - الجيزة"

    app.dependency_overrides.pop(get_current_user_from_header, None)


def test_k3_k4_chat_execution_english():
    """Simulate English user chat request: 'draw AutoCAD single line diagram for study study_demo_en_01'."""
    session_id = "sess_chat_en_002"
    _bind_auto_approve(session_id)
    app.dependency_overrides[get_current_user_from_header] = lambda: _ENGINEER_USER

    with TestClient(app) as client:
        # 1. Natural language planning phase (English intent)
        plan_body = {
            "session_id": session_id,
            "tool": "cad_bim_export",
            "requested_tool": "cad_bim_export",
            "args": {
                "goal": "draw AutoCAD single line diagram for study study_demo_en_01",
                "study_run_id": "study_demo_en_01",
                "project_name": "Industrial Substation Delta",
                "client_name": "Transmission Grid Authority",
                "dxf_version": "R2018",
                "study_data": {
                    "buses": [
                        {"id": "B-11", "name": "11kV Bus", "voltage_kv": 11.0, "voltage_pu": 1.0, "angle_deg": 0.0},
                        {"id": "B-04", "name": "0.4kV Bus", "voltage_kv": 0.4, "voltage_pu": 0.99, "angle_deg": -1.0},
                    ],
                    "branches": [
                        {"id": "FDR-EN-01", "from_bus": "B-11", "to_bus": "B-04", "length_km": 0.5, "current_ka": 0.2},
                    ],
                },
            },
            "source": {
                "kind": "user_input",
                "ref": "chat_message_intent_en",
            },
        }
        plan_resp = client.post(
            "/api/v1/agent-exec/plan",
            json=plan_body,
            headers=_make_auth_header(_ENGINEER_USER),
        )
        assert plan_resp.status_code == 200, plan_resp.text
        plan_data = plan_resp.json()
        assert plan_data["decision"] == "auto_approved"
        plan_id = plan_data["plan_id"]

        # 2. Execution phase
        exec_resp = client.post(
            "/api/v1/agent-exec/execute",
            json={"plan_id": plan_id},
            headers={
                **_make_auth_header(_ENGINEER_USER),
                "Idempotency-Key": f"idem_en_{time.time()}",
            },
        )
        assert exec_resp.status_code == 200, exec_resp.text
        exec_data = exec_resp.json()
        data = exec_data.get("data", exec_data)
        assert data["status"] == "completed"

        result = data["result"]
        # K-4: Result Card surfacing in chat
        assert result["card_type"] == "cad_artifact_card"
        assert result["study_run_id"] == "study_demo_en_01"
        assert result["is_study_bound"] is True
        assert "/artifacts/file/" in result["dxf_url"]
        assert "/artifacts/file/" in result["preview_url"]
        assert result["title_block"]["project_name"] == "Industrial Substation Delta"

    app.dependency_overrides.pop(get_current_user_from_header, None)


def test_canonical_orchestrator_routes_cad_export():
    """Verify routing through canonical_orchestrator with capability_id='CAD_SLD_DXF_EXPORT'."""
    session_id = "sess_canonical_router_003"
    _bind_auto_approve(session_id)
    app.dependency_overrides[get_current_user_from_header] = lambda: _ENGINEER_USER

    with TestClient(app) as client:
        plan_body = {
            "session_id": session_id,
            "tool": "canonical_orchestrator",
            "requested_tool": "canonical_orchestrator",
            "args": {
                "capability_id": "CAD_SLD_DXF_EXPORT",
                "goal": "Generate SLD DXF from canonical study pipeline",
                "study_run_id": "study_canonical_003",
                "project_name": "Cairo Metro Power Distribution",
                "client_name": "National Transport Authority",
            },
            "source": {
                "kind": "computed",
                "ref": "study_task_canonical_003",
            },
        }
        plan_resp = client.post(
            "/api/v1/agent-exec/plan",
            json=plan_body,
            headers=_make_auth_header(_ENGINEER_USER),
        )
        assert plan_resp.status_code == 200, plan_resp.text
        plan_id = plan_resp.json()["plan_id"]

        exec_resp = client.post(
            "/api/v1/agent-exec/execute",
            json={"plan_id": plan_id},
            headers={
                **_make_auth_header(_ENGINEER_USER),
                "Idempotency-Key": f"idem_router_{time.time()}",
            },
        )
        assert exec_resp.status_code == 200, exec_resp.text
        exec_data = exec_resp.json()
        data = exec_data.get("data", exec_data)
        assert data["status"] == "completed"
        result = data["result"]
        assert result["capability_id"] == "CAD_SLD_DXF_EXPORT"
        assert result["study_run_id"] == "study_canonical_003"

    app.dependency_overrides.pop(get_current_user_from_header, None)


def test_k6_rbac_viewer_rejected_403():
    """Verify viewer role is strictly rejected with HTTP 403 on CAD export attempts."""
    session_id = "sess_viewer_denied_004"
    app.dependency_overrides[get_current_user_from_header] = lambda: _VIEWER_USER

    with TestClient(app) as client:
        plan_body = {
            "session_id": session_id,
            "tool": "cad_bim_export",
            "requested_tool": "cad_bim_export",
            "args": {
                "goal": "Unauthorized viewer drawing attempt",
                "study_run_id": "study_unauthorized_01",
            },
            "source": {
                "kind": "user_input",
                "ref": "chat_message_viewer",
            },
        }
        plan_resp = client.post(
            "/api/v1/agent-exec/plan",
            json=plan_body,
            headers=_make_auth_header(_VIEWER_USER),
        )
        assert plan_resp.status_code == 403
        err = plan_resp.json()
        assert "INSUFFICIENT_PRIVILEGES" in str(err) or "viewer is insufficient" in str(err)

    app.dependency_overrides.pop(get_current_user_from_header, None)


def test_advisory_run_python_hard_blocks_cad_keywords():
    """Verify advisory run_python raises ValueError when CAD drawing keywords are used."""
    forbidden_goals = [
        "draw AutoCAD single line diagram for substation",
        "generate DXF SLD",
        "ارسم مخطط أوتوكاد أحادي الخط",
        "لوحة أوتوكاد للشبكة",
    ]
    for goal in forbidden_goals:
        with pytest.raises(ValueError, match="Authoritative engineering study"):
            import asyncio

            asyncio.run(
                agent_exec._run_python_executor(
                    {
                        "goal": goal,
                        "code": "print('hello')",
                        "system": {"base_mva": 100, "buses": [], "lines": []},
                    },
                    {"tenant_id": "tenant-test", "user_id": "eng-1"},
                )
            )


def test_k5_locale_key_parity_asserted():
    """Verify 1:1 key parity between ar.json and en.json for chat.cad flow strings."""
    ui_locales_dir = Path(__file__).resolve().parent.parent / "ui" / "src" / "locales"
    en_path = ui_locales_dir / "en.json"
    ar_path = ui_locales_dir / "ar.json"

    assert en_path.exists(), f"en.json missing: {en_path}"
    assert ar_path.exists(), f"ar.json missing: {ar_path}"

    with open(en_path, encoding="utf-8") as f:
        en_data = json.load(f)
    with open(ar_path, encoding="utf-8") as f:
        ar_data = json.load(f)

    en_chat_cad = en_data.get("adminPages", {}).get("chat", {}).get("cad", {})
    ar_chat_cad = ar_data.get("adminPages", {}).get("chat", {}).get("cad", {})

    assert len(en_chat_cad) > 0, "en.json chat.cad keys missing"
    assert len(ar_chat_cad) > 0, "ar.json chat.cad keys missing"

    missing_in_ar = set(en_chat_cad.keys()) - set(ar_chat_cad.keys())
    missing_in_en = set(ar_chat_cad.keys()) - set(en_chat_cad.keys())

    assert not missing_in_ar, f"Keys in en.json chat.cad missing from ar.json: {missing_in_ar}"
    assert not missing_in_en, f"Keys in ar.json chat.cad missing from en.json: {missing_in_en}"
    assert set(en_chat_cad.keys()) == set(ar_chat_cad.keys())
