"""tests/test_study_persistence_identity.py — Verify identity consistency and persistence observability.

Tests for PR #722 merge blocker 3F and Section 5:
1. Derive persistence tenant/user from verified identity (JWT or API-key), not client headers.
2. API-key callers get dedicated deterministic service tenants, never falling back to "default".
3. Persistence failure keeps calculation output but signals persistence_status="failed".
4. ResultStore enforces strict tenant isolation on stored results.
5. HF app registers /ws/sessions/{session_id} WebSocket handler.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.dependencies import CurrentUser
from api.shared_handlers import resolve_trusted_identity
from scripts.test_all_engineering_capabilities import CANONICAL_IEEE_9BUS_SYSTEM

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_hf_app():
    app_path = REPO_ROOT / "hf-space" / "app.py"
    spec = importlib.util.spec_from_file_location("hf_space_app_persistence_test", str(app_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_resolve_trusted_identity_jwt_user():
    user = CurrentUser(
        user_id="usr_tenant_alpha",
        username="alpha_engineer",
        email="alpha@example.com",
        role="engineer",
        tenant_id="cust_tenant_alpha_123",
    )
    eff_user, eff_tenant, eff_role = resolve_trusted_identity(user=user)
    assert eff_user == "usr_tenant_alpha"
    assert eff_tenant == "cust_tenant_alpha_123"
    assert eff_role == "engineer"


def test_resolve_trusted_identity_jwt_user_empty_tenant():
    """P1-J launch remediation: the empty-tenant fallback is a DETERMINISTIC
    compact per-user tenant (t_<uuid5(user_id).hex>, 34 chars — fits tenant_id
    varchar(36); stable across calls so user data never orphans between
    requests)."""
    user = CurrentUser(
        user_id="usr_solo",
        username="solo_user",
        email="solo@example.com",
        role="engineer",
        tenant_id="",
    )
    eff_user, eff_tenant, eff_role = resolve_trusted_identity(user=user)
    assert eff_user == "usr_solo"
    assert eff_tenant.startswith("t_") and len(eff_tenant) == 34
    # Stability: the SAME user always resolves to the SAME tenant.
    _u2, eff_tenant_again, _r2 = resolve_trusted_identity(user=user)
    assert eff_tenant_again == eff_tenant
    assert eff_role == "engineer"


def test_resolve_trusted_identity_api_key_deterministic_isolation():
    key_a = "secret-api-key-aaa"
    key_b = "secret-api-key-bbb"

    user_a, tenant_a, role_a = resolve_trusted_identity(api_key=key_a)
    user_b, tenant_b, role_b = resolve_trusted_identity(api_key=key_b)

    assert tenant_a != "default"
    assert tenant_b != "default"
    assert tenant_a != tenant_b
    assert tenant_a.startswith("service_tenant_")
    assert tenant_b.startswith("service_tenant_")
    assert user_a.startswith("service_principal:")
    assert user_b.startswith("service_principal:")
    assert role_a == "service_principal"


@pytest.mark.asyncio
async def test_results_store_rejects_empty_tenant(monkeypatch, tmp_path):
    from api.database import init_db
    from api.results_store import create_result

    monkeypatch.setenv("RESULT_STORE_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/results.db")
    await init_db()

    with pytest.raises(HTTPException) as exc_info:
        await create_result(tenant_id="", summary_json={"test": 1})
    assert exc_info.value.status_code == 400
    assert "tenant_id is required" in exc_info.value.detail


@pytest.mark.asyncio
async def test_results_store_strict_tenant_isolation(monkeypatch, tmp_path):
    from api.database import init_db
    from api.results_store import create_result, get_result

    monkeypatch.setenv("RESULT_STORE_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/results.db")
    await init_db()

    tenant_alpha = "tenant_alpha_999"
    tenant_beta = "tenant_beta_888"

    res_id = await create_result(
        tenant_id=tenant_alpha,
        project_id="proj_123",
        created_by="user_alpha",
        summary_json={"study_type": "load_flow", "status": "completed"},
    )
    assert res_id is not None

    record_alpha = await get_result(tenant_alpha, res_id)
    assert record_alpha is not None
    assert record_alpha["id"] == res_id
    assert record_alpha["tenant_id"] == tenant_alpha
    assert record_alpha["project_id"] == "proj_123"
    assert record_alpha["created_by"] == "user_alpha"

    # Cross-tenant read must return None (404)
    record_beta = await get_result(tenant_beta, res_id)
    assert record_beta is None


@pytest.mark.asyncio
async def test_hf_app_study_run_persistence_success(monkeypatch):
    hf_app_mod = _load_hf_app()
    app = hf_app_mod.app

    fake_result = {
        "success": True,
        "status": "completed",
        "study_type": "load_flow",
        "data": {"converged": True, "buses": {}},
        "warnings": [],
        "errors": [],
    }

    mock_persist = AsyncMock(return_value="res_stored_12345")
    mock_run_study = AsyncMock(return_value=dict(fake_result))

    with (
        patch("api.shared_handlers.run_study_lightweight_async", mock_run_study),
        patch("api.results_store.persist_study_result", mock_persist),
    ):
        client = TestClient(app)
        headers = {
            "Authorization": "Bearer fake_token",
            "X-Tenant-ID": "evil_injected_tenant",  # Must be ignored in favor of resolved identity
        }

        # Override user dependency
        user = CurrentUser(
            user_id="usr_canonical_99",
            username="eng_99",
            email="eng99@test.com",
            role="engineer",
            tenant_id="tenant_canonical_99",
        )
        app.dependency_overrides[hf_app_mod.get_optional_current_user_from_header] = lambda: user

        try:
            resp = client.post(
                "/api/v1/studies/run",
                json={
                    "study_type": "load_flow",
                    "system": CANONICAL_IEEE_9BUS_SYSTEM,
                    "project_id": "proj_provenance_test",
                    "parameters": {},
                },
                headers=headers,
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["success"] is True
            assert data["result_id"] == "res_stored_12345"
            assert data["persisted"] is True
            assert data["persistence_status"] == "persisted"

            # Assert persist_study_result was called with TRUSTED tenant, not injected
            mock_persist.assert_called_once()
            call_kwargs = mock_persist.call_args.kwargs
            assert call_kwargs["tenant_id"] == "tenant_canonical_99"
            assert call_kwargs["project_id"] == "proj_provenance_test"
            assert call_kwargs["created_by"] == "usr_canonical_99"
        finally:
            app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_hf_app_study_run_persistence_failure_observability(monkeypatch):
    hf_app_mod = _load_hf_app()
    app = hf_app_mod.app

    fake_result = {
        "success": True,
        "status": "completed",
        "study_type": "load_flow",
        "data": {"converged": True, "buses": {}},
        "warnings": [],
        "errors": [],
    }

    mock_run_study = AsyncMock(return_value=dict(fake_result))
    mock_persist = AsyncMock(side_effect=RuntimeError("Database connection lost during write"))

    with (
        patch("api.shared_handlers.run_study_lightweight_async", mock_run_study),
        patch("api.results_store.persist_study_result", mock_persist),
    ):
        client = TestClient(app)
        user = CurrentUser(
            user_id="usr_canonical_99",
            username="eng_99",
            email="eng99@test.com",
            role="engineer",
            tenant_id="tenant_canonical_99",
        )
        app.dependency_overrides[hf_app_mod.get_optional_current_user_from_header] = lambda: user

        try:
            resp = client.post(
                "/api/v1/studies/run",
                json={
                    "study_type": "load_flow",
                    "system": CANONICAL_IEEE_9BUS_SYSTEM,
                    "parameters": {},
                },
            )
            assert resp.status_code == 200
            data = resp.json()
            # Calculation data must be intact
            assert data["success"] is True
            assert "converged" in data["data"]
            # Persistence failure must be observable
            assert data["persisted"] is False
            assert data["persistence_status"] == "failed"
            assert "Database connection lost" in data["persistence_error"]
            assert "result_id" not in data
            assert "resultId" not in data
        finally:
            app.dependency_overrides.clear()


def test_hf_space_registers_session_stream_websocket():
    hf_app_mod = _load_hf_app()
    app = hf_app_mod.app
    ws_routes = [r.path for r in app.routes if hasattr(r, "path") and "websocket" in type(r).__name__.lower()]
    assert "/ws/sessions/{session_id}" in ws_routes, (
        f"Expected '/ws/sessions/{{session_id}}' to be registered on hf-space/app.py. Found: {ws_routes}"
    )
