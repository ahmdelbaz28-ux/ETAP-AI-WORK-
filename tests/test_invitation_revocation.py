"""tests/test_invitation_revocation.py — an admin can cancel an invitation.

Owner, closed beta (2027-01-02), item 3: invitations are created and cancelled from the
administration page with a role of the admin's choice. Cancellation keeps the record (who
was invited, when it was cancelled) and makes the token useless for registration.
"""

from __future__ import annotations

import hashlib
import uuid

import httpx
import pytest
from sqlalchemy import select

import api.auth as auth_mod
from api.auth import Invitation, User
from api.routes import app

pytest_plugins = ["tests.test_beta_customer_onboarding_and_isolation"]

CSRF = "X-CSRF-Token"


async def _admin(session_maker) -> str:
    admin_id = str(uuid.uuid4())
    token = auth_mod._create_access_token(admin_id, "admin", "admin_tenant_id")
    async with session_maker() as session:
        session.add(
            User(
                id=admin_id,
                username=f"admin_{uuid.uuid4().hex[:6]}",
                email=f"admin_{uuid.uuid4().hex[:6]}@platform.internal",
                password_hash="fakehash",
                role="admin",
                is_active=True,
            )
        )
        await session.commit()
    return token


async def _invite(client: httpx.AsyncClient, headers: dict, email: str, role: str = "engineer") -> dict:
    res = await client.post(
        "/api/v1/auth/invites", headers=headers, json={"email": email, "role": role, "company_name": "Revocation Co"}
    )
    assert res.status_code == 201, res.text
    return res.json()


@pytest.mark.asyncio
async def test_an_admin_cancels_an_invitation_and_the_token_stops_working(beta_test_harness, monkeypatch):
    # registration is invite-only: the token is what lets the invited person in
    monkeypatch.setattr(auth_mod, "REGISTRATION_MODE", "INVITE_ONLY")
    monkeypatch.setenv("REGISTRATION_MODE", "INVITE_ONLY")
    csrf = beta_test_harness["csrf"]
    session_maker = beta_test_harness["session_maker"]
    admin = await _admin(session_maker)
    headers = {"Authorization": f"Bearer {admin}", CSRF: csrf}
    email = f"revoke_{uuid.uuid4().hex[:8]}@utility.org"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        created = await _invite(client, headers, email)
        assert created["role"] == "engineer" and created["revoked_at"] is None

        cancelled = await client.delete(f"/api/v1/auth/invites/{created['id']}", headers=headers)
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["revoked_at"] is not None
        assert cancelled.json()["used_at"] is None

        # the listing keeps the record and shows it as cancelled; the token is never listed
        listed = (await client.get("/api/v1/auth/invites", headers=headers)).json()
        item = next(i for i in listed if i["id"] == created["id"])
        assert item["email"] == email and item["revoked_at"] is not None and "token" not in item

        # cancelling again changes nothing
        again = await client.delete(f"/api/v1/auth/invites/{created['id']}", headers=headers)
        assert again.status_code == 200 and again.json()["revoked_at"] == cancelled.json()["revoked_at"]

        # the token of a cancelled invitation registers nobody
        register = await client.post(
            "/api/v1/auth/register",
            headers={CSRF: csrf},
            json={
                "username": f"rev_{uuid.uuid4().hex[:8]}",
                "email": email,
                "password": "Str0ngP@ss! revocation",
                "invite_token": created["token"],
            },
        )
        assert register.status_code == 403, register.text
        assert "revoked" in register.json()["detail"].lower()

    async with session_maker() as session:
        row = (await session.execute(select(Invitation).where(Invitation.id == created["id"]))).scalar_one()
        assert row.revoked_at is not None and row.used_at is None


@pytest.mark.asyncio
async def test_cannot_cancel_a_used_invitation_and_unknown_ids_are_reported(beta_test_harness):
    csrf = beta_test_harness["csrf"]
    session_maker = beta_test_harness["session_maker"]
    admin = await _admin(session_maker)
    headers = {"Authorization": f"Bearer {admin}", CSRF: csrf}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        missing = await client.delete(f"/api/v1/auth/invites/{uuid.uuid4()}", headers=headers)
        assert missing.status_code == 404

        # a used invitation is history, not a pending invitation: it is not cancelled
        async with session_maker() as session:
            used = Invitation(
                token_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
                email=f"used_{uuid.uuid4().hex[:6]}@utility.org",
                tenant_id=beta_test_harness.get("tenant_id", "00000000-0000-0000-0000-000000000000"),
                role="viewer",
                created_by="admin",
                expires_at=auth_mod.datetime.now(auth_mod.UTC) + auth_mod.timedelta(days=7),
                used_at=auth_mod.datetime.now(auth_mod.UTC),
            )
            session.add(used)
            await session.commit()
            used_id = used.id
        res = await client.delete(f"/api/v1/auth/invites/{used_id}", headers=headers)
        assert res.status_code == 409, res.text


@pytest.mark.asyncio
async def test_only_an_admin_can_cancel(beta_test_harness):
    csrf = beta_test_harness["csrf"]
    session_maker = beta_test_harness["session_maker"]
    admin = await _admin(session_maker)
    viewer_id = str(uuid.uuid4())
    viewer = auth_mod._create_access_token(viewer_id, "viewer", "tenant_x")
    async with session_maker() as session:
        session.add(
            User(
                id=viewer_id,
                username=f"viewer_{uuid.uuid4().hex[:6]}",
                email=f"viewer_{uuid.uuid4().hex[:6]}@utility.org",
                password_hash="fakehash",
                role="viewer",
                is_active=True,
            )
        )
        await session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        created = await _invite(client, {"Authorization": f"Bearer {admin}", CSRF: csrf}, f"guard_{uuid.uuid4().hex[:8]}@utility.org")
        res = await client.delete(
            f"/api/v1/auth/invites/{created['id']}", headers={"Authorization": f"Bearer {viewer}", CSRF: csrf}
        )
        assert res.status_code == 403
        res = await client.delete(f"/api/v1/auth/invites/{created['id']}", headers={CSRF: csrf})
        assert res.status_code in (401, 403)
