"""Regression tests for M4-B: user creation RBAC binding and idempotent seeding."""

from __future__ import annotations

import hashlib
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from typing import AsyncGenerator

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.auth import (
    _DEFAULT_TENANT_ID,
    Invitation,
    User,
    UserService,
    _create_access_token,
)
from api.auth import (
    router as auth_router,
)
from api.database import Base, get_db
from api.dependencies import CurrentUser
from api.projects import Project, StudyResult
from api.rbac import Permission, Role, UserRole, require_permission, role_permissions
from api.tenants import Tenant
from scripts.seed_rbac import DEFAULT_ACTIONS, DEFAULT_RESOURCES, ensure_default_rbac

UTC = timezone.utc  # noqa: UP017
TEST_DB_URL = "sqlite+aiosqlite:///:memory:"


@pytest.fixture
async def rbac_engine():
    engine = create_async_engine(TEST_DB_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def rbac_session_factory(rbac_engine):
    return async_sessionmaker(rbac_engine, class_=AsyncSession, expire_on_commit=False)


@pytest.fixture
async def db_session(rbac_session_factory) -> AsyncGenerator[AsyncSession, None]:
    async with rbac_session_factory() as session:
        default_tenant = await session.get(Tenant, _DEFAULT_TENANT_ID)
        if default_tenant is None:
            session.add(
                Tenant(
                    id=_DEFAULT_TENANT_ID,
                    name="Default Organization",
                    slug="default",
                    is_active=True,
                )
            )
            await session.commit()
        yield session


def _build_test_app(session_factory) -> FastAPI:
    app = FastAPI()
    app.include_router(auth_router)

    async def _override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db

    @app.get("/_test/export-create")
    async def _check_export_create(
        user: CurrentUser = Depends(require_permission("export", "create")),
    ):
        return {"ok": True, "user_id": user.user_id, "role": user.role}

    @app.get("/_test/export-delete")
    async def _check_export_delete(
        user: CurrentUser = Depends(require_permission("export", "delete")),
    ):
        return {"ok": True, "user_id": user.user_id, "role": user.role}

    @app.get("/_test/studies-read")
    async def _check_studies_read(
        user: CurrentUser = Depends(require_permission("studies", "read")),
    ):
        return {"ok": True, "user_id": user.user_id, "role": user.role}

    return app


@pytest.mark.asyncio
async def test_invited_engineer_gets_user_role_row(
    db_session: AsyncSession,
    rbac_session_factory,
    monkeypatch,
) -> None:
    """Registering via an engineer invitation binds a matching UserRole row."""
    monkeypatch.setenv("INVITE_ONLY", "true")
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "false")
    monkeypatch.setenv("RESEND_WELCOME_EMAIL_ENABLED", "false")

    raw_token = f"inv-{uuid.uuid4().hex}"
    token_digest = hashlib.sha256(raw_token.encode()).hexdigest()
    email = "eng.invited@example.com"
    db_session.add(
        Invitation(
            id=str(uuid.uuid4()),
            tenant_id=_DEFAULT_TENANT_ID,
            email=email,
            role="engineer",
            token_hash=token_digest,
            created_by="test-admin",
            expires_at=datetime.now(UTC) + timedelta(hours=2),
        )
    )
    await db_session.commit()

    app = _build_test_app(rbac_session_factory)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/auth/register",
            json={
                "username": "eng_invited_1",
                "email": email,
                "password": "StrongEngineerPass2026!",
                "invite_token": raw_token,
            },
        )
    assert resp.status_code == 201, resp.text
    assert resp.json()["role"] == "engineer"

    user_res = await db_session.execute(select(User).where(User.email == email))
    user = user_res.scalar_one()

    role_res = await db_session.execute(select(Role).where(Role.name == "engineer"))
    engineer_role = role_res.scalar_one()

    ur_res = await db_session.execute(
        select(UserRole).where(
            UserRole.user_id == user.id,
            UserRole.role_id == engineer_role.id,
        )
    )
    user_role = ur_res.scalar_one()
    assert user_role.tenant_id == user.tenant_id


@pytest.mark.asyncio
async def test_invited_engineer_passes_export_create_gate(
    db_session: AsyncSession,
    rbac_session_factory,
    monkeypatch,
) -> None:
    """Invited engineer passes require_permission('export', 'create') and real PDF export."""
    monkeypatch.setenv("RESEND_WELCOME_EMAIL_ENABLED", "false")

    user = await UserService.create(
        db=db_session,
        username="eng_export_1",
        email="eng.export@example.com",
        password="StrongEngineerPass2026!",
        tenant_id=_DEFAULT_TENANT_ID,
        role="engineer",
    )
    project = Project(
        id=str(uuid.uuid4()),
        tenant_id=_DEFAULT_TENANT_ID,
        created_by=user.id,
        name="Golden Export Project",
        description="RBAC export test",
    )
    db_session.add(project)
    db_session.add(
        StudyResult(
            id=str(uuid.uuid4()),
            tenant_id=_DEFAULT_TENANT_ID,
            project_id=project.id,
            study_type="load_flow",
            status="completed",
            config={"study_type": "load_flow"},
            results={"converged": True, "buses": []},
            created_by=user.id,
            completed_at=datetime.now(UTC),
        )
    )
    await db_session.commit()

    token = _create_access_token(user.id, "engineer", _DEFAULT_TENANT_ID)
    headers = {"Authorization": f"Bearer {token}"}

    from api.export import router as export_router

    app = _build_test_app(rbac_session_factory)
    app.include_router(export_router)
    monkeypatch.setattr("api.export.is_feature_enabled", lambda flag, default=False: flag == "data_export")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        gate_ok = await client.get("/_test/export-create", headers=headers)
        assert gate_ok.status_code == 200, gate_ok.text

        gate_denied = await client.get("/_test/export-delete", headers=headers)
        assert gate_denied.status_code == 403, gate_denied.text

        pdf_resp = await client.post(f"/api/v1/export/{project.id}/pdf", headers=headers)
        assert pdf_resp.status_code == 200, pdf_resp.text
        assert pdf_resp.content.startswith(b"%PDF")


@pytest.mark.asyncio
async def test_public_viewer_gets_user_role_row_viewer_perms(
    db_session: AsyncSession,
    rbac_session_factory,
    monkeypatch,
) -> None:
    """Public registration (viewer) binds viewer UserRole with read-only permissions."""
    monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "false")
    monkeypatch.setenv("RESEND_WELCOME_EMAIL_ENABLED", "false")

    app = _build_test_app(rbac_session_factory)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "username": "public_viewer_1",
                "email": "viewer.public@example.com",
                "password": "StrongViewerPass2026!",
            },
        )
        assert reg_resp.status_code == 201, reg_resp.text
        assert reg_resp.json()["role"] == "viewer"

    user_res = await db_session.execute(
        select(User).where(User.email == "viewer.public@example.com")
    )
    viewer = user_res.scalar_one()

    role_res = await db_session.execute(select(Role).where(Role.name == "viewer"))
    viewer_role = role_res.scalar_one()

    ur_res = await db_session.execute(
        select(UserRole).where(
            UserRole.user_id == viewer.id,
            UserRole.role_id == viewer_role.id,
        )
    )
    assert ur_res.scalar_one_or_none() is not None

    token = _create_access_token(viewer.id, "viewer", _DEFAULT_TENANT_ID)
    headers = {"Authorization": f"Bearer {token}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        read_resp = await client.get("/_test/studies-read", headers=headers)
        assert read_resp.status_code == 200, read_resp.text

        export_resp = await client.get("/_test/export-create", headers=headers)
        assert export_resp.status_code == 403
        assert "export:create" in export_resp.json()["detail"]


@pytest.mark.asyncio
async def test_seed_rbac_idempotent_no_duplicates(rbac_session_factory) -> None:
    """Running ensure_default_rbac twice creates no duplicate roles, permissions, or links."""
    async with rbac_session_factory() as s1:
        async with s1.begin():
            await ensure_default_rbac(s1)

    async with rbac_session_factory() as s_count_1:
        roles_1 = await s_count_1.scalar(select(func.count()).select_from(Role))
        perms_1 = await s_count_1.scalar(select(func.count()).select_from(Permission))
        links_1 = await s_count_1.scalar(select(func.count()).select_from(role_permissions))

    async with rbac_session_factory() as s2:
        async with s2.begin():
            await ensure_default_rbac(s2)

    async with rbac_session_factory() as s_count_2:
        roles_2 = await s_count_2.scalar(select(func.count()).select_from(Role))
        perms_2 = await s_count_2.scalar(select(func.count()).select_from(Permission))
        links_2 = await s_count_2.scalar(select(func.count()).select_from(role_permissions))

    expected_perms = len(DEFAULT_RESOURCES) * len(DEFAULT_ACTIONS)
    assert roles_1 == roles_2 == 4
    assert perms_1 == perms_2 == expected_perms
    assert links_1 == links_2 > 0
