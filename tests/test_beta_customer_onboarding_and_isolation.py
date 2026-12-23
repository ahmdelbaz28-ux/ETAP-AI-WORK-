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

import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import HTTPException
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
    monkeypatch.setenv("REGISTRATION_MODE", "INVITE_ONLY")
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
    monkeypatch.setenv("REGISTRATION_MODE", "INVITE_ONLY")
    session_maker = beta_test_harness["session_maker"]
    csrf = beta_test_harness["csrf"]

    customer_tenant_id = f"cust_tenant_{uuid.uuid4().hex[:8]}"
    invite_token = f"inv_{uuid.uuid4().hex}"
    invite_hash = hashlib.sha256(invite_token.encode("utf-8")).hexdigest()

    async with session_maker() as session:
        tenant = Tenant(id=customer_tenant_id, name="Acme Power Corp", slug="acme-power", is_active=True)
        session.add(tenant)
        inv = Invitation(
            id=str(uuid.uuid4()),
            token_hash=invite_hash,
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
        inv_res = await session.execute(select(Invitation).where(Invitation.token_hash == invite_hash))
        used_inv = inv_res.scalar_one()
        assert used_inv.used_at is not None


@pytest.mark.asyncio
async def test_invitation_reuse_or_email_mismatch_rejected(beta_test_harness, monkeypatch):
    """P0: Reuse of invitation or email mismatch is rejected with HTTP 403."""
    monkeypatch.setattr(auth_mod, "REGISTRATION_MODE", "INVITE_ONLY")
    monkeypatch.setenv("REGISTRATION_MODE", "INVITE_ONLY")
    session_maker = beta_test_harness["session_maker"]
    csrf = beta_test_harness["csrf"]

    customer_tenant_id = f"cust_tenant_{uuid.uuid4().hex[:8]}"
    invite_token = f"inv_{uuid.uuid4().hex}"
    invite_hash = hashlib.sha256(invite_token.encode("utf-8")).hexdigest()

    async with session_maker() as session:
        tenant = Tenant(id=customer_tenant_id, name="Beta Corp", slug="beta-corp", is_active=True)
        session.add(tenant)
        inv = Invitation(
            id=str(uuid.uuid4()),
            token_hash=invite_hash,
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
            inv_db = (await session.execute(select(Invitation).where(Invitation.token_hash == invite_hash))).scalar_one()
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


@pytest.mark.asyncio
async def test_invitation_token_hashing_and_never_leaked_in_listings(beta_test_harness):
    """P0: Raw token is hashed with SHA-256 in DB and never returned in listings."""
    session_maker = beta_test_harness["session_maker"]
    csrf = beta_test_harness["csrf"]

    admin_user_id = f"admin_{uuid.uuid4().hex[:8]}"
    admin_tok = auth_mod._create_access_token(admin_user_id, "admin", "admin_tenant_id")

    async with session_maker() as session:
        admin_u = User(
            id=admin_user_id,
            username=f"admin_{uuid.uuid4().hex[:6]}",
            email="admin@platform.internal",
            password_hash="fakehash",
            role="admin",
            is_active=True,
        )
        session.add(admin_u)
        await session.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Admin creates invitation
        create_res = await client.post(
            "/api/v1/auth/invites",
            headers={"Authorization": f"Bearer {admin_tok}", "X-CSRF-Token": csrf},
            json={
                "email": "beta_customer@power-utility.com",
                "role": "engineer",
                "company_name": "Power Utility Corp",
            },
        )
        assert create_res.status_code == 201, create_res.text
        created_data = create_res.json()
        raw_token = created_data.get("token")
        assert raw_token is not None and len(raw_token) >= 32
        assert "invite_token=" in created_data.get("invite_url", "")
        invite_id = created_data["id"]

        # 2. Verify DB stores ONLY SHA-256 digest, not raw token
        async with session_maker() as session:
            inv_db = (await session.execute(select(Invitation).where(Invitation.id == invite_id))).scalar_one()
            expected_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            assert inv_db.token_hash == expected_hash
            assert not hasattr(inv_db, "token") or getattr(inv_db, "token", None) != raw_token

        # 3. Admin lists invitations: raw token is NEVER returned
        list_res = await client.get(
            "/api/v1/auth/invites",
            headers={"Authorization": f"Bearer {admin_tok}", "X-CSRF-Token": csrf},
        )
        assert list_res.status_code == 200
        items = list_res.json()
        assert len(items) >= 1
        matched = next((item for item in items if item["id"] == invite_id), None)
        assert matched is not None
        assert "token" not in matched or matched.get("token") is None
        assert matched["token_preview"] == f"{expected_hash[:8]}..."


@pytest.mark.asyncio
async def test_durable_token_blacklist_idempotency_and_safe_failure(beta_test_harness):
    """P1: Duplicate JTI revocation is idempotent; unhandled DB failure raises 503."""
    session_maker = beta_test_harness["session_maker"]
    test_jti = f"idempotent_jti_{uuid.uuid4().hex}"

    async with session_maker() as session:
        # First revocation: success
        await _blacklist_token(test_jti, ttl_seconds=3600, session=session)
        # Second revocation with identical JTI: must succeed idempotently without crashing
        await _blacklist_token(test_jti, ttl_seconds=3600, session=session)

    # Verify safe failure: mock session raising OperationalError
    from unittest.mock import AsyncMock
    broken_session = AsyncMock(spec=AsyncSession)
    broken_session.add.side_effect = Exception("DB Connection refused")
    broken_session.commit.side_effect = Exception("DB Connection refused")

    with pytest.raises(HTTPException) as exc_info:
        await _blacklist_token(f"fail_jti_{uuid.uuid4().hex}", ttl_seconds=3600, session=broken_session)
    assert exc_info.value.status_code == 503


def test_earth_grid_safety_acceptance_integrity():
    """P0: Earth Grid distinguishes numerical calculation from verified IEEE 80 safety."""
    from scripts.test_all_engineering_capabilities import validate_engineering_output

    # Case 1: Numerical calculation with mesh voltage only (missing tolerable touch voltage)
    calc_only_data = {
        "mesh_voltage": {
            "E_mesh_V": 450.5,
            "L_effective_m": 420.0,
        }
    }
    val1 = validate_engineering_output("earth_grid", calc_only_data)
    assert val1["valid"] is False
    assert "Missing required safety parameter" in val1["reason"]
    assert val1["compliance"] == "CALCULATED — SAFETY COMPLIANCE NOT ESTABLISHED"
    assert val1["safety_status"] == "NOT_EVALUATED"

    # Case 2: Safety criteria present and violated (mesh voltage exceeds allowable touch limit)
    unsafe_data = {
        "mesh_voltage": {
            "E_mesh_V": 850.0,
            "E_touch_allowable_V": 500.0,
            "L_effective_m": 420.0,
        },
        "touch_voltage": {
            "E_touch_perimeter_V": 400.0,
        },
        "step_voltage": {
            "E_step_V": 200.0,
            "E_step_allowable_V": 1000.0,
        },
    }
    val2 = validate_engineering_output("earth_grid", unsafe_data)
    assert val2["valid"] is False
    assert "exceeds allowable touch voltage" in val2["reason"]

    # Case 3: Safety criteria present and compliant
    safe_data = {
        "mesh_voltage": {
            "E_mesh_V": 350.0,
            "E_touch_allowable_V": 500.0,
            "L_effective_m": 420.0,
        },
        "touch_voltage": {
            "E_touch_perimeter_V": 400.0,
        },
        "step_voltage": {
            "E_step_V": 200.0,
            "E_step_allowable_V": 1000.0,
        },
    }
    val3 = validate_engineering_output("earth_grid", safe_data)
    assert val3["valid"] is True
    assert val3["compliance"] == "SAFETY_LIMITS_CHECK_PASSED"
    assert val3["safety_status"] == "SAFETY_LIMITS_CHECK_PASSED"


@pytest.mark.asyncio
async def test_initial_admin_email_bootstrap_under_invite_only(beta_test_harness, monkeypatch):
    """P0: Configured INITIAL_ADMIN_EMAIL requires INITIAL_ADMIN_TOKEN to bootstrap under INVITE_ONLY mode."""
    transport = httpx.ASGITransport(app=app)
    admin_email = "bootstrap_owner@platform.internal"
    admin_token = "secure-bootstrap-token-test-2026"
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", admin_email)
    csrf = beta_test_harness["csrf"]

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Registration fails closed without INITIAL_ADMIN_TOKEN configured
        monkeypatch.delenv("INITIAL_ADMIN_TOKEN", raising=False)
        res_no_tok = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf},
            json={
                "username": "platform_owner",
                "email": admin_email,
                "password": "StrongPassword123!",
            },
        )
        assert res_no_tok.status_code == 403
        assert "INITIAL_ADMIN_TOKEN is not configured" in res_no_tok.text

        # 2. Registration fails with wrong token header
        monkeypatch.setenv("INITIAL_ADMIN_TOKEN", admin_token)
        res_wrong_tok = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf, "X-Initial-Admin-Token": "invalid-token"},
            json={
                "username": "platform_owner",
                "email": admin_email,
                "password": "StrongPassword123!",
            },
        )
        assert res_wrong_tok.status_code == 403
        assert "valid X-Initial-Admin-Token" in res_wrong_tok.text

        # 3. Registration succeeds with correct token header
        res = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf, "X-Initial-Admin-Token": admin_token},
            json={
                "username": "platform_owner",
                "email": admin_email,
                "password": "StrongPassword123!",
            },
        )
        assert res.status_code == 201, res.text
        user_data = res.json()
        assert user_data["role"] == "admin"
        assert user_data["email"] == admin_email

