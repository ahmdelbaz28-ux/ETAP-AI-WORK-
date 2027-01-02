"""tests/test_abac_ui_routes_classified.py — a route the UI calls is never left without a rule.

Owner decision 2027-01-02 (closed beta, item 2): ``security/abac.py::resolve_action`` returned
``unmapped`` (403 UNMAPPED_ROUTE_ACCESS_DENIED) for many routes the UI calls. Every such route
is now explicit, and this test fails the build when a UI route is unclassified again:
each route must be mapped to an action, public, or listed in ``EXPLICITLY_BLOCKED_ROUTES``
with a reason. Default deny stays: an unknown route resolves to ``unmapped``.
"""

from __future__ import annotations

import pytest

from security.abac import (
    EXPLICITLY_BLOCKED_ROUTES,
    PUBLIC_ROUTE_PREFIXES,
    classify_route,
    resolve_action,
)
from tests.ui_api_routes import ui_api_routes

VERBS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def test_every_route_the_ui_calls_is_classified():
    routes = ui_api_routes()
    assert len(routes) > 50, "the UI route scan found too little to be real"
    unclassified = []
    for path, verbs in sorted(routes.items()):
        for verb in verbs:
            if verb == "?":
                # the verb is not visible at the call site: the route must be classified for
                # at least one verb (the UI's actual call is one of them)
                if all(classify_route(v, path)[0] == "unmapped" for v in VERBS):
                    unclassified.append((verb, path))
            elif classify_route(verb, path)[0] == "unmapped":
                unclassified.append((verb, path))
    assert not unclassified, f"UI routes without an explicit ABAC rule: {unclassified}"


def test_a_route_never_falls_back_to_read():
    assert resolve_action("GET", "/api/v1/does-not-exist") == "unmapped"
    assert resolve_action("GET", "") == "unmapped"
    assert classify_route("GET", "/api/v1/does-not-exist") == ("unmapped", None)


def test_blocked_routes_are_documented_and_stay_denied():
    for path, reason in EXPLICITLY_BLOCKED_ROUTES.items():
        assert reason.strip(), path
        for verb in VERBS:
            assert classify_route(verb, path)[0] == "blocked"
            assert resolve_action(verb, path) == "unmapped"  # default deny, never a special pass
            assert classify_route(verb, path + "/child")[0] == "blocked"


def test_public_prefixes_are_the_middlewares():
    assert "/api/v1/auth" in PUBLIC_ROUTE_PREFIXES
    assert classify_route("POST", "/api/v1/auth/login")[0] == "public"
    assert classify_route("GET", "/api/v1/csrf/token")[0] == "public"


@pytest.mark.parametrize(
    ("method", "path", "action"),
    [
        ("GET", "/api/v1/equipment/", "read"),
        ("GET", "/api/v1/equipment/abc", "read"),
        ("POST", "/api/v1/equipment/", "update"),
        ("PUT", "/api/v1/equipment/abc", "update"),
        ("GET", "/api/v1/equipment/categories", "read"),
        ("POST", "/api/v1/equipment/categories", "platform_config_manage"),  # platform catalog
        ("GET", "/api/v1/equipment/zip-generators/zip-loads", "read"),
        ("POST", "/api/v1/equipment/zip-generators/zip-loads", "update"),
        ("POST", "/api/v1/system/validate", "execute"),
        ("POST", "/api/v1/gnn/predict", "execute"),
        ("POST", "/api/v1/rag/query", "execute"),
        ("GET", "/api/v1/copilot/config", "read"),
        ("PUT", "/api/v1/copilot/config", "platform_config_manage"),
        ("GET", "/api/v1/storage/metrics", "storage_manage"),
        ("POST", "/api/v1/storage/purge", "storage_manage"),
        ("GET", "/api/v1/connectors/autodesk/status", "read"),
        ("POST", "/api/v1/connectors/autodesk/test-connection", "execute"),
        ("GET", "/api/v1/session/auto-approve", "read"),
        ("PUT", "/api/v1/session/auto-approve", "execute"),
        ("GET", "/api/v1/security/audit-logs", "read"),
        ("GET", "/api/v1/components", "read"),
        ("POST", "/api/v1/components/contribute", "update"),
        ("GET", "/api/v1/cad-simready/presets", "read"),
        ("POST", "/api/v1/cad-simready/convert", "execute"),
        ("POST", "/api/v1/pilot-grants", "pilot_grant_manage"),
        ("DELETE", "/api/v1/pilot-grants/g1", "pilot_grant_manage"),
    ],
)
def test_the_new_rules_grant_the_least_action(method, path, action):
    assert resolve_action(method, path) == action


def test_the_administrator_only_actions_are_held_by_administrators_only():
    from security.abac import create_default_etap_abac_engine

    engine = create_default_etap_abac_engine()
    admin = {"user_id": "a", "role": "admin"}
    for role in ("engineer", "operator", "viewer", "analyst", "auditor", "checker", "safety_officer"):
        subject = {"user_id": "u", "role": role}
        for action in ("platform_config_manage", "storage_manage", "pilot_grant_manage"):
            assert engine.evaluate(subject, action, {"path": "/x"}, {"time": None, "ip": "127.0.0.1"}) is False, (role, action)
        assert engine.evaluate(admin, "platform_config_manage", {"path": "/x"}, {"time": None, "ip": "127.0.0.1"}) is True
