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
    keys = ("ENVIRONMENT", "ENV", "APP_ENV", "ALLOW_SQLITE_IN_PROD")
    saved = {k: os.environ.get(k) for k in keys}
    os.environ["ENVIRONMENT"] = "development"
    os.environ["ENV"] = "development"
    os.environ["APP_ENV"] = "development"
    os.environ["ALLOW_SQLITE_IN_PROD"] = "true"
    app_path = Path(__file__).resolve().parent.parent / "hf-space" / "app.py"
    spec = importlib.util.spec_from_file_location("hf_space_dual_control_app", app_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hf_space_dual_control_app"] = mod
    try:
        spec.loader.exec_module(mod)
        yield mod.app
    finally:
        sys.modules.pop("hf_space_dual_control_app", None)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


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

    # Pending list filtered by tenant and sanitized (no qr_secret)
    pending_b = get_pending_approvals(tenant_id="tenant_b")
    assert len(pending_b) == 0

    pending_a = get_pending_approvals(tenant_id="tenant_a")
    assert len(pending_a) == 1
    assert pending_a[0]["request_id"] == req_id
    assert "qr_secret" not in pending_a[0]

    # Default tenant cannot create or list requests
    res_def_create = create_approval_request(
        action={"type": "breaker_trip", "breaker_id": "CB-101"},
        operator_id="operator_def",
        authenticated_user_id="operator_def",
        tenant_id="default",
    )
    assert res_def_create["success"] is False
    assert "Valid non-default tenant_id" in res_def_create["error"]

    pending_def = get_pending_approvals(tenant_id="default")
    assert len(pending_def) == 0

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


def test_dedicated_dual_control_ticket_workflow(hf_app):
    """Test dedicated dual-control ticket issuance, consumption, and single-use."""
    from api.session_stream import issue_dual_control_ticket

    req = create_approval_request(
        action={"type": "relay_trip", "relay_id": "SEL-751"},
        operator_id="operator_relay",
        authenticated_user_id="operator_relay",
        tenant_id="substation_west",
    )
    req_id = req["request_id"]

    ticket_data = issue_dual_control_ticket(
        user_id="checker_relay",
        tenant_id="substation_west",
        role="checker",
    )
    ticket = ticket_data["ticket"]

    client = TestClient(hf_app)
    with client.websocket_connect(f"/ws/dual-control/approve?ticket={ticket}") as ws:
        ws.send_json({"action": "approve", "request_id": req_id})
        approve_resp = ws.receive_json()
        assert approve_resp["type"] == "approve_result"
        assert approve_resp["data"]["success"] is True

    # Single-use check: reusing same ticket must be rejected
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(f"/ws/dual-control/approve?ticket={ticket}"):
            pass
    assert excinfo.value.code == 4001


def test_chat_ticket_cannot_access_dual_control_ws(hf_app):
    """A generic chat session ticket must be rejected for dual-control WS."""
    from api.session_stream import issue_ws_ticket

    chat_ticket = issue_ws_ticket(session_id="chat-session-999", user_id="user_1")["ticket"]

    client = TestClient(hf_app)
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(f"/ws/dual-control/approve?ticket={chat_ticket}"):
            pass
    assert excinfo.value.code == 4001


def test_hardened_environment_rejects_missing_origin(hf_app, monkeypatch):
    """In hardened staging/production environment, missing origin header is rejected."""
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://app.ahmedetap.com")

    checker_jwt = AuthService.create_access_token(
        user_id="checker_stg", role="checker", tenant_id="tenant_stg"
    )

    client = TestClient(hf_app)
    # Missing origin header in staging
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(f"/ws/dual-control/approve?token={checker_jwt}"):
            pass
    assert excinfo.value.code == 4003


def test_dual_control_qr_endpoint_tenant_isolation(hf_app):
    """QR secret retrieval must enforce tenant isolation."""
    from api.dependencies import CurrentUser, get_current_user_from_header

    req = create_approval_request(
        action={"type": "breaker_close", "breaker_id": "CB-202"},
        operator_id="operator_iso",
        authenticated_user_id="operator_iso",
        tenant_id="tenant_iso_a",
    )
    req_id = req["request_id"]

    client = TestClient(hf_app)

    try:
        # Cross-tenant engineer request QR -> 403 Forbidden
        user_b = CurrentUser(
            user_id="eng_other",
            username="eng_other",
            email="eng_other@example.com",
            role="engineer",
            is_active=True,
            tenant_id="tenant_iso_b",
        )
        hf_app.dependency_overrides[get_current_user_from_header] = lambda: user_b

        resp_cross = client.get(f"/api/v1/dual-control/qr/{req_id}")
        assert resp_cross.status_code == 403
        assert resp_cross.json()["error"] == "Cross-tenant access forbidden"

        # Same-tenant engineer request QR -> 200 OK
        user_a = CurrentUser(
            user_id="eng_same",
            username="eng_same",
            email="eng_same@example.com",
            role="engineer",
            is_active=True,
            tenant_id="tenant_iso_a",
        )
        hf_app.dependency_overrides[get_current_user_from_header] = lambda: user_a

        resp_same = client.get(f"/api/v1/dual-control/qr/{req_id}")
        assert resp_same.status_code == 200
        assert "qr_secret" in resp_same.json()["data"]
        assert resp_same.json()["data"]["qr_secret"] == req["qr_secret"]
    finally:
        hf_app.dependency_overrides.pop(get_current_user_from_header, None)

