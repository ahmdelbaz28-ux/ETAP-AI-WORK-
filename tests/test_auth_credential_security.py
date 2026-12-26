"""
Regression tests for security audit 2026-12 HIGH auth findings:

1. Email change on PUT /me without re-authentication -> permanent account
   takeover via forgot-password. Fixed: step-up current_password required.
2. Password change/reset did not revoke refresh tokens -> attacker with a
   stolen refresh token persisted for up to 7 days. Fixed: per-user
   revocation epoch (users.tokens_revoked_at) checked at /refresh.
"""

from __future__ import annotations

import uuid

import pytest

from api.auth import _refresh_token_precedes_revocation


def _register_user(client, username: str) -> dict:
    """Register a fresh user and return the login token payload."""
    pw = "CredS3cP@ss9!"
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "username": username,
            "email": f"{username}@example.com",
            "password": pw,
        },
    )
    assert reg.status_code in (200, 201), reg.text
    login = client.post(
        "/api/v1/auth/login", json={"username": username, "password": pw}
    )
    assert login.status_code == 200, login.text
    data = login.json()
    data["_password"] = pw
    return data


def _auth_headers(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def test_email_change_requires_current_password(client, auth_headers):
    """PUT /me changing the email WITHOUT current_password -> 403 (fail-closed)."""
    resp = client.put(
        "/api/v1/auth/me",
        headers=auth_headers,
        json={"email": "brand-new-email@example.com"},
    )
    assert resp.status_code == 403, f"Expected 403, got {resp.status_code}: {resp.text}"
    body = resp.json()
    detail = body.get("detail")
    code = detail.get("code") if isinstance(detail, dict) else None
    assert code == "EMAIL_CHANGE_REAUTH_REQUIRED"


def test_email_change_with_wrong_password_rejected(client, auth_headers):
    resp = client.put(
        "/api/v1/auth/me",
        headers=auth_headers,
        json={"email": "another-email@example.com", "current_password": "WrongP@ss!"},
    )
    assert resp.status_code == 403


def test_email_change_with_correct_password_succeeds(client, auth_headers):
    resp = client.put(
        "/api/v1/auth/me",
        headers=auth_headers,
        json={"email": "new-verified-email@example.com", "current_password": "Str0ngP@ss!"},
    )
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}: {resp.text}"
    assert resp.json()["email"] == "new-verified-email@example.com"


def test_email_change_without_actual_change_does_not_require_reauth(client, auth_headers):
    """No-op profile update (same email) keeps working without a password."""
    resp = client.put(
        "/api/v1/auth/me",
        headers=auth_headers,
        json={"email": "testuser@example.com"},
    )
    assert resp.status_code == 200


def test_refresh_token_precedes_revocation_epoch():
    """Unit: iat before tokens_revoked_at -> revoked; after -> valid."""
    from datetime import UTC, datetime, timedelta

    from api.auth import User

    user = User(username="u", email="u@example.com", password_hash="x")
    assert _refresh_token_precedes_revocation({"iat": 1700000000}, user) is False

    revoked = datetime.now(UTC) - timedelta(hours=1)
    user.tokens_revoked_at = revoked
    issued_before = int((revoked - timedelta(minutes=5)).timestamp())
    issued_after = int((revoked + timedelta(minutes=5)).timestamp())
    assert _refresh_token_precedes_revocation({"iat": issued_before}, user) is True
    assert _refresh_token_precedes_revocation({"iat": issued_after}, user) is False
    # No iat at all — fail closed
    assert _refresh_token_precedes_revocation({}, user) is True


def test_password_change_revokes_prior_refresh_tokens(client):
    """Full flow: refresh works -> password change -> old refresh token rejected."""
    uname = f"creda_{uuid.uuid4().hex[:8]}"
    tokens = _register_user(client, uname)
    pw = tokens["_password"]
    new_pw = "N3wCr3dP@ss7!"

    # 1. Old refresh token refreshes fine
    refresh_token = tokens["refresh_token"]
    assert refresh_token
    r1 = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert r1.status_code == 200, r1.text

    # 2. Change the password (with the current password)
    change = client.put(
        "/api/v1/auth/me/password",
        headers=_auth_headers(tokens),
        json={"current_password": pw, "new_password": new_pw},
    )
    assert change.status_code == 200, change.text

    # 3. The OLD refresh token must now be rejected (revocation epoch)
    r2 = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert r2.status_code == 401, "Old refresh token must be revoked after password change"
    assert "revoked" in str(r2.json().get("detail", "")).lower()

    # 4. New password works for login again
    login2 = client.post(
        "/api/v1/auth/login", json={"username": uname, "password": new_pw}
    )
    assert login2.status_code == 200, login2.text


def test_password_reset_revokes_prior_refresh_tokens(client):
    """Reset-password flow must also revoke outstanding refresh tokens."""
    uname = f"credb_{uuid.uuid4().hex[:8]}"
    tokens = _register_user(client, uname)
    refresh_token = tokens["refresh_token"]
    email = f"{uname}@example.com"

    # 1. Forgot-password: conftest enables AUTH_RETURN_RESET_TOKEN
    forgot = client.post("/api/v1/auth/forgot-password", json={"email": email})
    assert forgot.status_code == 200
    reset_token = forgot.json().get("reset_token")
    if not reset_token:
        pytest.skip("conftest did not expose reset token; skip reset flow assertion")

    # 2. Reset the password
    reset = client.post(
        "/api/v1/auth/reset-password",
        json={"token": reset_token, "new_password": "R3setP@ss!"},
    )
    assert reset.status_code == 200, reset.text

    # 3. Old refresh token must be rejected
    r = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert r.status_code == 401, "Old refresh token must be revoked after password reset"

    # 4. Login with the new password works
    login2 = client.post(
        "/api/v1/auth/login", json={"username": uname, "password": "R3setP@ss!"}
    )
    assert login2.status_code == 200, login2.text
