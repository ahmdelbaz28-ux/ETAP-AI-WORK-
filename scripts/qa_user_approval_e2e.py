#!/usr/bin/env python3
"""
scripts/qa_user_approval_e2e.py — Real-User E2E QA Simulation for User Approval System.

Simulates the complete end-to-end lifecycle under REGISTRATION_REQUIRES_APPROVAL=true:
1. Step 1: Register real user with approval requirement enabled:
   - Sets REGISTRATION_REQUIRES_APPROVAL=true, REGISTRATION_MODE=PUBLIC
   - Sends POST /api/v1/auth/register for new user qa_approval_user_<timestamp>@example.com
   - Verifies HTTP 201 Created, account_status == "pending", message indicates review.
2. Step 2: Login barrier for pending user:
   - Sends POST /api/v1/auth/login with pending credentials
   - Verifies strict rejection HTTP 403 Forbidden with code ACCOUNT_PENDING_APPROVAL.
3. Step 3: Admin discovery of pending list:
   - Authenticates admin via POST /api/v1/auth/login and receives admin JWT token
   - Calls GET /api/v1/auth/admin/users/pending
   - Verifies HTTP 200 OK and discovers the new pending user by ID.
4. Step 4: Admin approval & role assignment:
   - Calls PATCH /api/v1/auth/admin/users/{user_id}/review:
     {"action": "approve", "role": "engineer", "reason": "Verified credentials for QA testing"}
   - Verifies HTTP 200 OK, account_status becomes "active", role becomes "engineer".
5. Step 5: Post-approval login success:
   - Sends POST /api/v1/auth/login with approved credentials
   - Verifies HTTP 200 OK, receives access_token
   - Calls GET /api/v1/auth/me, verifies role == "engineer" and account_status == "active".
6. Step 6: Rejection workflow:
   - Registers second user qa_rejected_user_<timestamp>@example.com (HTTP 201, pending)
   - Admin calls review reject: {"action": "reject", "reason": "Unauthorized access"}
   - Verifies login attempt returns HTTP 403 Forbidden with code ACCOUNT_REJECTED.

Usage:
    python scripts/qa_user_approval_e2e.py
    python scripts/qa_user_approval_e2e.py --base-url http://localhost:8000
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import time
import uuid

# Ensure repo root is on sys.path
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# Enforce clean isolated SQLite test DB with latest schema
test_db_path = os.path.join(REPO_ROOT, "data", "qa_approval_test.db")
if os.path.exists(test_db_path):
    try:
        os.remove(test_db_path)
    except Exception:
        pass
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{test_db_path.replace(os.sep, '/')}"

# Enforce environment settings for user approval workflow
os.environ["REGISTRATION_MODE"] = "PUBLIC"
os.environ["REGISTRATION_REQUIRES_APPROVAL"] = "true"
os.environ["AUTH_DISABLED"] = "false"


def create_local_client():
    from starlette.testclient import TestClient

    from api.csrf import generate_csrf_token
    from api.routes import app

    client = TestClient(app)
    csrf_token = generate_csrf_token()
    client.headers.update({
        "x-csrf-token": csrf_token,
        "User-Agent": "AhmedETAP-QA-Approval-E2E/2.3.2",
    })
    return client


def seed_admin_user():
    """Ensure an active admin user exists in the database for login authentication."""
    from api.auth import UserService

    ts = int(time.time())
    admin_uname = f"qa_admin_{ts}_{uuid.uuid4().hex[:4]}"
    admin_email = f"{admin_uname}@ahmedetap.internal"
    admin_password = os.environ.get("QA_ADMIN_PASSWORD") or f"{secrets.token_urlsafe(12)}!Aa1"

    # Use synchronous DB session if available or run async helper
    import asyncio


    async def _create_admin():
        from api.database import async_session_factory, init_db
        await init_db()
        if async_session_factory:
            async with async_session_factory() as session:
                user = await UserService.create(
                    db=session,
                    username=admin_uname,
                    email=admin_email,
                    password=admin_password,
                    role="admin",
                    account_status="active",
                )
                await session.commit()
                return str(user.id)
        return None

    admin_id = asyncio.run(_create_admin())
    return admin_uname, admin_email, admin_password, admin_id


def run_e2e_simulation(client, admin_creds=None) -> int:
    ts = int(time.time())
    user1_uname = f"qa_approval_user_{ts}"
    user1_email = f"{user1_uname}@example.com"
    user1_password = os.environ.get("QA_USER1_PASSWORD") or f"{secrets.token_urlsafe(12)}!Aa1"

    user2_uname = f"qa_rejected_user_{ts}"
    user2_email = f"{user2_uname}@example.com"
    user2_password = os.environ.get("QA_USER2_PASSWORD") or f"{secrets.token_urlsafe(12)}!Aa1"

    print("=" * 75)
    print("AhmedETAP User Approval System — Real-User End-to-End Simulation")
    print(f"Timestamp:       {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(ts))}")
    print(f"Test User 1:     {user1_uname} ({user1_email}) [Approval Path]")
    print(f"Test User 2:     {user2_uname} ({user2_email}) [Rejection Path]")
    print("=" * 75)

    # --------------------------------------------------------------------------
    # الخطوة 1: تسجيل مستخدم حقيقي مع تفعيل شرط الموافقة
    # --------------------------------------------------------------------------
    print("\n[Step 1] Registering user under REGISTRATION_REQUIRES_APPROVAL=true...")
    reg_payload = {
        "username": user1_uname,
        "email": user1_email,
        "password": user1_password,
    }
    r_reg1 = client.post("/api/v1/auth/register", json=reg_payload)
    print(f"   Status Code:  {r_reg1.status_code}")
    print(f"   Response:     {r_reg1.text[:200]}")
    assert r_reg1.status_code == 201, f"Expected 201 Created, got {r_reg1.status_code}"
    reg1_data = r_reg1.json()
    user1_id = reg1_data.get("id")
    assert reg1_data.get("account_status") == "pending", f"Expected account_status='pending', got {reg1_data.get('account_status')}"
    assert "review" in reg1_data.get("message", "").lower() or "pending" in reg1_data.get("message", "").lower(), \
        f"Expected review/pending message, got: {reg1_data.get('message')}"
    print(f"   SUCCESS: User created with ID={user1_id}, account_status='pending'")

    # --------------------------------------------------------------------------
    # الخطوة 2: محاولة الدخول بالحساب المعلق (Login Barrier)
    # --------------------------------------------------------------------------
    print("\n[Step 2] Attempting login with pending account (Login Barrier)...")
    login_pending_payload = {
        "username": user1_uname,
        "password": user1_password,
    }
    r_login_pending = client.post("/api/v1/auth/login", json=login_pending_payload)
    print(f"   Status Code:  {r_login_pending.status_code}")
    print(f"   Response:     {r_login_pending.text[:200]}")
    assert r_login_pending.status_code == 403, f"Expected 403 Forbidden, got {r_login_pending.status_code}"
    assert "ACCOUNT_PENDING_APPROVAL" in r_login_pending.text, \
        f"Expected 'ACCOUNT_PENDING_APPROVAL' in response body: {r_login_pending.text}"
    print("   SUCCESS: Login strictly blocked with HTTP 403 and code ACCOUNT_PENDING_APPROVAL")

    # --------------------------------------------------------------------------
    # الخطوة 3: استعراض المشرف لقائمة المعلّقين (Admin Discovery)
    # --------------------------------------------------------------------------
    print("\n[Step 3] Admin authentication & pending queue discovery...")
    admin_uname, admin_email, admin_pwd, admin_id = admin_creds
    r_admin_login = client.post("/api/v1/auth/login", json={"username": admin_uname, "password": admin_pwd})
    print(f"   Admin Login:  Status {r_admin_login.status_code}")
    assert r_admin_login.status_code == 200, f"Admin login failed: {r_admin_login.text}"
    admin_token = r_admin_login.json()["access_token"]
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    r_pending = client.get("/api/v1/auth/admin/users/pending", headers=admin_headers)
    print(f"   Get Pending:  Status {r_pending.status_code}")
    print(f"   Pending Resp: {r_pending.text[:250]}")
    assert r_pending.status_code == 200, f"Expected 200 OK, got {r_pending.status_code}"
    pending_list = r_pending.json().get("users", [])
    pending_ids = [u["id"] for u in pending_list]
    assert user1_id in pending_ids, f"Expected user {user1_id} in pending list: {pending_ids}"
    print(f"   SUCCESS: Admin discovered pending user {user1_id} in queue (total pending: {len(pending_list)})")

    # --------------------------------------------------------------------------
    # الخطوة 4: اعتماد المشرف وتعيين الدور (Admin Approval & Role Assignment)
    # --------------------------------------------------------------------------
    print("\n[Step 4] Admin approval and role assignment to 'engineer'...")
    review_approve_payload = {
        "action": "approve",
        "role": "engineer",
        "reason": "Verified credentials for QA testing",
    }
    r_review = client.patch(
        f"/api/v1/auth/admin/users/{user1_id}/review",
        json=review_approve_payload,
        headers=admin_headers,
    )
    print(f"   Status Code:  {r_review.status_code}")
    print(f"   Response:     {r_review.text[:200]}")
    assert r_review.status_code == 200, f"Expected 200 OK, got {r_review.status_code}"
    review_data = r_review.json()
    assert review_data.get("account_status") == "active", f"Expected account_status='active', got {review_data.get('account_status')}"
    assert review_data.get("role") == "engineer", f"Expected role='engineer', got {review_data.get('role')}"
    print("   SUCCESS: User approved! account_status='active', role='engineer'")

    # --------------------------------------------------------------------------
    # الخطوة 5: تسجيل دخول المستخدم بعد الموافقة (Post-Approval Login Success)
    # --------------------------------------------------------------------------
    print("\n[Step 5] Post-approval user login and profile inspection...")
    r_login_approved = client.post("/api/v1/auth/login", json=login_pending_payload)
    print(f"   Login Status: {r_login_approved.status_code}")
    assert r_login_approved.status_code == 200, f"Expected 200 OK, got {r_login_approved.status_code}: {r_login_approved.text}"
    user_token = r_login_approved.json()["access_token"]
    user_headers = {"Authorization": f"Bearer {user_token}"}

    r_me = client.get("/api/v1/auth/me", headers=user_headers)
    print(f"   /auth/me:     Status {r_me.status_code} -> {r_me.text[:200]}")
    assert r_me.status_code == 200, f"Expected 200 OK, got {r_me.status_code}"
    me_data = r_me.json()
    assert me_data.get("role") == "engineer", f"Expected role='engineer', got {me_data.get('role')}"
    assert me_data.get("account_status") == "active", f"Expected account_status='active', got {me_data.get('account_status')}"
    print(f"   SUCCESS: User authenticated successfully! Profile role='{me_data.get('role')}', status='{me_data.get('account_status')}'")

    # --------------------------------------------------------------------------
    # الخطوة 6: اختبار مسار الرفض (Rejection Workflow)
    # --------------------------------------------------------------------------
    print("\n[Step 6] Rejection workflow (User 2 registration, rejection, login barrier)...")
    r_reg2 = client.post("/api/v1/auth/register", json={
        "username": user2_uname,
        "email": user2_email,
        "password": user2_password,
    })
    print(f"   Reg 2 Status: {r_reg2.status_code}")
    assert r_reg2.status_code == 201, f"Expected 201 Created for user 2, got {r_reg2.status_code}"
    user2_id = r_reg2.json()["id"]

    # Admin rejects User 2
    r_reject = client.patch(
        f"/api/v1/auth/admin/users/{user2_id}/review",
        json={"action": "reject", "reason": "Unauthorized access"},
        headers=admin_headers,
    )
    print(f"   Reject Code:  {r_reject.status_code}")
    print(f"   Reject Resp:  {r_reject.text[:200]}")
    assert r_reject.status_code == 200, f"Expected 200 OK, got {r_reject.status_code}"
    assert r_reject.json().get("account_status") == "rejected"

    # User 2 attempts login -> blocked with 403 ACCOUNT_REJECTED
    r_login_rejected = client.post("/api/v1/auth/login", json={
        "username": user2_uname,
        "password": user2_password,
    })
    print(f"   Login Status: {r_login_rejected.status_code}")
    print(f"   Login Resp:   {r_login_rejected.text[:200]}")
    assert r_login_rejected.status_code == 403, f"Expected 403 Forbidden, got {r_login_rejected.status_code}"
    assert "ACCOUNT_REJECTED" in r_login_rejected.text, \
        f"Expected 'ACCOUNT_REJECTED' in response body: {r_login_rejected.text}"
    print("   SUCCESS: Rejected user strictly blocked with HTTP 403 and code ACCOUNT_REJECTED")

    print("\n" + "=" * 75)
    print("🎉 ALL 6 E2E USER APPROVAL GATES VERIFIED 100% GREEN!")
    print("=" * 75)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Real-User E2E QA Simulation for User Approvals")
    parser.add_argument("--base-url", default=None, help="Optional remote server URL")
    args = parser.parse_args()

    if args.base_url:
        import httpx

        from api.csrf import generate_csrf_token
        client = httpx.Client(base_url=args.base_url.rstrip("/"), timeout=30.0, follow_redirects=True)
        client.headers.update({"x-csrf-token": generate_csrf_token()})
        admin_creds = seed_admin_user()
    else:
        client = create_local_client()
        admin_creds = seed_admin_user()

    return run_e2e_simulation(client, admin_creds)


if __name__ == "__main__":
    sys.exit(main())
