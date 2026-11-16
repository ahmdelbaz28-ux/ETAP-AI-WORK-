"""
tests/test_dual_control_ws_hardening.py — Tests for Dual-Control WebSocket & In-Memory Tenant Isolation.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api.auth import AuthService
from api.dual_control import (
    _pending_approvals,
    _store_lock,
    approve_request,
    create_approval_request,
    get_pending_approvals,
    reject_request,
)


@pytest.fixture(scope="module")
def hf_app():
    os.environ["ENVIRONMENT"] = "development"
    os.environ["ALLOW_SQLITE_IN_PROD"] = "true"
    app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
    spec = importlib.util.spec_from_file_location("hf_space_dual_control_app", app_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hf_space_dual_control_app"] = mod
    spec.loader.exec_module(mod)
    return mod.app


@pytest.fixture(autouse=True)
def _cleanup_approvals():
    with _store_lock:
        _pending_approvals.clear()
    yield
    with _store_lock:
        _pending_approvals.clear()


def test_dual_control_in_memory_tenant_isolation():
    """Verify tenant isolation and anti-self-approval in memory store."""
    # Tenant A creates request
    req = create_approval_request(
        action={"type": "breaker_trip", "breaker_id": "CB-101"},
        operator_id="operator_a",
        authenticated_user_id="operator_a",
        tenant_id="tenant_a",
    )
    req_id = req["request_id"]
    assert req["tenant_id"] == "tenant_a"

    # Self-approval blocked
    res_self = approve_request(
        request_id=req_id,
        approver_id="operator_a",
        authenticated_user_id="operator_a",
        tenant_id="tenant_a",
    )
    assert res_self["success"] is False
    assert "Self-approval is not allowed" in res_self["error"]

    # Cross-tenant approval blocked
    res_cross = approve_request(
        request_id=req_id,
        approver_id="checker_b",
        authenticated_user_id="checker_b",
        tenant_id="tenant_b",
    )
    assert res_cross["success"] is False
    assert "Cross-tenant approval is forbidden" in res_cross["error"]

    # Cross-tenant rejection blocked
    res_cross_rej = reject_request(
        request_id=req_id,
        rejector_id="checker_b",
        reason="Malicious rejection",
        authenticated_user_id="checker_b",
        tenant_id="tenant_b",
    )
    assert res_cross_rej["success"] is False
    assert "Cross-tenant rejection is forbidden" in res_cross_rej["error"]

    # Pending list filtered by tenant
    pending_b = get_pending_approvals(tenant_id="tenant_b")
    assert len(pending_b) == 0

    pending_a = get_pending_approvals(tenant_id="tenant_a")
    assert len(pending_a) == 1
    assert pending_a[0]["request_id"] == req_id

    # Authorized approval within same tenant
    res_ok = approve_request(
        request_id=req_id,
        approver_id="checker_a",
        authenticated_user_id="checker_a",
        tenant_id="tenant_a",
    )
    assert res_ok["success"] is True
    assert res_ok["request"]["status"] == "approved"
    assert res_ok["request"]["approved_by"] == "checker_a"


def test_websocket_rejects_missing_auth(hf_app):
    """WebSocket rejects connections without token or ticket."""
    client = TestClient(hf_app)
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect("/ws/dual-control/approve"):
            pass
    assert excinfo.value.code in (4001, 1008)


def test_websocket_rejects_shared_api_key(hf_app):
    """Shared ENGINEERING_SERVICE_API_KEY must not be accepted for human approvals."""
    client = TestClient(hf_app)
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect("/ws/dual-control/approve?token=shared-secret-key"):
            pass
    assert excinfo.value.code in (4001, 4003)


def test_websocket_rejects_viewer_role(hf_app):
    """Viewer role is not authorized to approve dual-control requests."""
    viewer_jwt = AuthService.create_access_token(
        user_id="viewer_1", role="viewer", tenant_id="tenant_a"
    )
    client = TestClient(hf_app)
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(f"/ws/dual-control/approve?token={viewer_jwt}"):
            pass
    assert excinfo.value.code == 4003


def test_websocket_rejects_disallowed_origin(hf_app, monkeypatch):
    """CORS / Origin check blocks unauthorized origins."""
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://app.ahmedetap.com")
    engineer_jwt = AuthService.create_access_token(
        user_id="eng_1", role="engineer", tenant_id="tenant_a"
    )
    client = TestClient(hf_app)
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(
            f"/ws/dual-control/approve?token={engineer_jwt}",
            headers={"Origin": "https://evil-attacker.com"},
        ):
            pass
    assert excinfo.value.code == 4003


def test_websocket_dual_control_workflow(hf_app):
    """Full workflow: connect with valid JWT, list, approve within tenant."""
    # Create a pending request
    req = create_approval_request(
        action={"type": "transformer_tap_change", "tap": 3},
        operator_id="operator_1",
        authenticated_user_id="operator_1",
        tenant_id="tenant_substation",
    )
    req_id = req["request_id"]

    checker_jwt = AuthService.create_access_token(
        user_id="checker_1", role="checker", tenant_id="tenant_substation"
    )

    client = TestClient(hf_app)
    with client.websocket_connect(f"/ws/dual-control/approve?token={checker_jwt}") as ws:
        # List pending
        ws.send_json({"action": "list"})
        resp = ws.receive_json()
        assert resp["type"] == "pending_list"
        assert len(resp["data"]) == 1
        assert resp["data"][0]["request_id"] == req_id

        # Approve
        ws.send_json({"action": "approve", "request_id": req_id})
        approve_resp = ws.receive_json()
        assert approve_resp["type"] == "approve_result"
        assert approve_resp["data"]["success"] is True
        assert approve_resp["data"]["request"]["status"] == "approved"
