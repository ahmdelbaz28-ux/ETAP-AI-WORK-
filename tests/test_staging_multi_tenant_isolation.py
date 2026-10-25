"""
tests/test_staging_multi_tenant_isolation.py

Real integration test suite verifying multi-tenant isolation across the actual
FastAPI HTTP boundary:
1. Two distinct staging tenants and users (Tenant Alpha vs Tenant Beta).
2. Project and study persistence and retrieval through real HTTP requests (POST, GET, PUT, DELETE).
3. IDOR rejection on cross-tenant read, update, delete, and study execution returning HTTP 404.
4. Inability of client-supplied headers, metadata, or body parameters to override server-side tenant identity.
5. Service-principal API key isolation ensuring separate tenants per key.
"""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.auth import AuthService, User
from api.csrf import generate_csrf_token
from api.database import Base, get_db
from api.dependencies import CurrentUser
from api.routes import app
from api.shared_handlers import run_study_lightweight
from api.tenants import Tenant


@pytest.fixture
async def http_tenant_harness():
    """Create isolated SQLite database, seed tenants and users, and wire httpx.AsyncClient to FastAPI app."""
    db_name = f"sqlite+aiosqlite:///:memory:?cache=shared_{uuid.uuid4().hex}"
    engine = create_async_engine(
        db_name,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with session_maker() as session:
        # Seed Tenants
        t_a = Tenant(id="tenant_alpha_123", name="Tenant Alpha", slug="tenant-alpha", is_active=True)
        t_b = Tenant(id="tenant_beta_456", name="Tenant Beta", slug="tenant-beta", is_active=True)
        session.add_all([t_a, t_b])

        # Seed Users
        pwd_hash = AuthService.hash_password("ComplexPass_123!")
        user_a = User(
            id="user_a_001",
            username="engineer_alpha",
            email="eng@alpha.com",
            password_hash=pwd_hash,
            role="engineer",
            tenant_id="tenant_alpha_123",
            is_active=True,
        )
        user_b = User(
            id="user_b_002",
            username="engineer_beta",
            email="eng@beta.com",
            password_hash=pwd_hash,
            role="engineer",
            tenant_id="tenant_beta_456",
            is_active=True,
        )
        admin_b = User(
            id="admin_b_003",
            username="admin_beta",
            email="admin@beta.com",
            password_hash=pwd_hash,
            role="admin",
            tenant_id="tenant_beta_456",
            is_active=True,
        )
        session.add_all([user_a, user_b, admin_b])
        await session.commit()

    token_a = AuthService.create_access_token("user_a_001", "engineer", "tenant_alpha_123")
    token_b = AuthService.create_access_token("user_b_002", "engineer", "tenant_beta_456")
    token_admin_b = AuthService.create_access_token("admin_b_003", "admin", "tenant_beta_456")

    async def override_get_db():
        async with session_maker() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise
            finally:
                await s.close()

    app.dependency_overrides[get_db] = override_get_db

    csrf_token = generate_csrf_token()

    headers_a = {
        "Authorization": f"Bearer {token_a}",
        "X-CSRF-Token": csrf_token,
    }
    headers_b = {
        "Authorization": f"Bearer {token_b}",
        "X-CSRF-Token": csrf_token,
    }
    headers_admin_b = {
        "Authorization": f"Bearer {token_admin_b}",
        "X-CSRF-Token": csrf_token,
    }

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield {
            "client": client,
            "headers_a": headers_a,
            "headers_b": headers_b,
            "headers_admin_b": headers_admin_b,
            "csrf_token": csrf_token,
        }

    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


@pytest.mark.asyncio
async def test_two_tenant_isolation_and_cross_tenant_rejection_http_boundary(http_tenant_harness):
    client: httpx.AsyncClient = http_tenant_harness["client"]
    h_a = http_tenant_harness["headers_a"]
    h_b = http_tenant_harness["headers_b"]
    h_admin_b = http_tenant_harness["headers_admin_b"]

    # 1. Tenant A creates Project A via HTTP POST /api/v1/projects
    create_a_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Alpha 132kV Substation", "description": "Main grid connection"},
        headers=h_a,
    )
    assert create_a_resp.status_code == 201, f"Failed to create Project A: {create_a_resp.text}"
    proj_a_data = create_a_resp.json()
    proj_a_id = proj_a_data["id"]
    assert proj_a_data["tenant_id"] == "tenant_alpha_123"

    # Tenant A runs a study on Project A via HTTP POST /api/v1/projects/{project_id}/studies
    study_a_resp = await client.post(
        f"/api/v1/projects/{proj_a_id}/studies",
        json={"study_type": "load_flow", "config": {"tolerance": 0.001}},
        headers=h_a,
    )
    assert study_a_resp.status_code == 201, f"Failed to run study on Project A: {study_a_resp.text}"
    study_a_data = study_a_resp.json()
    assert study_a_data["tenant_id"] == "tenant_alpha_123"
    assert study_a_data["project_id"] == proj_a_id

    # Tenant A can read its own project and studies
    get_a_resp = await client.get(f"/api/v1/projects/{proj_a_id}", headers=h_a)
    assert get_a_resp.status_code == 200
    assert get_a_resp.json()["id"] == proj_a_id

    studies_a_resp = await client.get(f"/api/v1/projects/{proj_a_id}/studies", headers=h_a)
    assert studies_a_resp.status_code == 200
    assert studies_a_resp.json()["total"] == 1
    assert studies_a_resp.json()["studies"][0]["id"] == study_a_data["id"]

    # 2. Tenant B creates Project B and runs a study
    create_b_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Beta 33kV Distribution Feeder", "description": "Industrial park"},
        headers=h_b,
    )
    assert create_b_resp.status_code == 201, f"Failed to create Project B: {create_b_resp.text}"
    proj_b_data = create_b_resp.json()
    proj_b_id = proj_b_data["id"]
    assert proj_b_data["tenant_id"] == "tenant_beta_456"

    study_b_resp = await client.post(
        f"/api/v1/projects/{proj_b_id}/studies",
        json={"study_type": "short_circuit", "config": {"fault_type": "3phase"}},
        headers=h_b,
    )
    assert study_b_resp.status_code == 201
    assert study_b_resp.json()["tenant_id"] == "tenant_beta_456"

    # 3. Cross-Tenant IDOR Rejection: User B attempts to access Tenant A's resources over HTTP
    idor_read = await client.get(f"/api/v1/projects/{proj_a_id}", headers=h_b)
    assert idor_read.status_code == 404, "Cross-tenant project read must return 404 (IDOR prevention)"

    # Admin B (admin role in Tenant B) also CANNOT access Tenant A's project
    idor_admin_read = await client.get(f"/api/v1/projects/{proj_a_id}", headers=h_admin_b)
    assert idor_admin_read.status_code == 404, "Cross-tenant project read by external admin must return 404"

    # User B attempts to update Tenant A's project
    idor_update = await client.put(
        f"/api/v1/projects/{proj_a_id}",
        json={"name": "Compromised Substation"},
        headers=h_b,
    )
    assert idor_update.status_code == 404, "Cross-tenant project update must return 404"

    # User B attempts to delete Tenant A's project
    idor_delete = await client.delete(f"/api/v1/projects/{proj_a_id}", headers=h_b)
    assert idor_delete.status_code == 404, "Cross-tenant project deletion must return 404"

    # User B attempts to run a study on Tenant A's project
    idor_run = await client.post(
        f"/api/v1/projects/{proj_a_id}/studies",
        json={"study_type": "short_circuit", "config": {}},
        headers=h_b,
    )
    assert idor_run.status_code == 404, "Cross-tenant study run must return 404"

    # User B attempts to list Tenant A's studies
    idor_list_studies = await client.get(f"/api/v1/projects/{proj_a_id}/studies", headers=h_b)
    assert idor_list_studies.status_code == 404, "Cross-tenant study list must return 404"

    # 4. Listing projects: User B sees ONLY Project B
    list_b_resp = await client.get("/api/v1/projects", headers=h_b)
    assert list_b_resp.status_code == 200
    b_projects = list_b_resp.json()["projects"]
    assert len(b_projects) == 1
    assert b_projects[0]["id"] == proj_b_id
    assert all(p["id"] != proj_a_id for p in b_projects), "Tenant A's project leaked in Tenant B's listing!"

    # Listing projects: User A sees ONLY Project A
    list_a_resp = await client.get("/api/v1/projects", headers=h_a)
    assert list_a_resp.status_code == 200
    a_projects = list_a_resp.json()["projects"]
    assert len(a_projects) == 1
    assert a_projects[0]["id"] == proj_a_id
    assert all(p["id"] != proj_b_id for p in a_projects), "Tenant B's project leaked in Tenant A's listing!"


@pytest.mark.asyncio
async def test_client_supplied_parameters_cannot_override_server_tenant_id_http_boundary(http_tenant_harness):
    client: httpx.AsyncClient = http_tenant_harness["client"]
    h_a = dict(http_tenant_harness["headers_a"])
    # Client injects malicious tenant override headers
    h_a["X-Tenant-ID"] = "tenant_beta_injected"
    h_a["tenant_id"] = "tenant_beta_injected"

    # Client also injects tenant_id and unauthorized fields in body
    forged_body = {
        "name": "Tamper Test Substation",
        "description": "Attempting tenant injection",
        "tenant_id": "tenant_beta_injected",
        "user_id": "root_attacker",
        "role": "admin",
    }

    resp = await client.post("/api/v1/projects", json=forged_body, headers=h_a)
    assert resp.status_code == 201
    created_proj = resp.json()

    # The server MUST strictly enforce the authenticated user's tenant_id and ignore client forgery
    assert created_proj["tenant_id"] == "tenant_alpha_123"
    assert created_proj["tenant_id"] != "tenant_beta_injected"

    # Defense in depth: Verify lightweight study runner parameter isolation
    user_a = CurrentUser(
        user_id="user_a_001",
        username="engineer_alpha",
        email="eng@alpha.com",
        role="engineer",
        tenant_id="tenant_alpha_123",
        is_active=True,
    )

    from services.execution_orchestrator import (
        ExecutionOrchestrator,
        get_execution_orchestrator,
    )
    orch = get_execution_orchestrator()
    orig_has_instance_exec = "execute" in orch.__dict__
    orig_instance_exec = orch.__dict__.get("execute")
    orig_execute = ExecutionOrchestrator.execute
    recorded_req = None

    async def spy_execute(self, req):
        nonlocal recorded_req
        recorded_req = req
        return await orig_execute(self, req)

    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(ExecutionOrchestrator, "execute", spy_execute)
            orch.__dict__.pop("execute", None)

            run_study_lightweight(
                study_type="load_flow",
                system={"base_mva": 100.0, "buses": []},
                parameters={"tenant_id": "tenant_beta_injected", "user_id": "root_attacker", "role": "admin"},
                user=user_a,
            )
    finally:
        if orig_has_instance_exec:
            orch.__dict__["execute"] = orig_instance_exec
        else:
            orch.__dict__.pop("execute", None)

    assert recorded_req is not None
    assert recorded_req.tenant_id == "tenant_alpha_123"
    assert recorded_req.user_id == "user_a_001"
    assert recorded_req.user_role == "engineer"
    assert recorded_req.tenant_id != "tenant_beta_injected"


def test_api_key_service_principals_isolated_tenants(caplog):
    """Verify that service principals with distinct API keys map to distinct isolated tenants.

    Note on Product Design:
    The platform does NOT store raw API keys in the database. Instead, it deterministically
    derives tenant identity using SHA-256 (f'service_tenant_{hashlib.sha256(key)[:8]}').
    This test verifies that:
    1. Different API keys derive different, isolated tenant IDs.
    2. Raw API keys never appear in derived tenant IDs or user IDs.
    3. Raw API keys are never leaked to application logs.
    4. Singleton orchestrator overrides are restored cleanly even on exception.
    """
    key_cust_1 = "etap_service_key_customer_1_live_abcdef1234567890"
    key_cust_2 = "etap_service_key_customer_2_live_9876543210fedcba"

    recorded_tenants = []
    recorded_users = []

    from services.execution_orchestrator import ExecutionOrchestrator, get_execution_orchestrator

    orch = get_execution_orchestrator()
    orig_has_instance_exec = "execute" in orch.__dict__
    orig_instance_exec = orch.__dict__.get("execute")
    orig_execute = ExecutionOrchestrator.execute

    async def spy_execute(self, req):
        recorded_tenants.append(req.tenant_id)
        recorded_users.append(req.user_id)
        return await orig_execute(self, req)

    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(ExecutionOrchestrator, "execute", spy_execute)
            orch.__dict__.pop("execute", None)

            run_study_lightweight("load_flow", {"base_mva": 100}, {}, api_key=key_cust_1)
            run_study_lightweight("load_flow", {"base_mva": 100}, {}, api_key=key_cust_2)
    finally:
        if orig_has_instance_exec:
            orch.__dict__["execute"] = orig_instance_exec
        else:
            orch.__dict__.pop("execute", None)

    assert len(recorded_tenants) == 2
    tenant_1, tenant_2 = recorded_tenants
    assert tenant_1.startswith("service_tenant_")
    assert tenant_2.startswith("service_tenant_")
    assert tenant_1 != tenant_2, f"Service principals with different API keys must NOT share tenant: {tenant_1} vs {tenant_2}"

    # Verify raw API keys are hashed and not stored in plaintext
    assert key_cust_1 not in tenant_1
    assert key_cust_2 not in tenant_2
    assert key_cust_1 not in recorded_users[0]
    assert key_cust_2 not in recorded_users[1]

    # Verify raw keys never appear in log records
    for record in caplog.records:
        msg = record.getMessage()
        assert key_cust_1 not in msg, "Raw synthetic key 1 leaked to logs!"
        assert key_cust_2 not in msg, "Raw synthetic key 2 leaked to logs!"


def test_singleton_orchestrator_clean_after_tests():
    """Verify that singleton execution orchestrator has no lingering monkeypatched method."""
    from services.execution_orchestrator import get_execution_orchestrator

    orch = get_execution_orchestrator()
    assert "execute" not in orch.__dict__, "Lingering 'execute' instance override found on singleton!"
