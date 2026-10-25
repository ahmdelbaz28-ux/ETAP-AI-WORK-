"""tests/test_staging_e2e_zero_requests.py

Unit and regression tests verifying:
1. Staging E2E probe aborts on preflight failure (SHA mismatch or SQLite backend)
   issuing ZERO functional requests (/api/v1/studies/run, /api/v1/chat/stream, /api/v1/auth/login).
2. Mandatory login enforcement raises BLOCKED_OWNER_ACTION when credentials are omitted.
3. Incremental SSE probe validates chunk timing, event framing, and HTTP 503 handling.
"""

from __future__ import annotations

import argparse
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
        sse_chunks: List[str] | None = None,
        sse_status: int = 200,
    ):
        super().__init__()
        self.commit_sha = commit_sha
        self.db_backend = db_backend
        self.is_ready = is_ready
        self.sse_chunks = sse_chunks or [
            "event: token\ndata: {\"text\": \"IEEE\"}\n\n",
            "event: token\ndata: {\"text\": \" 3002\"}\n\n",
            "event: done\ndata: [DONE]\n\n",
        ]
        self.sse_status = sse_status
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path

        if path == "/version":
            return httpx.Response(
                200,
                json={"version": "2.1.0", "commit_sha": self.commit_sha},
                request=request,
            )
        elif path == "/readyz":
            return httpx.Response(
                200 if self.is_ready else 503,
                json={
                    "ready": self.is_ready,
                    "checks": {
                        "python": True,
                        "imports": True,
                        "db": self.db_backend,
                        "redis": "not_configured_single_replica",
                    },
                },
                request=request,
            )
        elif path == "/healthz":
            return httpx.Response(
                200,
                json={"status": "ok", "environment": "staging"},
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
            content = "".join(self.sse_chunks).encode("utf-8")
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=content,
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
    # Only preflight /version was called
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


def test_preflight_missing_postgres_zero_functional_requests(monkeypatch):
    """When readiness returns unknown or non-postgres backend, preflight aborts with ZERO functional calls."""
    transport = MockStagingTransport(
        commit_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        db_backend="ok (unknown)",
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

    with pytest.raises(AssertionError, match="BLOCKED_INFRASTRUCTURE.*PostgreSQL"):
        run_full_capability_suite(args)

    functional_paths = [r.url.path for r in transport.requests if r.url.path.startswith("/api/v1/")]
    assert len(functional_paths) == 0, f"Expected 0 functional requests, but got: {functional_paths}"


def test_mandatory_login_enforcement_raises_blocked_owner_action(monkeypatch):
    """When require_login is True and credentials are not provided, raises BLOCKED_OWNER_ACTION."""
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


def test_probe_authenticated_sse_handles_503_blocked_owner_action():
    """HTTP 503 NO_LLM_PROVIDER_CONFIGURED raises RuntimeError with BLOCKED_OWNER_ACTION."""
    transport = MockStagingTransport(sse_status=503)
    client = httpx.Client(transport=transport)

    with pytest.raises(RuntimeError, match="BLOCKED_OWNER_ACTION: SSE streaming gate failed: HTTP 503 NO_LLM_PROVIDER_CONFIGURED"):
        probe_authenticated_sse(
            client=client,
            base_url="https://test",
            auth_header_name="X-API-Key",
            auth_header_value="test-key",
        )


def test_probe_authenticated_sse_framing_rejection():
    """SSE response lacking event: token framing fails assertion."""
    transport = MockStagingTransport(
        sse_chunks=["data: raw unstructured chunk\n\n", "event: done\n[DONE]\n\n"]
    )
    client = httpx.Client(transport=transport)

    with pytest.raises(AssertionError, match="Missing 'event: token' framing"):
        probe_authenticated_sse(
            client=client,
            base_url="https://test",
            auth_header_name="X-API-Key",
            auth_header_value="test-key",
        )
