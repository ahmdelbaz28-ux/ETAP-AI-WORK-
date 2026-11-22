"""Unit tests for independent ingress preflight probing in test_all_engineering_capabilities.py."""

from __future__ import annotations

import httpx
import pytest

from scripts.test_all_engineering_capabilities import (
    PROD_SUPABASE_PROJECT_REF,
    STAGING_SUPABASE_PROJECT_REF,
    probe_ingress_preflight,
)


class MockTransport(httpx.BaseTransport):
    def __init__(self, responses: dict[str, tuple[int, dict]]):
        super().__init__()
        self.responses = responses

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in self.responses:
            status, json_data = self.responses[path]
            return httpx.Response(status, json=json_data, request=request)
        return httpx.Response(404, json={"error": "Not Found"}, request=request)


def test_probe_ingress_preflight_success():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": candidate_sha}),
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": STAGING_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["identity_match"] is True
    assert res["is_identity_blocked"] is False
    assert res["is_postgres"] is True
    assert res["is_db_blocked"] is False
    assert res["is_env_blocked"] is False
    assert res["is_ready_blocked"] is False
    assert res["is_infra_blocked"] is False
    assert res["is_blocked"] is False
    assert res["deployed_sha"] == candidate_sha
    assert res["project_ref"] == STAGING_SUPABASE_PROJECT_REF


def test_probe_ingress_preflight_sha_mismatch():
    candidate_sha = "a" * 40
    stale_sha = "b" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": stale_sha}),
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": STAGING_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["identity_match"] is False
    assert res["is_identity_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_missing_commit_sha():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0"}),  # missing commit_sha
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": STAGING_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["identity_match"] is False
    assert res["is_identity_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_malformed_commit_sha():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": "not_40_hex"}),
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": STAGING_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["identity_match"] is False
    assert res["is_identity_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_missing_environment():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": candidate_sha}),
        "/healthz": (200, {"status": "ok"}),  # missing environment field
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": STAGING_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["is_env_blocked"] is True
    assert res["is_infra_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_non_staging_environment():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": candidate_sha}),
        "/healthz": (200, {"status": "ok", "environment": "production"}),  # rejected environment
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": STAGING_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["is_env_blocked"] is True
    assert res["is_infra_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_missing_project_ref():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": candidate_sha}),
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)"}}),  # missing project_ref
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["is_db_blocked"] is True
    assert res["is_infra_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_wrong_project_ref():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": candidate_sha}),
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": "some_other_project"}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["is_db_blocked"] is True
    assert res["is_infra_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_ready_false():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": candidate_sha}),
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": False, "checks": {"db": "ok (postgres)", "project_ref": STAGING_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["ready"] is False
    assert res["is_ready_blocked"] is True
    assert res["is_infra_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_sqlite_rejected():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": candidate_sha}),
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (sqlite)", "project_ref": STAGING_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["identity_match"] is True
    assert res["is_postgres"] is False
    assert res["is_db_blocked"] is True
    assert res["is_infra_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_prod_ref_rejected():
    candidate_sha = "a" * 40
    responses = {
        "/version": (200, {"version": "3.1.0", "commit_sha": candidate_sha}),
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": PROD_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["is_db_blocked"] is True
    assert res["is_infra_blocked"] is True
    assert res["is_blocked"] is True


def test_probe_ingress_preflight_unreachable():
    class FailingTransport(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Failed to connect")

    client = httpx.Client(transport=FailingTransport())
    res = probe_ingress_preflight(client, "https://mock-ingress", "a" * 40)

    assert res["identity_match"] is False
    assert res["is_identity_blocked"] is True
    assert res["is_postgres"] is False
    assert res["is_db_blocked"] is True
    assert res["is_infra_blocked"] is True
    assert res["is_blocked"] is True
    assert res["error"] is not None


def test_probe_ingress_preflight_endpoint_http_error():
    candidate_sha = "a" * 40
    responses = {
        "/version": (500, {"error": "Internal Error"}),
        "/healthz": (200, {"status": "ok", "environment": "staging"}),
        "/readyz": (200, {"ready": True, "checks": {"db": "ok (postgres)", "project_ref": STAGING_SUPABASE_PROJECT_REF}}),
    }
    client = httpx.Client(transport=MockTransport(responses))
    res = probe_ingress_preflight(client, "https://mock-ingress", candidate_sha)

    assert res["is_identity_blocked"] is True
    assert res["is_blocked"] is True
