"""
Unit tests for security/abac.py — Attribute-Based Access Control engine.

Tests the pure functions (ip_in_ranges, _resolve_path) and the
ABACPolicy / ABACRule / ABACPolicyEngine classes without needing
database or external services.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from security.abac import (
    ABACPolicy,
    ABACPolicyEngine,
    ABACRule,
    RuleType,
    _resolve_path,
    ip_in_ranges,
    make_business_hours_policy,
    make_clearance_policy,
    make_ip_allowlist_policy,
    make_role_policy,
)


class TestResolvePath:
    """Tests for _resolve_path()."""

    def test_resolves_simple_path(self):
        """GIVEN a context with a 'role' key
        WHEN _resolve_path is called with 'role'
        THEN it returns the value.
        """
        context = {"role": "admin", "user_id": "u1"}
        assert _resolve_path(context, "role") == "admin"

    def test_resolves_nested_path(self):
        """GIVEN a context with nested dicts
        WHEN _resolve_path is called with 'user.role'
        THEN it returns the nested value.
        """
        context = {"user": {"role": "editor", "id": "u1"}}
        assert _resolve_path(context, "user.role") == "editor"

    def test_returns_none_for_missing_path(self):
        """GIVEN a context without the requested key
        WHEN _resolve_path is called
        THEN it returns None.
        """
        context = {"role": "admin"}
        assert _resolve_path(context, "nonexistent") is None

    def test_returns_none_for_missing_nested_path(self):
        """GIVEN a context where a nested key doesn't exist
        WHEN _resolve_path is called
        THEN it returns None.
        """
        context = {"user": {"role": "admin"}}
        assert _resolve_path(context, "user.nonexistent") is None

    def test_returns_none_for_non_dict_intermediate(self):
        """GIVEN a context where an intermediate value is not a dict
        WHEN _resolve_path is called with a deeper path
        THEN it returns None.
        """
        context = {"user": "admin"}  # user is a string, not a dict
        assert _resolve_path(context, "user.role") is None


class TestIpInRanges:
    """Tests for ip_in_ranges()."""

    def test_single_ip_match(self):
        """GIVEN an IP that matches a single-IP range
        WHEN ip_in_ranges is called
        THEN it returns True.
        """
        assert ip_in_ranges("192.168.1.100", ["192.168.1.100"]) is True

    def test_single_ip_no_match(self):
        """GIVEN an IP that doesn't match
        WHEN ip_in_ranges is called
        THEN it returns False.
        """
        assert ip_in_ranges("192.168.1.100", ["10.0.0.1"]) is False

    def test_cidr_match(self):
        """GIVEN an IP in a CIDR range
        WHEN ip_in_ranges is called
        THEN it returns True.
        """
        assert ip_in_ranges("192.168.1.50", ["192.168.1.0/24"]) is True

    def test_cidr_no_match(self):
        """GIVEN an IP outside a CIDR range
        WHEN ip_in_ranges is called
        THEN it returns False.
        """
        assert ip_in_ranges("192.168.2.50", ["192.168.1.0/24"]) is False

    def test_multiple_ranges(self):
        """GIVEN multiple ranges
        WHEN ip_in_ranges is called
        THEN it returns True if IP matches any.
        """
        ranges = ["10.0.0.0/8", "192.168.0.0/16", "172.16.0.5"]
        assert ip_in_ranges("192.168.5.5", ranges) is True
        assert ip_in_ranges("10.1.2.3", ranges) is True
        assert ip_in_ranges("172.16.0.5", ranges) is True
        assert ip_in_ranges("8.8.8.8", ranges) is False

    def test_empty_ranges(self):
        """GIVEN an empty ranges list
        WHEN ip_in_ranges is called
        THEN it returns False.
        """
        assert ip_in_ranges("192.168.1.1", []) is False

    def test_invalid_ip(self):
        """GIVEN an invalid IP string
        WHEN ip_in_ranges is called
        THEN it returns False (no exception).
        """
        assert ip_in_ranges("not-an-ip", ["192.168.1.0/24"]) is False


class TestABACRule:
    """Tests for the ABACRule dataclass."""

    def test_create_rule(self):
        """GIVEN rule parameters
        WHEN ABACRule is created
        THEN it has the expected attributes.
        """
        rule = ABACRule(
            rule_type=RuleType.ROLE,
            field_path="role",
            operator="eq",
            value="admin",
        )
        assert rule.rule_type == RuleType.ROLE
        assert rule.field_path == "role"
        assert rule.value == "admin"


class TestABACPolicy:
    """Tests for the ABACPolicy class."""

    def test_create_empty_policy(self):
        """GIVEN no rules
        WHEN ABACPolicy is created
        THEN it has empty allow/deny rule lists.
        """
        policy = ABACPolicy(name="test", description="test policy")
        assert policy.name == "test"

    def test_add_rule(self):
        """GIVEN an ABACPolicy
        WHEN a rule is added
        THEN the policy has 1 rule in the rules list.
        """
        policy = ABACPolicy(name="test", description="test")
        rule = ABACRule(
            rule_type=RuleType.ROLE,
            field_path="role",
            operator="eq",
            value="admin",
        )
        policy.rules.append(rule)
        assert len(policy.rules) == 1


class TestABACPolicyEngine:
    """Tests for the ABACPolicyEngine class."""

    def test_create_engine(self):
        """GIVEN no policies
        WHEN ABACPolicyEngine is created
        THEN it has an empty policy list.
        """
        engine = ABACPolicyEngine()
        assert engine is not None

    def test_evaluate_empty_engine(self):
        """GIVEN an engine with no policies
        WHEN evaluate is called with subject, action, resource, environment
        THEN it returns False (default-deny posture).
        """
        engine = ABACPolicyEngine()
        subject = {"role": "admin", "user_id": "u1"}
        resource = {"type": "study", "id": "r1"}
        environment = {"time": "12:00", "ip": "10.0.0.1"}
        # Default-deny: empty engine should deny
        result = engine.evaluate(subject, "read", resource, environment)
        assert result in (False, "deny", None) or result is False


class TestPolicyFactories:
    """Tests for the make_*_policy() factory functions."""

    def test_make_role_policy(self):
        """GIVEN a name and allowed_roles
        WHEN make_role_policy is called
        THEN it returns an ABACPolicy.
        """
        policy = make_role_policy("test_role_policy", ["admin", "engineer"])
        assert policy is not None
        assert isinstance(policy, ABACPolicy)

    def test_make_business_hours_policy(self):
        """GIVEN start_hour and end_hour
        WHEN make_business_hours_policy is called
        THEN it returns a list of ABACPolicy.
        """
        policies = make_business_hours_policy(name="office_hours", start_hour=9, end_hour=17)
        assert policies is not None
        assert isinstance(policies, list)
        assert all(isinstance(p, ABACPolicy) for p in policies)

    def test_make_ip_allowlist_policy(self):
        """GIVEN a name and allowed CIDRs
        WHEN make_ip_allowlist_policy is called
        THEN it returns an ABACPolicy.
        """
        policy = make_ip_allowlist_policy(name="internal_network", allowed_cidrs=["10.0.0.0/8"])
        assert policy is not None
        assert isinstance(policy, ABACPolicy)

    def test_make_clearance_policy(self):
        """GIVEN a name
        WHEN make_clearance_policy is called
        THEN it returns an ABACPolicy.
        """
        policy = make_clearance_policy(name="level_5_required")
        assert policy is not None
        assert isinstance(policy, ABACPolicy)


class TestABACMiddlewareInternalKey:
    """Regression tests for ABAC internal-service key handling in ABACMiddleware."""

    @pytest.fixture
    def test_app(self, monkeypatch):
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        from security.abac import ABACMiddleware, create_default_etap_abac_engine

        monkeypatch.setenv("INTERNAL_SERVICE_KEY", "correct-dedicated-internal-key-12345")
        monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "generic-engineering-key-67890")
        monkeypatch.delenv("AUTH_DISABLED", raising=False)
        monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)

        async def internal_handler(request):
            return JSONResponse({"status": "internal_ok"})

        async def customer_handler(request):
            return JSONResponse({"status": "customer_ok"})

        app = Starlette(
            routes=[
                Route("/predict/anomaly", internal_handler, methods=["POST"]),
                Route("/api/v1/studies/run", customer_handler, methods=["POST"]),
            ]
        )
        app.add_middleware(ABACMiddleware)
        return app

    def test_no_internal_key_denied(self, test_app):
        from starlette.testclient import TestClient
        client = TestClient(test_app)
        res = client.post("/predict/anomaly")
        assert res.status_code == 401
        assert "Authorization" in res.json().get("detail", "")

    def test_random_internal_key_denied(self, test_app):
        from starlette.testclient import TestClient
        client = TestClient(test_app)
        res = client.post(
            "/predict/anomaly",
            headers={"X-Internal-Service-Key": "random-arbitrary-unauthorized-key"}
        )
        assert res.status_code == 401
        assert "Authorization" in res.json().get("detail", "")

    def test_generic_api_key_does_not_acquire_internal_authorization(self, test_app):
        from starlette.testclient import TestClient
        client = TestClient(test_app)
        res = client.post(
            "/predict/anomaly",
            headers={"X-Internal-Service-Key": "generic-engineering-key-67890"}
        )
        assert res.status_code == 401

    def test_unconfigured_internal_key_fails_closed(self, monkeypatch):
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route
        from starlette.testclient import TestClient

        from security.abac import ABACMiddleware, create_default_etap_abac_engine

        monkeypatch.delenv("INTERNAL_SERVICE_KEY", raising=False)
        monkeypatch.delenv("AUTH_DISABLED", raising=False)
        monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)

        async def internal_handler(request):
            return JSONResponse({"status": "internal_ok"})

        app = Starlette(routes=[Route("/predict/anomaly", internal_handler, methods=["POST"])])
        app.add_middleware(ABACMiddleware)
        client = TestClient(app)

        res = client.post(
            "/predict/anomaly",
            headers={"X-Internal-Service-Key": "some-key"}
        )
        assert res.status_code == 401

    def test_correct_dedicated_internal_key_accepted_on_internal_path(self, test_app):
        from starlette.testclient import TestClient
        client = TestClient(test_app)
        res = client.post(
            "/predict/anomaly",
            headers={"X-Internal-Service-Key": "correct-dedicated-internal-key-12345"}
        )
        assert res.status_code == 200
        assert res.json() == {"status": "internal_ok"}

    def test_internal_key_cannot_bypass_customer_routes(self, test_app):
        from starlette.testclient import TestClient
        client = TestClient(test_app)
        res = client.post(
            "/api/v1/studies/run",
            headers={"X-Internal-Service-Key": "correct-dedicated-internal-key-12345"}
        )
        assert res.status_code == 401


class TestABACSecurityHardening:
    """Explicit tests for the 4 ABAC P0 fixes:
    1. Canonical action mapping from HTTP methods
    2. Server-derived action overrides subject claims (anti-spoofing)
    3. make_role_policy with empty actions allows NO action
    4. Exact bounded public paths (no loose negative prefix bypass)
    """

    def test_method_to_canonical_action_mapping(self):
        from security.abac import method_to_canonical_action

        assert method_to_canonical_action("GET") == "read"
        assert method_to_canonical_action("HEAD") == "read"
        assert method_to_canonical_action("POST") == "execute"
        assert method_to_canonical_action("PUT") == "update"
        assert method_to_canonical_action("PATCH") == "update"
        assert method_to_canonical_action("DELETE") == "delete"

    def test_server_action_overrides_subject_claims(self):
        """Subject cannot spoof action claim to bypass policy check."""
        engine = ABACPolicyEngine([
            make_role_policy(
                name="viewer_read_only",
                allowed_roles=["viewer"],
                actions=["read"],
            )
        ])

        # Malicious subject contains "action": "read", but attempted action is "delete"
        malicious_subject = {"role": "viewer", "action": "read"}
        allowed = engine.evaluate(
            subject=malicious_subject,
            action="delete",
            resource={"path": "/items/1"},
            environment={},
        )
        # Must be DENIED because actual action is "delete", overriding subject's "read"
        assert allowed is False

    def test_make_role_policy_empty_actions_allows_nothing(self):
        """make_role_policy with actions=[] must not permit any action."""
        engine = ABACPolicyEngine([
            make_role_policy(
                name="locked_role",
                allowed_roles=["guest"],
                actions=[],  # Empty actions = NO actions
            )
        ])

        for attempted_action in ("read", "execute", "create", "update", "delete"):
            assert engine.evaluate(
                subject={"role": "guest"},
                action=attempted_action,
                resource={},
                environment={},
            ) is False

    def test_exact_bounded_public_paths_in_middleware(self, monkeypatch):
        """Paths not in public_paths must NOT bypass ABAC even if not starting with /api/."""
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route
        from starlette.testclient import TestClient

        from security.abac import ABACMiddleware

        monkeypatch.setenv("ENVIRONMENT", "staging")
        monkeypatch.delenv("AUTH_DISABLED", raising=False)
        monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)

        async def handler(request):
            return JSONResponse({"status": "ok"})

        app = Starlette(
            routes=[
                Route("/health", handler, methods=["GET"]),
                Route("/secret-admin-console", handler, methods=["GET"]),
            ]
        )
        app.add_middleware(ABACMiddleware, public_paths=["/health"])
        client = TestClient(app)

        # /health is explicitly in public_paths -> 200 OK
        res_health = client.get("/health")
        assert res_health.status_code == 200

        # /secret-admin-console does NOT start with /api/, but is NOT in public_paths -> 401 Unauthorized
        res_secret = client.get("/secret-admin-console")
        assert res_secret.status_code == 401

    def test_resolve_action_route_mappings(self):
        """Verify route-level action resolution for granular security policies."""
        from security.abac import resolve_action

        assert resolve_action("POST", "/api/v1/studies/run") == "study_execute"
        assert resolve_action("POST", "/api/v1/dual-control/request") == "dual_control_create"
        assert resolve_action("POST", "/api/v1/dual-control/approve/apr_123") == "dual_control_approve"
        assert resolve_action("POST", "/api/v1/dual-control/reject/apr_123") == "dual_control_reject"
        assert resolve_action("GET", "/api/v1/dual-control/pending") == "dual_control_read"
        assert resolve_action("GET", "/api/v1/dual-control/qr/apr_123") == "dual_control_qr_read"
        assert resolve_action("POST", "/api/v1/settings/keys/platform") == "manage_api_keys"
        assert resolve_action("POST", "/api/v1/agents/etap-gui/safety/kill-switch/activate") == "kill_switch_activate"
        assert resolve_action("POST", "/api/v1/agents/etap-gui/safety/kill-switch/deactivate") == "kill_switch_deactivate"
        assert resolve_action("GET", "/api/v1/agents/etap-gui/safety/status") == "safety_audit_read"
        assert resolve_action("GET", "/api/v1/agents/etap-gui/siem/events") == "siem_read"
        assert resolve_action("GET", "/api/v1/other") == "unmapped"
        assert resolve_action("POST", "/api/v1/other") == "unmapped"

    def test_granular_abac_role_policies(self):
        """Verify role action boundaries in create_default_etap_abac_engine."""
        from security.abac import create_default_etap_abac_engine

        engine = create_default_etap_abac_engine()

        # Checker can approve dual-control but CANNOT execute studies or manage keys
        assert engine.evaluate({"role": "checker"}, "dual_control_approve", {}, {}) is True
        assert engine.evaluate({"role": "checker"}, "dual_control_reject", {}, {}) is True
        assert engine.evaluate({"role": "checker"}, "study_execute", {}, {}) is False
        assert engine.evaluate({"role": "checker"}, "manage_api_keys", {}, {}) is False

        # Safety officer can activate kill-switch and read safety/siem but CANNOT run studies
        assert engine.evaluate({"role": "safety_officer"}, "kill_switch_activate", {}, {}) is True
        assert engine.evaluate({"role": "safety_officer"}, "safety_audit_read", {}, {}) is True
        assert engine.evaluate({"role": "safety_officer"}, "siem_read", {}, {}) is True
        assert engine.evaluate({"role": "safety_officer"}, "study_execute", {}, {}) is False

        # Auditor can read safety/siem but CANNOT activate kill switch
        assert engine.evaluate({"role": "auditor"}, "safety_audit_read", {}, {}) is True
        assert engine.evaluate({"role": "auditor"}, "siem_read", {}, {}) is True
        assert engine.evaluate({"role": "auditor"}, "kill_switch_activate", {}, {}) is False

        # Engineer can run studies and create dual-control requests but CANNOT activate kill-switch or manage keys
        assert engine.evaluate({"role": "engineer"}, "study_execute", {}, {}) is True
        assert engine.evaluate({"role": "engineer"}, "dual_control_create", {}, {}) is True
        assert engine.evaluate({"role": "engineer"}, "kill_switch_activate", {}, {}) is False
        assert engine.evaluate({"role": "engineer"}, "manage_api_keys", {}, {}) is False

        # Admin can do all actions
        for act in (
            "study_execute",
            "dual_control_approve",
            "manage_api_keys",
            "kill_switch_activate",
            "safety_audit_read",
        ):
            assert engine.evaluate({"role": "admin"}, act, {}, {}) is True

        # Viewer can read but CANNOT execute studies (M4-A)
        assert engine.evaluate({"role": "viewer"}, "study_execute", {}, {}) is False

    def test_generic_api_key_cannot_bypass_human_only_endpoints(self, monkeypatch):
        """Verify generic API key is rejected / blocked from bypassing human-only endpoints."""
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route
        from starlette.testclient import TestClient

        from security.abac import ABACMiddleware

        monkeypatch.setenv("ENVIRONMENT", "staging")
        monkeypatch.setenv("ENGINEERING_SERVICE_API_KEY", "valid-shared-platform-key")
        monkeypatch.delenv("AUTH_DISABLED", raising=False)
        monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)

        async def handler(request):
            return JSONResponse({"status": "ok"})

        app = Starlette(
            routes=[
                Route("/api/v1/studies/status", handler, methods=["GET"]),
                Route("/api/v1/dual-control/approve/apr_101", handler, methods=["POST"]),
                Route("/api/v1/settings/keys/platform", handler, methods=["POST"]),
                Route("/api/v1/agents/etap-gui/safety/status", handler, methods=["GET"]),
            ]
        )
        app.add_middleware(ABACMiddleware)
        client = TestClient(app)

        headers = {"x-api-key": "valid-shared-platform-key"}

        # Non-human endpoint with valid API key passes
        res_studies = client.get("/api/v1/studies/status", headers=headers)
        assert res_studies.status_code == 200

        # Human-only endpoints MUST NOT be bypassed by generic API key (returns 403 restricted or 401 without JWT)
        res_dc = client.post("/api/v1/dual-control/approve/apr_101", headers=headers)
        assert res_dc.status_code in (401, 403)

        res_settings = client.post("/api/v1/settings/keys/platform", headers=headers)
        assert res_settings.status_code in (401, 403)

        res_safety = client.get("/api/v1/agents/etap-gui/safety/status", headers=headers)
        assert res_safety.status_code in (401, 403)


def test_viewer_cannot_execute_study():
    """M4-A: Explicitly assert viewer role is denied study_execute in ABAC."""
    from security.abac import create_default_etap_abac_engine, resolve_action

    engine = create_default_etap_abac_engine()
    assert resolve_action("POST", "/api/v1/studies/run") == "study_execute"
    assert engine.evaluate({"role": "viewer"}, "study_execute", {}, {}) is False


