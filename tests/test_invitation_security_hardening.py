"""tests/test_invitation_security_hardening.py — Focused tests for invitation security, fragment URL, email locking, atomicity."""

import asyncio
import hashlib
import uuid
from datetime import datetime, timezone, timedelta
import httpx
import pytest
from sqlalchemy import select

from api.routes import app
import api.auth as auth_mod
from api.auth import _blacklist_token, Invitation, User
from tests.test_beta_customer_onboarding_and_isolation import beta_test_harness


async def _create_admin(session_maker) -> tuple[str, str]:
    admin_id = str(uuid.uuid4())
    admin_tok = auth_mod._create_access_token(admin_id, "admin", "admin_tenant_id")
    async with session_maker() as session:
        admin_u = User(
            id=admin_id,
            username=f"admin_{uuid.uuid4().hex[:6]}",
            email=f"admin_{uuid.uuid4().hex[:6]}@platform.internal",
            password_hash="fakehash",
            role="admin",
            is_active=True,
        )
        session.add(admin_u)
        await session.commit()
    return admin_tok, admin_id


@pytest.mark.asyncio
async def test_invitation_fragment_transport_and_token_secrecy(beta_test_harness):
    """Verify invitation URL uses URL fragment (#) and raw token is absent from DB and listings."""
    transport = httpx.ASGITransport(app=app)
    csrf = beta_test_harness["csrf"]
    session_maker = beta_test_harness["session_maker"]
    admin_tok, _ = await _create_admin(session_maker)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Create invite
        res = await client.post(
            "/api/v1/auth/invites",
            headers={"Authorization": f"Bearer {admin_tok}", "X-CSRF-Token": csrf},
            json={
                "email": "secure_beta@utility.org",
                "role": "engineer",
                "company_name": "Secure Utility",
            },
        )
        assert res.status_code == 201, res.text
        data = res.json()
        raw_token = data["token"]
        invite_url = data["invite_url"]
        invite_id = data["id"]

        # 1. URL uses fragment #invite_token= (not ?invite_token=)
        assert "#invite_token=" in invite_url
        assert "?" not in invite_url or invite_url.index("#") < invite_url.index("?")
        assert raw_token in invite_url

        # 2. Server-side DB stores ONLY SHA-256 digest
        async with session_maker() as session:
            inv_db = (await session.execute(select(Invitation).where(Invitation.id == invite_id))).scalar_one()
            expected_digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            assert inv_db.token_hash == expected_digest
            assert not hasattr(inv_db, "token")

        # 3. Listing never exposes raw token
        list_res = await client.get(
            "/api/v1/auth/invites",
            headers={"Authorization": f"Bearer {admin_tok}", "X-CSRF-Token": csrf},
        )
        assert list_res.status_code == 200
        invites = list_res.json()
        item = next(i for i in invites if i["id"] == invite_id)
        assert "token" not in item or item["token"] is None
        assert item["token_preview"] == f"{expected_digest[:8]}..."


@pytest.mark.asyncio
async def test_invitation_email_binding_enforcement(beta_test_harness):
    """Verify that attempting to redeem an invitation with a mismatched email is rejected."""
    transport = httpx.ASGITransport(app=app)
    csrf = beta_test_harness["csrf"]
    session_maker = beta_test_harness["session_maker"]
    admin_tok, _ = await _create_admin(session_maker)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Create invite for authorized_user@corp.com
        res = await client.post(
            "/api/v1/auth/invites",
            headers={"Authorization": f"Bearer {admin_tok}", "X-CSRF-Token": csrf},
            json={"email": "authorized_user@corp.com", "role": "engineer"},
        )
        assert res.status_code == 201
        token = res.json()["token"]

        # Attempt to register with a different email using this token -> rejected
        reg_res = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf},
            json={
                "email": "attacker@corp.com",
                "password": "StrongPassword123!",
                "username": "attacker_user",
                "invite_token": token,
            },
        )
        assert reg_res.status_code in (400, 403)
        assert "email" in reg_res.text.lower() or "invitation" in reg_res.text.lower()


@pytest.mark.asyncio
async def test_expired_invitation_rejection(beta_test_harness):
    """Verify that an expired invitation cannot be redeemed."""
    transport = httpx.ASGITransport(app=app)
    csrf = beta_test_harness["csrf"]
    session_maker = beta_test_harness["session_maker"]
    admin_tok, _ = await _create_admin(session_maker)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        res = await client.post(
            "/api/v1/auth/invites",
            headers={"Authorization": f"Bearer {admin_tok}", "X-CSRF-Token": csrf},
            json={"email": "expired_user@corp.com", "role": "engineer"},
        )
        assert res.status_code == 201
        token = res.json()["token"]
        invite_id = res.json()["id"]

        # Expire invitation in DB
        async with session_maker() as session:
            inv = (await session.execute(select(Invitation).where(Invitation.id == invite_id))).scalar_one()
            inv.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
            await session.commit()

        # Attempt redemption -> rejected
        reg_res = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf},
            json={
                "email": "expired_user@corp.com",
                "password": "StrongPassword123!",
                "username": "expired_user",
                "invite_token": token,
            },
        )
        assert reg_res.status_code in (400, 403)
        assert "expired" in reg_res.text.lower()


@pytest.mark.asyncio
async def test_replay_rejection_and_simultaneous_redemption(beta_test_harness):
    """Verify invitation replay is rejected and simultaneous competing redemptions allow EXACTLY ONE winner."""
    transport = httpx.ASGITransport(app=app)
    csrf = beta_test_harness["csrf"]
    session_maker = beta_test_harness["session_maker"]
    admin_tok, _ = await _create_admin(session_maker)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Create single invite
        email = f"concurrent_{uuid.uuid4().hex[:6]}@utility.org"
        res = await client.post(
            "/api/v1/auth/invites",
            headers={"Authorization": f"Bearer {admin_tok}", "X-CSRF-Token": csrf},
            json={"email": email, "role": "engineer"},
        )
        assert res.status_code == 201
        token = res.json()["token"]

        # Launch 5 simultaneous registration attempts with the same invite token
        async def try_register(idx: int):
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
                return await c.post(
                    "/api/v1/auth/register",
                    headers={"X-CSRF-Token": csrf},
                    json={
                        "email": email,
                        "password": f"SecurePassword{idx}!",
                        "username": f"user_{idx}_{uuid.uuid4().hex[:4]}",
                        "invite_token": token,
                    },
                )

        responses = await asyncio.gather(*(try_register(i) for i in range(5)))

        successes = [r for r in responses if r.status_code == 201]
        failures = [r for r in responses if r.status_code in (400, 403, 409)]

        # EXACTLY ONE redemption may succeed!
        assert len(successes) == 1, f"Expected exactly 1 success, got {len(successes)}"
        assert len(failures) == 4

        # Sequential replay of already used token must also fail
        replay_res = await client.post(
            "/api/v1/auth/register",
            headers={"X-CSRF-Token": csrf},
            json={
                "email": email,
                "password": "AnotherPassword123!",
                "username": "replay_user",
                "invite_token": token,
            },
        )
        assert replay_res.status_code in (400, 403, 409)
        assert "already" in replay_res.text.lower() or "invalid" in replay_res.text.lower() or "restricted" in replay_res.text.lower()
