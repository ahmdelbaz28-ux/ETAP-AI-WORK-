"""tests/test_pilot_grants_abac.py — an administrator reaches the pilot-grant route through the
ABAC middleware; nobody else does.

Owner item 3b (2027-01-02): ``/api/v1/pilot-grants`` had no ABAC rule, so the route answered
403 UNMAPPED_ROUTE_ACCESS_DENIED even for the administrator it is written for, and a pilot
study could never be granted.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient


def _client() -> TestClient:
    from api.routes import app

    return TestClient(app)


def _grant_body() -> dict:
    return {
        "user_id": "test-user-id",
        "tenant_id": "default_tenant",
        "capability_id": "arc_flash",
        "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
    }


def test_an_administrator_issues_a_pilot_grant_through_the_middleware(admin_headers):
    client = _client()
    resp = client.post("/api/v1/pilot-grants", headers=admin_headers, json=_grant_body())
    assert resp.status_code != 403 or "UNMAPPED_ROUTE_ACCESS_DENIED" not in resp.text, resp.text
    assert resp.status_code in (200, 201, 400, 503), resp.text  # the handler answers, not the route rule
    if resp.status_code in (200, 201):
        listing = client.get("/api/v1/pilot-grants", headers=admin_headers)
        assert listing.status_code == 200 and any(g["capability_id"] == "arc_flash" for g in listing.json())
        grant_id = next(g["grant_id"] for g in listing.json() if g["capability_id"] == "arc_flash")
        assert client.delete(f"/api/v1/pilot-grants/{grant_id}", headers=admin_headers).status_code in (200, 204)


def test_an_engineer_is_refused_by_the_route_rule(auth_headers):
    resp = _client().post("/api/v1/pilot-grants", headers=auth_headers, json=_grant_body())
    assert resp.status_code == 403
    assert "UNMAPPED_ROUTE_ACCESS_DENIED" not in resp.text  # refused by the policy, not by a missing rule
