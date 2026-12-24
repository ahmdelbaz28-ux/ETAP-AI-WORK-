"""
tests/test_abac_remediation_p0.py — Forensic verification of P0 ABAC Default-Deny & Engineering API Key Allowlist.

Tests:
1. resolve_action() returns 'unmapped' for any non-allowlisted / unmapped endpoint.
2. ABACMiddleware returns HTTP 403 UNMAPPED_ROUTE_ACCESS_DENIED for unmapped endpoints even with valid Admin JWT.
3. Positive Allowlist permits valid Engineering API Key on approved engineering endpoints.
4. Engineering API Key is strictly rejected with HTTP 403 API_KEY_ACCESS_RESTRICTED on all sensitive / dual-control / safety endpoints.
5. Human JWT authentication is required for sensitive endpoints.
"""

from __future__ import annotations

import jwt
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from security.abac import (
    ENGINEERING_API_KEY_ALLOWLIST,
    ABACMiddleware,
    is_api_key_allowed,
    resolve_action,
)

JWT_TEST_SECRET = "test-abac-remediation-secret-key-32chars"


def _make_jwt(role: str = "engineer", user_id: str = "test_user_01", tenant_id: str = "tenant_substation") -> str:
    return jwt.encode(
        {
            "user_id": user_id,
            "role": role,
            "tenant_id": tenant_id,
            "department": "power_systems",
            "region": "MENA",
            "clearance_level": 3,
        },
        JWT_TEST_SECRET,
        algorithm="HS256",
    )


@pytest.fixture
def abac_test_app(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("JWT_SECRET_KEY", JWT_TEST_SECRET)
    monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "eng-key-valid-token-12345")
    monkeypatch.delenv("AUTH_DISABLED", raising=False)
    monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)

    async def generic_handler(request):
        return JSONResponse({"status": "ok", "path": request.url.path})

    app = Starlette(
        routes=[
            Route("/api/v1/studies/run", generic_handler, methods=["POST"]),
            Route("/api/v1/studies/types", generic_handler, methods=["GET"]),
            Route("/api/v1/scada/live", generic_handler, methods=["GET"]),
            Route("/api/v1/knowledge", generic_handler, methods=["GET"]),
            Route("/api/v1/dual-control/request", generic_handler, methods=["POST"]),
            Route("/api/v1/dual-control/approve/apr_test", generic_handler, methods=["POST"]),
            Route("/api/v1/dual-control/reject/apr_test", generic_handler, methods=["POST"]),
            Route("/api/v1/dual-control/qr/apr_test", generic_handler, methods=["GET"]),
            Route("/api/v1/settings/keys/provider", generic_handler, methods=["POST"]),
            Route("/api/v1/agents/etap-gui/kill-switch/activate", generic_handler, methods=["POST"]),
            Route("/api/v1/approvals/act_123/resolve", generic_handler, methods=["POST"]),
            Route("/api/v1/users/admin_privileges", generic_handler, methods=["POST"]),
            Route("/api/v1/audit/export", generic_handler, methods=["GET"]),
            Route("/api/v1/unmapped/backdoor", generic_handler, methods=["GET"]),
            Route("/api/v1/new-unclassified-endpoint", generic_handler, methods=["POST"]),
        ]
    )
    app.add_middleware(ABACMiddleware)
    return app


def test_resolve_action_default_deny():
    """Verify resolve_action never defaults to 'read' or 'execute' on unknown paths."""
    assert resolve_action("GET", "/api/v1/unmapped/backdoor") == "unmapped"
    assert resolve_action("POST", "/api/v1/new-unclassified-endpoint") == "unmapped"
    assert resolve_action("DELETE", "/api/v1/unknown") == "unmapped"
    assert resolve_action("GET", "/api/v2/studies") == "unmapped"

    # Known mapped routes must still resolve correctly
    assert resolve_action("POST", "/api/v1/studies/run") == "study_execute"
    assert resolve_action("GET", "/api/v1/studies/types") == "read"
    assert resolve_action("POST", "/api/v1/dual-control/request") == "dual_control_create"
    assert resolve_action("POST", "/api/v1/dual-control/approve/apr_01") == "dual_control_approve"


def test_unmapped_routes_denied_with_403_even_for_admin(abac_test_app):
    """Verify unmapped routes return HTTP 403 UNMAPPED_ROUTE_ACCESS_DENIED even with Admin JWT."""
    client = TestClient(abac_test_app)
    admin_token = _make_jwt(role="admin")
    headers = {"Authorization": f"Bearer {admin_token}"}

    res = client.get("/api/v1/unmapped/backdoor", headers=headers)
    assert res.status_code == 403
    body = res.json()
    assert body.get("error_code") == "UNMAPPED_ROUTE_ACCESS_DENIED"
    assert "Route is not subject to an explicit permission rule" in body.get("detail", "")

    res_post = client.post("/api/v1/new-unclassified-endpoint", headers=headers)
    assert res_post.status_code == 403
    assert res_post.json().get("error_code") == "UNMAPPED_ROUTE_ACCESS_DENIED"


def test_positive_allowlist_permits_engineering_api_key(abac_test_app):
    """Verify Engineering API Key can access allowed computational/telemetry routes."""
    client = TestClient(abac_test_app)
    headers = {"x-api-key": "eng-key-valid-token-12345"}

    res_run = client.post("/api/v1/studies/run", headers=headers)
    assert res_run.status_code == 200

    res_types = client.get("/api/v1/studies/types", headers=headers)
    assert res_types.status_code == 200

    res_scada = client.get("/api/v1/scada/live", headers=headers)
    assert res_scada.status_code == 200

    res_knowledge = client.get("/api/v1/knowledge", headers=headers)
    assert res_knowledge.status_code == 200


def test_engineering_api_key_forbidden_on_sensitive_routes(abac_test_app):
    """Verify Engineering API Key is strictly rejected with 403 API_KEY_RESTRICTED on sensitive routes."""
    client = TestClient(abac_test_app)
    headers = {"x-api-key": "eng-key-valid-token-12345"}

    sensitive_paths = [
        ("POST", "/api/v1/dual-control/request"),
        ("POST", "/api/v1/dual-control/approve/apr_test"),
        ("POST", "/api/v1/dual-control/reject/apr_test"),
        ("GET", "/api/v1/dual-control/qr/apr_test"),
        ("POST", "/api/v1/settings/keys/provider"),
        ("POST", "/api/v1/agents/etap-gui/kill-switch/activate"),
        ("POST", "/api/v1/approvals/act_123/resolve"),
        ("POST", "/api/v1/users/admin_privileges"),
        ("GET", "/api/v1/audit/export"),
    ]

    for method, path in sensitive_paths:
        if method == "POST":
            res = client.post(path, headers=headers)
        else:
            res = client.get(path, headers=headers)

        assert res.status_code == 403, f"Expected 403 for API key on {path}, got {res.status_code}"
        assert res.json().get("error_code") == "API_KEY_RESTRICTED"
        assert "Human authentication required" in res.json().get("detail", "")


def test_human_jwt_works_on_sensitive_routes_when_authorized(abac_test_app):
    """Verify sensitive routes accept valid Human JWT with proper role."""
    client = TestClient(abac_test_app)
    engineer_token = _make_jwt(role="engineer")
    headers = {"Authorization": f"Bearer {engineer_token}"}

    # Engineer can create dual-control request
    res_dc = client.post("/api/v1/dual-control/request", headers=headers)
    assert res_dc.status_code == 200

    # Checker can approve dual-control request
    checker_token = _make_jwt(role="checker")
    res_appr = client.post("/api/v1/dual-control/approve/apr_test", headers={"Authorization": f"Bearer {checker_token}"})
    assert res_appr.status_code == 200


def test_etap_draw_and_cad_bim_abac_mappings():
    """Verify ETAP draw (dual-control) and CAD/BIM routes map to canonical ABAC actions and fail closed for API keys."""
    assert resolve_action("GET", "/api/v1/etap/draw/pending") == "dual_control_read"
    assert resolve_action("POST", "/api/v1/etap/draw/propose") == "dual_control_create"
    assert resolve_action("POST", "/api/v1/etap/draw/from-project") == "dual_control_create"
    assert resolve_action("POST", "/api/v1/etap/draw/act_1/resolve") == "dual_control_approve"
    assert is_api_key_allowed("/api/v1/etap/draw/from-project") is False

    assert resolve_action("GET", "/api/v1/cad-bim/artifacts") == "read"
    assert resolve_action("POST", "/api/v1/cad-bim/export/sld-dxf") == "execute"
    assert is_api_key_allowed("/api/v1/cad-bim/export/sld-dxf") is False


def test_machine_observability_paths_allowed_for_engineering_api_key():
    """2026-12-24: machine observability surfaces are readable with the service key.

    Root cause context: the Operational Health Checks workflow authenticates
    with the Engineering API key; /metrics, /prometheus/metrics,
    /api/v1/providers/catalog and GET /api/v1/feature-flags are its intended
    consumers. They must pass the ABAC API-key allowlist, while sensitive
    human surfaces stay hard-denied.
    """
    assert is_api_key_allowed("/metrics") is True
    assert is_api_key_allowed("/prometheus/metrics") is True
    assert is_api_key_allowed("/api/v1/providers/catalog") is True
    assert is_api_key_allowed("/api/v1/feature-flags") is True
    assert is_api_key_allowed("/api/v1/feature-flags/arc_flash") is True

    # Human-only surfaces remain hard-denied (guard precedes allowlist).
    assert is_api_key_allowed("/api/v1/dual-control/request") is False
    assert is_api_key_allowed("/api/v1/settings/keys/provider") is False
    assert is_api_key_allowed("/api/v1/audit/export") is False
    assert is_api_key_allowed("/api/v1/users/admin_privileges") is False
    assert is_api_key_allowed("/api/v1/agents/etap-gui/kill-switch/activate") is False
