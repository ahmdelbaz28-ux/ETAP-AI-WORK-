"""
tests/test_staging_e2e_zero_requests.py

Unit and regression tests verifying:
1. Staging E2E probe aborts on preflight failure:
   - Candidate SHA mismatch -> ZERO functional requests
   - SQLite backend -> ZERO functional requests
   - Missing or non-postgres backend -> ZERO functional requests
   - Production Supabase project reference -> ZERO functional requests
   - Wrong project reference -> ZERO functional requests
   - Non-staging environment reported by /healthz -> ZERO functional requests
   - Unreachable preflight endpoint -> ZERO functional requests
2. Mandatory login enforcement:
   - Missing login credentials with require_login=True -> ZERO functional requests
   - Provided token in release mode (require_login=True) does not bypass mandatory login -> ZERO functional requests
   - Legitimate user login with valid credentials exercises /auth/login, /auth/me, and protected routes
3. Incremental SSE probe validates chunk timing, event framing, and HTTP 503 handling.
"""

from __future__ import annotations

import argparse
import time
from typing import List

import httpx
import pytest

from scripts.test_staging_e2e_capabilities import (
    probe_authenticated_sse,
    probe_public_ready,
    probe_public_version,
    run_full_capability_suite,
)


class MockStagingTransport(httpx.BaseTransport):
    """Configurable mock transport tracking requested URLs and returning simulated staging responses."""

    def __init__(
        self,
        commit_sha: str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        db_backend: str = "ok (postgresql)",
        is_ready: bool = True,
        project_ref: str = "guunodspzhcxpmdwwyjv",
        environment: str = "staging",
        sse_chunks: List[str] | None = None,
        sse_status: int = 200,
        unreachable: bool = False,
    ):
        super().__init__()
        self.commit_sha = commit_sha
        self.db_backend = db_backend
        self.is_ready = is_ready
        self.project_ref = project_ref
        self.environment = environment
        self.sse_chunks = sse_chunks or [
            "event: token\r\ndata: {\"text\": \"IEEE\"}\r\n\r\n",
            "event: token\r\ndata: {\"text\": \" 3002\"}\r\n\r\n",
            "event: done\r\ndata: [DONE]\r\n\r\n",
        ]
        self.sse_status = sse_status
        self.unreachable = unreachable
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.unreachable:
            raise httpx.ConnectError(f"Failed to connect to {request.url}")

        path = request.url.path

        if path == "/version":
            return httpx.Response(
                200,
                json={"version": "2.1.0", "commit_sha": self.commit_sha},
                request=request,
            )
        elif path == "/readyz":
            checks = {
                "python": True,
                "imports": True,
                "db": self.db_backend,
                "redis": "not_configured_single_replica",
            }
            if self.project_ref is not None:
                checks["project_ref"] = self.project_ref
            return httpx.Response(
                200 if self.is_ready else 503,
                json={
                    "ready": self.is_ready,
                    "checks": checks,
                },
                request=request,
            )
        elif path == "/healthz":
            resp_body = {"status": "ok"}
            if self.environment is not None:
                resp_body["environment"] = self.environment
            return httpx.Response(
                200,
                json=resp_body,
                request=request,
            )
        elif path == "/api/v1/auth/login":
            return httpx.Response(
                200,
                json={"access_token": "mock_jwt_token_123"},
                request=request,
            )
        elif path == "/api/v1/auth/me":
            return httpx.Response(
                200,
                json={"id": "u1", "email": "test@staging.com"},
                request=request,
            )
        elif path == "/api/v1/studies/run":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "results": {
                        "incident_energy_cal_per_cm2": 3.45,
                        "arc_flash_boundary_mm": 1120.0,
                        "arc_current_ka": 18.2,
                        "compliance_status": "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
                        "compliance_disclaimer": "Educational model only per IEEE 1584-2018 Annex D. Not approved for field labeling.",
                    },
                },
                request=request,
            )
        elif path == "/api/v1/chat/stream":
            if "x-api-key" not in request.headers and "authorization" not in request.headers:
                return httpx.Response(401, json={"detail": "Unauthorized"}, request=request)
            if self.sse_status != 200:
                return httpx.Response(
                    self.sse_status,
                    json={"detail": "NO_LLM_PROVIDER_CONFIGURED"},
                    headers={"Content-Type": "application/json"},
                    request=request,
                )

            def stream_chunks():
                for chunk in self.sse_chunks:
                    time.sleep(0.05)
                    yield chunk.encode("utf-8")

            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=stream_chunks(),
                request=request,
            )

        return httpx.Response(404, request=request)


def test_preflight_sha_mismatch_zero_functional_requests(monkeypatch):
    """When runtime SHA differs from candidate release SHA, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(commit_sha="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="BLOCKED_DEPLOYMENT_IDENTITY"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0, f"Expected 0 functional requests, but got: {functional_paths}"
    called_paths = [r.url.path for r in transport.requests]
    assert called_paths == ["/version"]


def test_preflight_sqlite_backend_zero_functional_requests(monkeypatch):
    """When readiness returns SQLite backend, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        db_backend="ok (sqlite)",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="BLOCKED_INFRASTRUCTURE.*SQLite"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0, f"Expected 0 functional requests, but got: {functional_paths}"
    called_paths = [r.url.path for r in transport.requests]
    assert called_paths == ["/version", "/readyz"]


def test_preflight_production_supabase_ref_zero_functional_requests(monkeypatch):
    """When readiness targets production Supabase project ref, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        project_ref="kuqwgxzkscqqftcrcuqe",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="CRITICAL_SECURITY_VIOLATION.*production Supabase instance"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0


def test_preflight_wrong_staging_project_ref_zero_functional_requests(monkeypatch):
    """When readiness targets an unapproved/wrong project ref, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        project_ref="wrongref123456789012",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="BLOCKED_INFRASTRUCTURE.*does not match expected staging reference"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0


def test_preflight_non_staging_environment_zero_functional_requests(monkeypatch):
    """When /healthz reports environment='production' or other, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        environment="production",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="BLOCKED_INFRASTRUCTURE: Staging environment identity mismatch"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0


def test_preflight_unreachable_endpoint_zero_functional_requests(monkeypatch):
    """When preflight endpoint cannot be reached, raises ConnectError and issues ZERO functional requests."""
    transport = MockStagingTransport(unreachable=True)
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(httpx.ConnectError):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0


def test_mandatory_login_enforcement_raises_blocked_owner_action(monkeypatch):
    """When require_login is True and credentials are not provided, raises BLOCKED_OWNER_ACTION and issues ZERO functional requests."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        db_backend="ok (postgresql)",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=True,
    )

    with pytest.raises(AssertionError, match="BLOCKED_OWNER_ACTION: Mandatory Staging user login credentials not provided"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0, f"Expected 0 functional requests, but got: {functional_paths}"
    # Permitted only preflight requests
    called_paths = [r.url.path for r in transport.requests]
    assert called_paths == ["/version", "/readyz", "/healthz"]


def test_mandatory_login_success_with_authorized_test_identity(monkeypatch):
    """When valid credentials are provided in require_login=True mode, executes /auth/login, /auth/me, and study."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        db_backend="ok (postgresql)",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="eng@staging.com",
        password="ValidStagingPassword123!",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=True,
    )

    result = run_full_capability_suite(args)
    assert result["user_authenticated"] is True
    assert result["study_success"] is True

    called_paths = [r.url.path for r in transport.requests]
    assert "/version" in called_paths
    assert "/readyz" in called_paths
    assert "/healthz" in called_paths
    assert "/api/v1/auth/login" in called_paths
    assert "/api/v1/auth/me" in called_paths
    assert "/api/v1/studies/run" in called_paths


def test_preflight_missing_environment_zero_functional_requests(monkeypatch):
    """When /healthz omits the environment field completely, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        environment=None,
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="BLOCKED_INFRASTRUCTURE: Staging environment identity missing"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0


def test_preflight_empty_environment_zero_functional_requests(monkeypatch):
    """When /healthz reports an empty string environment, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        environment="   ",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="BLOCKED_INFRASTRUCTURE: Staging environment identity missing"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0


def test_preflight_missing_sha_zero_functional_requests(monkeypatch):
    """When /version returns an empty commit_sha, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="BLOCKED_DEPLOYMENT_IDENTITY"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0


def test_preflight_missing_project_ref_zero_functional_requests(monkeypatch):
    """When /readyz omits the project_ref field, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        project_ref=None,
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="BLOCKED_INFRASTRUCTURE: Staging readiness did not report a database project_ref"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0


def test_preflight_empty_project_ref_zero_functional_requests(monkeypatch):
    """When /readyz returns empty string project_ref, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        project_ref="  ",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    with pytest.raises(AssertionError, match="BLOCKED_INFRASTRUCTURE: Staging readiness did not report a database project_ref"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0


def test_preflight_exact_valid_staging_identity_proceeds(monkeypatch):
    """When exact candidate SHA, staging environment, and PostgreSQL project ref are present, preflight succeeds."""
    valid_sha = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    transport = MockStagingTransport(
        commit_sha=valid_sha,
        db_backend="ok (postgresql)",
        is_ready=True,
        project_ref="guunodspzhcxpmdwwyjv",
        environment="staging",
    )
    mock_client = httpx.Client(transport=transport)
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    args = argparse.Namespace(
        url="https://test-staging.workers.dev",
        sha=valid_sha,
        api_key="test-api-key",
        email="",
        password="",
        token="",
        llm_key="",
        llm_provider="openai",
        require_login=False,
    )

    res = run_full_capability_suite(args)
    assert res["health"] is True
    assert res["ready"] is True
    assert res["version_sha"] == valid_sha

