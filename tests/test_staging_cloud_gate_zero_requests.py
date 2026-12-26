"""Regression tests proving that a mismatched candidate release SHA or SQLite DB

results in ZERO functional HTTP requests sent to cloud endpoints.
Section 3 Release Gate Procedure:
- Never issue functional study, mutating, authenticated capability, or SSE requests
  when runtime identity is mismatched or database is not persistent PostgreSQL.
- Return explicit per-path statuses (BLOCKED_DEPLOYMENT_IDENTITY or BLOCKED_INFRASTRUCTURE)
  with zero HTTP traffic.
"""

from __future__ import annotations

import httpx
import pytest

from engine.capability_registry import get_capability_registry, reset_capability_registry
from scripts.test_all_engineering_capabilities import (
    test_cloud_execution as run_cloud_execution,
)

# Prevent pytest from collecting the helper function as a test
run_cloud_execution.__test__ = False


class RequestCountingTransport(httpx.BaseTransport):
    """Test transport that counts HTTP requests and records the requested URLs."""

    def __init__(self):
        super().__init__()
        self.call_count = 0
        self.requested_urls: list[str] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.call_count += 1
        self.requested_urls.append(str(request.url))
        # If any request is made unexpectedly, return 500
        return httpx.Response(500, request=request, text="Unexpected request issued to transport")


def test_zero_requests_when_identity_blocked():
    """Verify that is_identity_blocked=True short-circuits with 0 HTTP requests."""
    transport = RequestCountingTransport()
    client = httpx.Client(transport=transport)

    registry = get_capability_registry()
    lf_cap = registry.get_capability_definition("load_flow")
    assert lf_cap is not None

    res = run_cloud_execution(
        client=client,
        base_url="https://bazahmedux-ahmedetap.hf.space",
        capability="load_flow",
        cap_def=lf_cap,
        api_key="test-api-key",
        is_identity_blocked=True,
        is_db_blocked=False,
    )

    assert res["status"] == "BLOCKED_DEPLOYMENT_IDENTITY"
    assert res["http_status"] == "N/A"
    assert res["duration_sec"] == 0.0
    assert "zero functional HTTP requests issued" in res["evidence"]
    assert transport.call_count == 0, f"Expected 0 requests, but got {transport.call_count}: {transport.requested_urls}"


def test_zero_requests_when_db_blocked():
    """Verify that is_db_blocked=True short-circuits with 0 HTTP requests."""
    transport = RequestCountingTransport()
    client = httpx.Client(transport=transport)

    registry = get_capability_registry()
    sc_cap = registry.get_capability_definition("short_circuit")
    assert sc_cap is not None

    res = run_cloud_execution(
        client=client,
        base_url="https://bazahmedux-ahmedetap.hf.space",
        capability="short_circuit",
        cap_def=sc_cap,
        api_key="test-api-key",
        is_identity_blocked=False,
        is_db_blocked=True,
    )

    assert res["status"] == "BLOCKED_INFRASTRUCTURE"
    assert res["http_status"] == "N/A"
    assert res["duration_sec"] == 0.0
    assert "zero functional HTTP requests issued" in res["evidence"]
    assert transport.call_count == 0, f"Expected 0 requests, but got {transport.call_count}: {transport.requested_urls}"


@pytest.mark.parametrize("failing_preflight_scenario", [
    {"desc": "missing_env", "responses": {"/version": (200, {"commit_sha": "a" * 40}), "/healthz": (200, {"status": "ok"}), "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": "guunodspzhcxpmdwwyjv"}})}},
    {"desc": "non_staging_env", "responses": {"/version": (200, {"commit_sha": "a" * 40}), "/healthz": (200, {"status": "ok", "environment": "production"}), "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": "guunodspzhcxpmdwwyjv"}})}},
    {"desc": "missing_project_ref", "responses": {"/version": (200, {"commit_sha": "a" * 40}), "/healthz": (200, {"status": "ok", "environment": "staging"}), "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)"}})}},
    {"desc": "wrong_project_ref", "responses": {"/version": (200, {"commit_sha": "a" * 40}), "/healthz": (200, {"status": "ok", "environment": "staging"}), "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": "other_ref"}})}},
    {"desc": "prod_project_ref", "responses": {"/version": (200, {"commit_sha": "a" * 40}), "/healthz": (200, {"status": "ok", "environment": "staging"}), "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": "kuqwgxzkscqqftcrcuqe"}})}},
    {"desc": "sqlite_db", "responses": {"/version": (200, {"commit_sha": "a" * 40}), "/healthz": (200, {"status": "ok", "environment": "staging"}), "/readyz": (200, {"ready": True, "checks": {"db": "ok (sqlite)", "project_ref": "guunodspzhcxpmdwwyjv"}})}},
    {"desc": "ready_false", "responses": {"/version": (200, {"commit_sha": "a" * 40}), "/healthz": (200, {"status": "ok", "environment": "staging"}), "/readyz": (200, {"ready": False, "checks": {"db": "ok (postgres)", "project_ref": "guunodspzhcxpmdwwyjv"}})}},
    {"desc": "missing_commit_sha", "responses": {"/version": (200, {"version": "3.1.0"}), "/healthz": (200, {"status": "ok", "environment": "staging"}), "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": "guunodspzhcxpmdwwyjv"}})}},
    {"desc": "sha_mismatch", "responses": {"/version": (200, {"commit_sha": "b" * 40}), "/healthz": (200, {"status": "ok", "environment": "staging"}), "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": "guunodspzhcxpmdwwyjv"}})}},
    {"desc": "version_500", "responses": {"/version": (500, {"error": "down"}), "/healthz": (200, {"status": "ok", "environment": "staging"}), "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": "guunodspzhcxpmdwwyjv"}})}},
    {"desc": "readyz_503", "responses": {"/version": (200, {"commit_sha": "a" * 40}), "/healthz": (200, {"status": "ok", "environment": "staging"}), "/readyz": (503, {"error": "unhealthy"})}},
])
def test_preflight_failures_prevent_functional_requests(failing_preflight_scenario):
    """Proves that missing env, missing project_ref, ready=false, sqlite, wrong ref,

    missing/mismatched SHA, and HTTP errors all fail preflight and guarantee ZERO functional requests.
    """
    from scripts.test_all_engineering_capabilities import probe_ingress_preflight

    candidate_sha = "a" * 40
    responses = failing_preflight_scenario["responses"]

    class MockPreflightTransport(httpx.BaseTransport):
        def __init__(self):
            super().__init__()
            self.functional_calls = 0

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path in responses:
                status, json_data = responses[path]
                return httpx.Response(status, json=json_data, request=request)
            # Any functional request (/api/v1/studies/run, /api/v1/chat/stream, etc.)
            self.functional_calls += 1
            return httpx.Response(500, json={"error": "Unexpected functional request"}, request=request)

    transport = MockPreflightTransport()
    client = httpx.Client(transport=transport)

    probe = probe_ingress_preflight(client, "https://mock-staging", candidate_sha)
    assert probe["is_blocked"] is True

    registry = get_capability_registry()
    lf_cap = registry.get_capability_definition("load_flow")
    assert lf_cap is not None

    res = run_cloud_execution(
        client=client,
        base_url="https://mock-staging",
        capability="load_flow",
        cap_def=lf_cap,
        api_key="test-key",
        is_identity_blocked=probe["is_identity_blocked"],
        is_db_blocked=probe["is_db_blocked"],
        is_infra_blocked=probe["is_infra_blocked"],
    )

    assert res["status"] in ("BLOCKED_DEPLOYMENT_IDENTITY", "BLOCKED_INFRASTRUCTURE")
    assert res["http_status"] == "N/A"
    assert transport.functional_calls == 0


def test_zero_requests_for_platform_capabilities_when_blocked():
    """Verify that platform capabilities (report, anomaly, predictive) issue 0 requests when blocked."""
    transport = RequestCountingTransport()
    client = httpx.Client(transport=transport)

    registry = get_capability_registry()
    for cap_id in ("report", "anomaly", "predictive", "validation", "code_guard"):
        cap_def = registry.get_capability_definition(cap_id)
        assert cap_def is not None

        res = run_cloud_execution(
            client=client,
            base_url="https://bazahmedux-ahmedetap.hf.space",
            capability=cap_id,
            cap_def=cap_def,
            api_key="test-api-key",
            is_identity_blocked=True,
            is_db_blocked=False,
        )

        assert res["status"] == "BLOCKED_DEPLOYMENT_IDENTITY"
        assert res["http_status"] == "N/A"
        assert transport.call_count == 0, f"Platform capability '{cap_id}' issued unexpected HTTP traffic!"


def test_production_target_prohibited_zero_requests():
    """Verify that attempting to execute against a production target is rejected with 0 requests."""
    transport = RequestCountingTransport()
    client = httpx.Client(transport=transport)

    registry = get_capability_registry()
    cap_def = registry.get_capability_definition("load_flow")
    assert cap_def is not None

    res = run_cloud_execution(
        client=client,
        base_url="https://production.etap.com/api",
        capability="load_flow",
        cap_def=cap_def,
        api_key="test-api-key",
        is_identity_blocked=False,
        is_db_blocked=False,
    )

    assert res["status"] == "FAIL"
    assert res["http_status"] == "prohibited_target"
    assert "PROHIBITED_TARGET" in res["evidence"]
    assert transport.call_count == 0


def test_all_capabilities_issue_zero_requests_when_identity_blocked():
    """Verify across ALL canonical capabilities (33 since ahmed_etap_orchestration
    joined the canonical registry in Round-3) that exactly 0 requests are issued
    when identity is blocked."""
    transport = RequestCountingTransport()
    client = httpx.Client(transport=transport)

    # Reset registry to canonical state in case prior test suites registered transient test caps
    registry = reset_capability_registry()
    all_caps = registry.all_capabilities()
    assert len(all_caps) == 33

    for cap_id, cap_def in all_caps.items():
        res = run_cloud_execution(
            client=client,
            base_url="https://bazahmedux-ahmedetap.hf.space",
            capability=cap_id,
            cap_def=cap_def,
            api_key="test-api-key",
            is_identity_blocked=True,
            is_db_blocked=False,
        )
        assert res["status"] == "BLOCKED_DEPLOYMENT_IDENTITY"

    assert transport.call_count == 0, (
        f"Expected exactly 0 HTTP requests across all canonical capabilities, but issued {transport.call_count}!"
    )
