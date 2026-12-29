"""tests/test_signup_personal_tenant_row.py — incident regression (2026-12-29).

Public signup assigns a dedicated per-user tenant (P1-J). On PostgreSQL the
``users.tenant_id`` foreign key requires a matching ``tenants`` row; without it
every registration failed with HTTP 500 in production while SQLite stayed green.
"""

from __future__ import annotations

import time
import uuid

import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

from api.dependencies import JWT_ALGORITHM, JWT_SECRET_KEY


def _csrf(client: TestClient) -> str:
    resp = client.get("/api/v1/csrf/token")
    return resp.json().get("csrf_token") or resp.json().get("token") or ""


@pytest.fixture(scope="module")
def client():
    from api.routes import app

    with TestClient(app) as c:
        yield c


def test_public_signup_creates_the_matching_tenant_row(client, monkeypatch):
    monkeypatch.setenv("ETAP_PUBLIC_SIGNUP_ROLE", "engineer")
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "false")
    suffix = uuid.uuid4().hex[:10]
    username = f"signup_tenant_{suffix}"
    resp = client.post(
        "/api/v1/auth/register",
        json={"username": username, "email": f"{username}@example.com", "password": "Str0ng-Passw0rd!x"},
        headers={"X-CSRF-Token": _csrf(client)},
    )
    assert resp.status_code in (200, 201), resp.text

    import asyncio

    from sqlalchemy import select

    from api.auth import User
    from api.database import async_session
    from api.tenants import Tenant

    async def _check():
        async with async_session() as db:
            user = (await db.execute(select(User).where(User.username == username))).scalar_one()
            tenant = (await db.execute(select(Tenant).where(Tenant.id == user.tenant_id))).scalar_one_or_none()
            return user.tenant_id, tenant

    tenant_id, tenant = asyncio.run(_check())
    assert tenant_id.startswith("t_") and len(tenant_id) == 34
    assert tenant is not None, "the per-user tenant row must exist (users.tenant_id FK)"
    assert tenant.slug.startswith("personal-") and tenant.max_users == 1


def test_ensure_personal_tenant_is_idempotent():
    import asyncio

    from api.database import async_session
    from api.tenants import ensure_personal_tenant

    async def _run():
        async with async_session() as db:
            tid = f"t_{uuid.uuid4().hex}"
            first = await ensure_personal_tenant(db, tid, "dup workspace")
            second = await ensure_personal_tenant(db, tid, "dup workspace")
            await db.commit()
            return first.id, second.id

    first_id, second_id = asyncio.run(_run())
    assert first_id == second_id
