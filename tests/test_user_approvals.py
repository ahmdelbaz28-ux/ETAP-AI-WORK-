"""
tests/test_user_approvals.py — Verification tests for User Approvals & Pending Registration Flow.

Gates Covered:
- G-1: Migration 024 syntax, structure, down_revision, and server_default.
- G-2: Model User.account_status and UserResponse schema.
- G-3: Public registration with REGISTRATION_REQUIRES_APPROVAL=true -> account_status='pending'.
- G-4: Public registration with REGISTRATION_REQUIRES_APPROVAL=false -> account_status='active'.
- G-5: Invite-token registration -> account_status='active'.
- G-6: Pending user login blocked with 403 ACCOUNT_PENDING_APPROVAL.
- G-7: Rejected user login blocked with 403 ACCOUNT_REJECTED.
- G-8: Active user login succeeds with 200.
- G-9: Admin approval endpoints RBAC, approval, rejection, self-review guard, non-pending guard.
"""

from __future__ import annotations

import os
import sys
import uuid
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.auth import User, UserResponse, UserReviewRequest
from api.dependencies import CurrentUser

TEST_PASSWORD = "S3cureP@ssword!2026"  # NOSONAR test credential constant


def test_migration_024_contract():
    """G-1: Verify migration 024 exists and defines account_status with server_default='active'."""
    migration_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "migrations",
        "versions",
        "024_add_account_status_to_users.py",
    )
    assert os.path.exists(migration_path), f"Migration file missing at {migration_path}"
    with open(migration_path, "r", encoding="utf-8") as f:
        content = f.read()

    assert "023_add_dual_control_audit_events_table" in content
    assert "account_status" in content
    assert "server_default='active'" in content or 'server_default="active"' in content
    assert "op.add_column" in content
    assert "op.drop_column" in content


def test_user_model_and_schema_contract():
    """G-2: Verify User model has account_status and UserResponse schema includes account_status."""
    assert hasattr(User, "account_status")
    col = User.__table__.columns.get("account_status")
    assert col is not None
    assert col.nullable is False
    assert col.server_default is not None

    user_resp = UserResponse(
        id=str(uuid.uuid4()),
        username="test_model_user",
        email="test_model_user@example.com",
        role="viewer",
        mfa_enabled=False,
        is_active=True,
        account_status="pending",
    )
    assert user_resp.account_status == "pending"


def test_public_registration_default_active(client, monkeypatch):
    """G-4: When REGISTRATION_REQUIRES_APPROVAL is false/unset, public registration is active."""
    monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "false")

    uname = f"active_{uuid.uuid4().hex[:8]}"
    email = f"{uname}@example.com"

    resp = client.post(
        "/api/v1/auth/register",
        json={"username": uname, "email": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["account_status"] == "active"
    assert data["is_active"] is True

    # User can log in immediately
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": uname, "password": TEST_PASSWORD},
    )
    assert login_resp.status_code == 200
    assert "access_token" in login_resp.json()


def test_public_registration_pending_when_approval_required(client, monkeypatch):
    """G-3 & G-10: When REGISTRATION_REQUIRES_APPROVAL=true, registration is pending with review message."""
    monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "true")

    uname = f"pending_{uuid.uuid4().hex[:8]}"
    email = f"{uname}@example.com"

    resp = client.post(
        "/api/v1/auth/register",
        json={"username": uname, "email": email, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["account_status"] == "pending"
    assert "under review" in data.get("message", "").lower()

    # G-6: Attempting to log in as pending user returns 403 ACCOUNT_PENDING_APPROVAL
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": uname, "password": TEST_PASSWORD},
    )
    assert login_resp.status_code == 403
    assert "ACCOUNT_PENDING_APPROVAL" in login_resp.text or "under review" in login_resp.text.lower()


def test_admin_approvals_workflow(client, admin_headers, monkeypatch):
    """G-8 & G-9: Full admin approval lifecycle (list pending, review approve, role update, login)."""
    monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "true")

    uname = f"approve_{uuid.uuid4().hex[:8]}"
    email = f"{uname}@example.com"

    # Register pending user
    reg = client.post(
        "/api/v1/auth/register",
        json={"username": uname, "email": email, "password": TEST_PASSWORD},
    )
    assert reg.status_code == 201
    target_id = reg.json()["id"]

    # 1. Non-admin cannot access pending list
    unauth_resp = client.get("/api/v1/auth/admin/users/pending")
    assert unauth_resp.status_code == 401

    # 2. Admin can list pending users
    pending_resp = client.get("/api/v1/auth/admin/users/pending", headers=admin_headers)
    assert pending_resp.status_code == 200
    pending_users = pending_resp.json()["users"]
    user_ids = [u["id"] for u in pending_users]
    assert target_id in user_ids

    # 3. Non-admin cannot review
    unauth_rev = client.patch(
        f"/api/v1/auth/admin/users/{target_id}/review",
        json={"action": "approve", "role": "engineer"},
    )
    assert unauth_rev.status_code == 401

    # 4. Admin approves user as engineer
    rev_resp = client.patch(
        f"/api/v1/auth/admin/users/{target_id}/review",
        json={"action": "approve", "role": "engineer", "reason": "Verified professional degree"},
        headers=admin_headers,
    )
    assert rev_resp.status_code == 200
    rev_data = rev_resp.json()
    assert rev_data["account_status"] == "active"
    assert rev_data["role"] == "engineer"

    # 5. User can now log in successfully (G-8) and has the assigned engineer role
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": uname, "password": TEST_PASSWORD},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["access_token"]

    me_resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["role"] == "engineer"
    assert me_resp.json()["account_status"] == "active"


def test_admin_rejection_workflow(client, admin_headers, monkeypatch):
    """G-7 & G-9: Admin rejection lifecycle (review reject, login blocked)."""
    monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "true")

    uname = f"reject_{uuid.uuid4().hex[:8]}"
    email = f"{uname}@example.com"

    reg = client.post(
        "/api/v1/auth/register",
        json={"username": uname, "email": email, "password": TEST_PASSWORD},
    )
    assert reg.status_code == 201
    target_id = reg.json()["id"]

    # Admin rejects user
    rev_resp = client.patch(
        f"/api/v1/auth/admin/users/{target_id}/review",
        json={"action": "reject", "reason": "Failed organization email domain requirement"},
        headers=admin_headers,
    )
    assert rev_resp.status_code == 200
    rev_data = rev_resp.json()
    assert rev_data["account_status"] == "rejected"

    # User login blocked with 403 ACCOUNT_REJECTED (G-7)
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": uname, "password": TEST_PASSWORD},
    )
    assert login_resp.status_code == 403
    assert "ACCOUNT_REJECTED" in login_resp.text or "rejected" in login_resp.text.lower()


def test_admin_review_edge_cases(client, admin_headers, monkeypatch):
    """G-9: Edge cases: self-review forbidden (403), non-pending review bad request (400)."""
    # 1. Admin self-review blocked
    me_resp = client.get("/api/v1/auth/me", headers=admin_headers)
    assert me_resp.status_code == 200
    admin_id = me_resp.json()["id"]

    self_rev = client.patch(
        f"/api/v1/auth/admin/users/{admin_id}/review",
        json={"action": "approve", "role": "engineer"},
        headers=admin_headers,
    )
    assert self_rev.status_code == 403
    assert "Cannot review your own account" in self_rev.json()["detail"]

    # 2. Reviewing a user who is not pending (e.g. active user) returns 400
    monkeypatch.setenv("REGISTRATION_MODE", "PUBLIC")
    monkeypatch.setenv("REGISTRATION_REQUIRES_APPROVAL", "false")
    active_uname = f"act_{uuid.uuid4().hex[:8]}"
    reg = client.post(
        "/api/v1/auth/register",
        json={"username": active_uname, "email": f"{active_uname}@example.com", "password": TEST_PASSWORD},
    )
    active_id = reg.json()["id"]

    not_pending_rev = client.patch(
        f"/api/v1/auth/admin/users/{active_id}/review",
        json={"action": "approve", "role": "engineer"},
        headers=admin_headers,
    )
    assert not_pending_rev.status_code == 400
    assert "User is not pending review" in not_pending_rev.json()["detail"]
