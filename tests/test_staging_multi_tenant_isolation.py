"""
tests/test_staging_multi_tenant_isolation.py

Real integration test suite verifying multi-tenant isolation across:
1. Two distinct staging tenants and users (Tenant Alpha vs Tenant Beta).
2. Project and study persistence and retrieval in api/projects.py.
3. IDOR rejection on cross-tenant read, update, delete, and study execution (HTTP 404).
4. Inability of client-supplied metadata or parameters to override server-side tenant identity.
5. Service-principal API key isolation ensuring separate tenants per key.
"""

from __future__ import annotations

import uuid
import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.database import Base
from api.dependencies import CurrentUser, PaginationParams
from api.projects import (
    Project,
    ProjectCreateRequest,
    ProjectUpdateRequest,
    StudyResult,
    StudyRunRequest,
    StudyType,
    create_project,
    delete_project,
    get_project,
    list_project_studies,
    list_projects,
    run_project_study,
    update_project,
)
from api.shared_handlers import run_study_lightweight
from api.tenants import Tenant


@pytest.fixture
async def isolated_db_session():
    """Create a completely isolated in-memory SQLite database session for tenant testing."""
    engine = create_async_engine(
        f"sqlite+aiosqlite:///:memory:?cache=shared_{uuid.uuid4().hex}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_maker() as session:
        # Seed Tenant A and Tenant B
        t_a = Tenant(id="tenant_alpha_123", name="Tenant Alpha", slug="tenant-alpha", is_active=True)
        t_b = Tenant(id="tenant_beta_456", name="Tenant Beta", slug="tenant-beta", is_active=True)
        session.add_all([t_a, t_b])
        await session.commit()
        yield session

    await engine.dispose()


@pytest.mark.asyncio
async def test_two_tenant_isolation_and_cross_tenant_rejection(isolated_db_session: AsyncSession):
    session = isolated_db_session

    user_a = CurrentUser(
        user_id="user_a_001",
        username="engineer_alpha",
        email="eng@alpha.com",
        role="engineer",
        tenant_id="tenant_alpha_123",
        is_active=True,
    )

    user_b = CurrentUser(
        user_id="user_b_002",
        username="engineer_beta",
        email="eng@beta.com",
        role="engineer",
        tenant_id="tenant_beta_456",
        is_active=True,
    )

    admin_b = CurrentUser(
        user_id="admin_b_003",
        username="admin_beta",
        email="admin@beta.com",
        role="admin",
        tenant_id="tenant_beta_456",
        is_active=True,
    )

    # 1. Tenant A creates Project A and runs a study
    req_a = ProjectCreateRequest(name="Alpha 132kV Substation", description="Main grid connection")
    proj_a_resp = await create_project(body=req_a, db=session, user=user_a)
    proj_a_id = proj_a_resp.id
    assert proj_a_resp.tenant_id == "tenant_alpha_123"

    study_a_req = StudyRunRequest(study_type=StudyType.LOAD_FLOW, config={"tolerance": 0.001})
    study_a_resp = await run_project_study(project_id=proj_a_id, body=study_a_req, db=session, user=user_a)
    assert study_a_resp.tenant_id == "tenant_alpha_123"
    assert study_a_resp.project_id == proj_a_id

    # Tenant A can read its own project and studies
    fetched_a = await get_project(project_id=proj_a_id, db=session, user=user_a)
    assert fetched_a.id == proj_a_id

    studies_a_list = await list_project_studies(
        project_id=proj_a_id,
        db=session,
        user=user_a,
        pagination=PaginationParams(page=1, page_size=10),
    )
    assert studies_a_list.total == 1
    assert studies_a_list.studies[0].id == study_a_resp.id

    # 2. Tenant B creates Project B and runs a study
    req_b = ProjectCreateRequest(name="Beta 33kV Distribution Feeder", description="Industrial park")
    proj_b_resp = await create_project(body=req_b, db=session, user=user_b)
    proj_b_id = proj_b_resp.id
    assert proj_b_resp.tenant_id == "tenant_beta_456"

    study_b_req = StudyRunRequest(study_type=StudyType.SHORT_CIRCUIT, config={"fault_type": "3phase"})
    study_b_resp = await run_project_study(project_id=proj_b_id, body=study_b_req, db=session, user=user_b)
    assert study_b_resp.tenant_id == "tenant_beta_456"

    # 3. Cross-Tenant IDOR Rejection: User B attempts to access Tenant A's resources
    with pytest.raises(HTTPException) as exc_info:
        await get_project(project_id=proj_a_id, db=session, user=user_b)
    assert exc_info.value.status_code == 404, "Cross-tenant project read must return 404 (IDOR prevention)"

    # Admin B (admin role in Tenant B) also CANNOT access Tenant A's project
    with pytest.raises(HTTPException) as exc_info:
        await get_project(project_id=proj_a_id, db=session, user=admin_b)
    assert exc_info.value.status_code == 404, "Cross-tenant project read by external admin must return 404"

    # User B attempts to update Tenant A's project
    with pytest.raises(HTTPException) as exc_info:
        await update_project(
            project_id=proj_a_id,
            body=ProjectUpdateRequest(name="Compromised Substation"),
            db=session,
            user=user_b,
        )
    assert exc_info.value.status_code == 404, "Cross-tenant project update must return 404"

    # User B attempts to delete Tenant A's project
    with pytest.raises(HTTPException) as exc_info:
        await delete_project(project_id=proj_a_id, db=session, user=user_b)
    assert exc_info.value.status_code == 404, "Cross-tenant project deletion must return 404"

    # User B attempts to run a study on Tenant A's project
    with pytest.raises(HTTPException) as exc_info:
        await run_project_study(project_id=proj_a_id, body=study_b_req, db=session, user=user_b)
    assert exc_info.value.status_code == 404, "Cross-tenant study run must return 404"

    # User B attempts to list Tenant A's studies
    with pytest.raises(HTTPException) as exc_info:
        await list_project_studies(
            project_id=proj_a_id,
            db=session,
            user=user_b,
            pagination=PaginationParams(page=1, page_size=10),
        )
    assert exc_info.value.status_code == 404, "Cross-tenant study list must return 404"

    # 4. Listing projects: User B sees ONLY Project B
    list_resp_b = await list_projects(
        pagination=PaginationParams(page=1, page_size=10),
        db=session,
        user=user_b,
    )
    assert list_resp_b.total == 1
    assert list_resp_b.projects[0].id == proj_b_id
    assert all(p.id != proj_a_id for p in list_resp_b.projects), "Tenant A's project leaked in Tenant B's listing!"


def test_client_supplied_parameters_cannot_override_server_tenant_id():
    user_a = CurrentUser(
        user_id="user_a_001",
        username="engineer_alpha",
        email="eng@alpha.com",
        role="engineer",
        tenant_id="tenant_alpha_123",
        is_active=True,
    )

    # Client attempts to pass a malicious tenant override in parameters and system payload
    forged_parameters = {
        "tenant_id": "tenant_beta_injected",
        "user_id": "root_attacker",
        "role": "admin",
    }
    mock_system = {"base_mva": 100.0, "buses": []}

    with pytest.MonkeyPatch.context() as mp:
        recorded_req = None

        class MockOrchestrator:
            async def execute(self, req):
                nonlocal recorded_req
                recorded_req = req
                from services.execution_orchestrator import CanonicalExecutionResult
                return CanonicalExecutionResult(
                    task_id="t1",
                    capability_id="load_flow",
                    status="completed",
                    success=True,
                    data={"converged": True},
                )

        mp.setattr("services.execution_orchestrator.get_execution_orchestrator", lambda: MockOrchestrator())

        res = run_study_lightweight(
            study_type="load_flow",
            system=mock_system,
            parameters=forged_parameters,
            user=user_a,
        )

        assert recorded_req is not None
        # Must strictly preserve trusted server identity and reject client forgery
        assert recorded_req.tenant_id == "tenant_alpha_123"
        assert recorded_req.user_id == "user_a_001"
        assert recorded_req.user_role == "engineer"
        assert recorded_req.tenant_id != "tenant_beta_injected"


def test_api_key_service_principals_isolated_tenants():
    # Two distinct API keys for separate external integrations
    key_cust_1 = "etap_service_key_customer_1_live_abcdef1234567890"
    key_cust_2 = "etap_service_key_customer_2_live_9876543210fedcba"

    recorded_tenants = []

    with pytest.MonkeyPatch.context() as mp:
        class MockOrchestrator:
            async def execute(self, req):
                recorded_tenants.append(req.tenant_id)
                from services.execution_orchestrator import CanonicalExecutionResult
                return CanonicalExecutionResult(
                    task_id="t",
                    capability_id="load_flow",
                    status="completed",
                    success=True,
                    data={},
                )

        mp.setattr("services.execution_orchestrator.get_execution_orchestrator", lambda: MockOrchestrator())

        run_study_lightweight("load_flow", {"base_mva": 100}, {}, api_key=key_cust_1)
        run_study_lightweight("load_flow", {"base_mva": 100}, {}, api_key=key_cust_2)

    assert len(recorded_tenants) == 2
    tenant_1, tenant_2 = recorded_tenants
    assert tenant_1.startswith("service_tenant_")
    assert tenant_2.startswith("service_tenant_")
    assert tenant_1 != tenant_2, f"Service principals with different API keys must NOT share tenant: {tenant_1} vs {tenant_2}"
