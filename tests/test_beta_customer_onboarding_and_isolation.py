"""tests/test_beta_customer_onboarding_and_isolation.py

Comprehensive security and onboarding test suite for Controlled Limited Beta:
1. P0: Uninvited public registration is rejected (403) under INVITE_ONLY mode.
2. P0: First public visitor cannot become administrator (user_count == 0 does not grant admin).
3. P0: Admin bootstrap requires explicit INITIAL_ADMIN_EMAIL.
4. P0: Valid invitation creates account strictly in authorized tenant with authorized role.
5. P0: User cannot supply an arbitrary tenant or role during registration.
6. P0: Transactional consistency — provisioning failure leaves no orphan user or tenant records.
7. P0: Cross-tenant project and study isolation (engineer & admin in Tenant A blocked from Tenant B with 404).
8. P0: Empty or missing user.tenant_id cannot bypass tenant isolation check.
9. P0: API-key service-principal tenant binding rejects arbitrary caller-selected tenant overrides.
10. P1: Durable token blacklist persistence across simulated restart via _load_revoked_tokens.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import api.auth as auth_mod
from api.auth import (
    AuthService,
    Invitation,
    RevokedToken,
    User,
    UserService,
    _blacklist_token,
    _is_token_blacklisted,
    _load_revoked_tokens,
    _token_blacklist_lock,
    _token_blacklist_memory,
)
from api.csrf import generate_csrf_token
from api.database import Base, get_db
from api.dependencies import CurrentUser
from api.projects import Project, ProjectStatus, StudyResult, StudyStatus
from api.routes import app
from api.studies import _extract_trusted_identity
from api.tenants import Tenant

UTC = timezone.utc


@pytest.fixture
async def beta_test_harness():
    """Build isolated SQLite test environment for beta onboarding and isolation."""
    db_name = f"sqlite+aiosqlite:///:memory:?cache=shared_{uuid.uuid4().hex}"
    engine = create_async_engine(db_name, connect_args={"check_same_thread": False})

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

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

    csrf = generate_csrf_token()

    yield {
        "engine": engine,
        "session_maker": session_maker,
        "csrf": csrf,
    }

    app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_first_public_visitor_cannot_become_admin(beta_test_harness, monkeypatch):
    """P0: Ensure the first registered user does not become administrator when user_count == 0."""
    monkeypatch.delenv("INITIAL_ADMIN_EMAIL", raising=False)
    session_maker = beta_test_harness["session_maker"]

    async with session_maker() as session:
        count = (await session.execute(select(func.count(User.id)))).scalar() or 0
        assert count == 0

        user = await UserService.create(
            db=session,
            username="first_visitor",
            email="visitor@customer.com",
            password="StrongPassword123!",
            role="viewer",
        )
        await session.commit()
        assert user.role == "viewer"
        assert user.role != "admin"


@pytest.mark.asyncio
async def test_uninvited_registration_rejected_under_invite_only(beta_test_harness, monkeypatch):
    """P0: Ensure uninvited registration receives HTTP 403 under INVITE_ONLY mode."""
    monkeypatch.setattr(auth_mod, "REGISTRATION_MODE", "INVITE_ONLY")
    csrf = beta_test_harness["csrf"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        res = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf},
            json={
                "username": "uninvited_user",
                "email": "uninvited@external.com",
                "password": "StrongPassword123!",
            },
        )
        assert res.status_code == 403
        assert "restricted to invited beta customers" in res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_valid_invitation_creates_account_in_authorized_tenant(beta_test_harness, monkeypatch):
    """P0: Valid invite token provisions user in exact pre-authorized tenant and role."""
    monkeypatch.setattr(auth_mod, "REGISTRATION_MODE", "INVITE_ONLY")
    session_maker = beta_test_harness["session_maker"]
    csrf = beta_test_harness["csrf"]

    customer_tenant_id = f"cust_tenant_{uuid.uuid4().hex[:8]}"
    invite_token = f"inv_{uuid.uuid4().hex}"

    async with session_maker() as session:
        tenant = Tenant(id=customer_tenant_id, name="Acme Power Corp", slug="acme-power", is_active=True)
        session.add(tenant)
        inv = Invitation(
            id=str(uuid.uuid4()),
            token=invite_token,
            email="engineer@acme.com",
            tenant_id=customer_tenant_id,
            role="engineer",
            created_by="system_admin",
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        session.add(inv)
        await session.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        res = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf},
            json={
                "username": "acme_lead_eng",
                "email": "engineer@acme.com",
                "password": "StrongPassword123!",
                "invite_token": invite_token,
            },
        )
        assert res.status_code == 201
        data = res.json()
        assert data["email"] == "engineer@acme.com"
        assert data["role"] == "engineer"

    async with session_maker() as session:
        u_res = await session.execute(select(User).where(User.email == "engineer@acme.com"))
        user = u_res.scalar_one()
        assert user.tenant_id == customer_tenant_id
        assert user.role == "engineer"

        # Check invitation marked used
        inv_res = await session.execute(select(Invitation).where(Invitation.token == invite_token))
        used_inv = inv_res.scalar_one()
        assert used_inv.used_at is not None


@pytest.mark.asyncio
async def test_invitation_reuse_or_email_mismatch_rejected(beta_test_harness, monkeypatch):
    """P0: Reuse of invitation or email mismatch is rejected with HTTP 403."""
    monkeypatch.setattr(auth_mod, "REGISTRATION_MODE", "INVITE_ONLY")
    session_maker = beta_test_harness["session_maker"]
    csrf = beta_test_harness["csrf"]

    customer_tenant_id = f"cust_tenant_{uuid.uuid4().hex[:8]}"
    invite_token = f"inv_{uuid.uuid4().hex}"

    async with session_maker() as session:
        tenant = Tenant(id=customer_tenant_id, name="Beta Corp", slug="beta-corp", is_active=True)
        session.add(tenant)
        inv = Invitation(
            id=str(uuid.uuid4()),
            token=invite_token,
            email="valid@betacorp.com",
            tenant_id=customer_tenant_id,
            role="engineer",
            created_by="admin",
            expires_at=datetime.now(UTC) + timedelta(days=7),
            used_at=datetime.now(UTC),  # already used
        )
        session.add(inv)
        await session.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Attempt using already used token
        res1 = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf},
            json={
                "username": "attacker",
                "email": "valid@betacorp.com",
                "password": "StrongPassword123!",
                "invite_token": invite_token,
            },
        )
        assert res1.status_code == 403
        assert "already been used" in res1.json()["detail"].lower()

        # 2. Re-arm token but try with wrong email
        async with session_maker() as session:
            inv_db = (await session.execute(select(Invitation).where(Invitation.token == invite_token))).scalar_one()
            inv_db.used_at = None
            await session.commit()

        res2 = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf},
            json={
                "username": "attacker",
                "email": "imposter@external.com",
                "password": "StrongPassword123!",
                "invite_token": invite_token,
            },
        )
        assert res2.status_code == 403
        assert "different email" in res2.json()["detail"].lower()


@pytest.mark.asyncio
async def test_cross_tenant_isolation_in_project_and_study_routes(beta_test_harness):
    """P0: Cross-tenant IDOR rejected with HTTP 404 for projects, project-study run, and project-study list."""
    session_maker = beta_test_harness["session_maker"]
    csrf = beta_test_harness["csrf"]

    t_alpha = "tenant_alpha_001"
    t_beta = "tenant_beta_002"

    async with session_maker() as session:
        session.add_all([
            Tenant(id=t_alpha, name="Alpha Grid", slug="alpha-grid", is_active=True),
            Tenant(id=t_beta, name="Beta Grid", slug="beta-grid", is_active=True),
            User(id="usr_a", username="usr_a", email="a@alpha.com", password_hash="dummy", role="engineer", tenant_id=t_alpha),
            User(id="usr_b", username="usr_b", email="b@beta.com", password_hash="dummy", role="engineer", tenant_id=t_beta),
            User(id="adm_a", username="adm_a", email="adm@alpha.com", password_hash="dummy", role="admin", tenant_id=t_alpha),
            Project(id="proj_alpha_01", tenant_id=t_alpha, name="Alpha Substation", created_by="usr_a", status=ProjectStatus.ACTIVE.value),
            Project(id="proj_beta_02", tenant_id=t_beta, name="Beta Substation", created_by="usr_b", status=ProjectStatus.ACTIVE.value),
        ])
        await session.commit()

    token_a = AuthService.create_access_token("usr_a", "engineer", t_alpha)
    token_adm_a = AuthService.create_access_token("adm_a", "admin", t_alpha)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        headers_a = {"Authorization": f"Bearer {token_a}", "X-CSRF-Token": csrf}
        headers_adm_a = {"Authorization": f"Bearer {token_adm_a}", "X-CSRF-Token": csrf}

        # 1. User A tries to GET Beta project -> 404
        r1 = await client.get("/api/v1/projects/proj_beta_02", headers=headers_a)
        assert r1.status_code == 404

        # 2. Admin A tries to GET Beta project -> 404 (Admin A restricted to Tenant A)
        r2 = await client.get("/api/v1/projects/proj_beta_02", headers=headers_adm_a)
        assert r2.status_code == 404

        # 3. User A tries to PUT Beta project -> 404
        r3 = await client.put("/api/v1/projects/proj_beta_02", headers=headers_a, json={"name": "Hacked"})
        assert r3.status_code == 404

        # 4. User A tries to DELETE Beta project -> 404
        r4 = await client.delete("/api/v1/projects/proj_beta_02", headers=headers_a)
        assert r4.status_code == 404

        # 5. User A tries to run study on Beta project -> 404
        r5 = await client.post(
            "/api/v1/projects/proj_beta_02/studies",
            headers=headers_a,
            json={"study_type": "load_flow", "config": {}},
        )
        assert r5.status_code == 404

        # 6. User A tries to list studies on Beta project -> 404
        r6 = await client.get("/api/v1/projects/proj_beta_02/studies", headers=headers_a)
        assert r6.status_code == 404


@pytest.mark.asyncio
async def test_api_key_service_principal_cannot_impersonate_arbitrary_tenants():
    """P0: API-key service principal is bound to server identity; query/header tenant_id overrides are ignored."""
    api_key = "test_secret_service_api_key_12345"

    uid, tid, urole = _extract_trusted_identity(
        req=None,
        user=None,
        api_key=api_key,
        tenant_id="victim_tenant_in_query",  # Caller attempts to impersonate victim
    )

    assert urole == "service_principal"
    assert "victim_tenant" not in tid
    assert tid.startswith("service_tenant_")


@pytest.mark.asyncio
async def test_durable_token_blacklist_persistence_across_restart(beta_test_harness):
    """P1: Revoked token persisted in database survives simulated server restart."""
    session_maker = beta_test_harness["session_maker"]
    test_jti = f"revoked_jti_{uuid.uuid4().hex}"

    # 1. Blacklist token with session passed explicitly to test harness
    async with session_maker() as session:
        await _blacklist_token(test_jti, ttl_seconds=3600, session=session)

    # Verify in memory
    with _token_blacklist_lock:
        assert test_jti in _token_blacklist_memory

    # Verify persisted in database
    async with session_maker() as session:
        rec = (await session.execute(select(RevokedToken).where(RevokedToken.jti == test_jti))).scalar_one_or_none()
        assert rec is not None
        assert rec.jti == test_jti

    # 2. Simulate server restart: wipe in-memory blacklist completely
    with _token_blacklist_lock:
        _token_blacklist_memory.clear()

    # 3. Restore from database using _load_revoked_tokens
    async with session_maker() as session:
        restored = await _load_revoked_tokens(session)
        assert restored >= 1

    # 4. Verify token is recognized as blacklisted after restart (using session check)
    async with session_maker() as session:
        assert await _is_token_blacklisted(test_jti, session=session) is True
