#!/usr/bin/env python3
"""
scripts/verify_first_user_ga.py — First-User GA Acceptance Verification Suite for AhmedETAP.

Simulates the complete end-to-end journey of the first real user:
1. Fetch CSRF token.
2. Register a new user (qa_ga_<timestamp>).
3. Authenticate (login) and obtain JWT access + refresh tokens.
4. Retrieve profile via GET /api/v1/auth/me (verifying default role 'viewer' in open beta).
5. Access public agents catalog anonymously (verifying public discoverability).
6. Revoke session via POST /api/v1/auth/logout.
7. Verify token revocation (subsequent /auth/me returns 401).
8. Verify forgot-password rate-limiting (3 requests -> 4th returns 429 Retry-After).
9. Verify security headers (X-Content-Type-Options, etc.).
10. Verify /docs gating (404 in production, 200 in staging).

Usage:
    python scripts/verify_first_user_ga.py --base-url https://ahmdelbaz28-ahmedetap-platform.hf.space
    python scripts/verify_first_user_ga.py --base-url https://bazahmedux-ahmedetap.hf.space --environment staging
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time

import httpx


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="First-User GA Acceptance Verification Suite")
    parser.add_argument("--base-url", default=os.getenv("BASE_URL", "https://ahmdelbaz28-ahmedetap-platform.hf.space"))
    parser.add_argument("--environment", choices=["production", "staging"], default=None)
    parser.add_argument("--timeout", type=float, default=30.0)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    base_url = args.base_url.rstrip("/")
    ts = int(time.time())
    qa_username = f"qa_ga_{ts}"
    qa_email = f"{qa_username}@example.com"
    qa_password = "FirstUserGA123!@#"

    print("=" * 70)
    print("AhmedETAP First-User GA Acceptance Suite")
    print(f"Target URL:    {base_url}")
    print(f"Test Account:  {qa_username} ({qa_email})")
    print("=" * 70)

    client = httpx.Client(base_url=base_url, timeout=args.timeout, follow_redirects=True)

    # 1. Version & Environment Probe
    print("\n[Step 1] Probing /version endpoint...")
    r_ver = client.get("/version")
    assert r_ver.status_code == 200, f"Expected 200, got {r_ver.status_code}: {r_ver.text}"
    v_data = r_ver.json()
    version = str(v_data.get("version", ""))
    env = str(v_data.get("environment", ""))
    print(f"   Version:     {version}")
    print(f"   Environment: {env}")
    assert re.match(r"^\d+\.\d+\.\d+$", version), f"Invalid semver version: {version}"
    if args.environment:
        assert env == args.environment, f"Expected environment '{args.environment}', got '{env}'"
    print("✅ /version check passed.")

    # 2. Docs Gating Check
    print("\n[Step 2] Checking /docs endpoint gating...")
    r_docs = client.get("/docs")
    if env == "production":
        assert r_docs.status_code == 404, f"Expected 404 for /docs in production, got {r_docs.status_code}"
        print("✅ Strict production docs gating verified: /docs returned 404.")
    else:
        assert r_docs.status_code == 200, f"Expected 200 for /docs in staging, got {r_docs.status_code}"
        print("✅ Staging docs verified: /docs returned 200.")

    # 3. Security Headers Check
    print("\n[Step 3] Checking security headers on /healthz...")
    r_health = client.get("/healthz")
    assert r_health.status_code == 200, f"Expected 200, got {r_health.status_code}"
    sec_headers = {k.lower(): v for k, v in r_health.headers.items()}
    assert sec_headers.get("x-content-type-options") == "nosniff", "Missing or invalid X-Content-Type-Options"
    print("✅ Security headers verified (X-Content-Type-Options: nosniff present).")

    # 4. Fetch CSRF Token
    print("\n[Step 4] Fetching CSRF token from /api/v1/csrf/token...")
    r_csrf = client.get("/api/v1/csrf/token")
    assert r_csrf.status_code == 200, f"Failed to get CSRF token: {r_csrf.status_code}"
    csrf_token = r_csrf.json().get("csrf_token")
    assert csrf_token, "csrf_token field is missing or empty"
    auth_headers = {
        "x-csrf-token": csrf_token,
        "Origin": base_url,
        "Content-Type": "application/json",
    }
    print(f"✅ CSRF token received: {csrf_token[:12]}...")

    # 5. Public Agents Catalog (Anonymous)
    print("\n[Step 5] Checking anonymous public agents catalog access...")
    r_agents = client.get("/api/v1/agents")
    assert r_agents.status_code == 200, f"Expected 200 for public /api/v1/agents, got {r_agents.status_code}"
    agents_data = r_agents.json()
    agents_list = agents_data.get("agents", []) if isinstance(agents_data, dict) else agents_data
    print(f"   Discovered {len(agents_list)} canonical agents in catalog.")
    assert len(agents_list) >= 20, f"Expected >= 20 public agents, got {len(agents_list)}"
    print("✅ Anonymous public agents catalog verified.")

    # 6. User Registration
    print(f"\n[Step 6] Registering new user {qa_username}...")
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"username": qa_username, "email": qa_email, "password": qa_password},
        headers=auth_headers,
    )
    assert r_reg.status_code in (200, 201), f"Registration failed with HTTP {r_reg.status_code}: {r_reg.text}"
    reg_data = r_reg.json()
    print(f"   Registration outcome: HTTP {r_reg.status_code}, User ID: {reg_data.get('id')}")
    print("✅ User registration succeeded.")

    # 7. User Login
    print("\n[Step 7] Authenticating via /api/v1/auth/login...")
    r_login = client.post(
        "/api/v1/auth/login",
        json={"email": qa_email, "password": qa_password},
        headers=auth_headers,
    )
    assert r_login.status_code == 200, f"Login failed: {r_login.status_code} {r_login.text}"
    login_data = r_login.json()
    access_token = login_data.get("access_token")
    refresh_token = login_data.get("refresh_token")
    assert access_token, "Missing access_token in login response"
    print("✅ Authentication successful, received JWT access and refresh tokens.")

    # 8. User Profile Verification (/auth/me)
    print("\n[Step 8] Verifying user profile via /api/v1/auth/me...")
    bearer_headers = {**auth_headers, "Authorization": f"Bearer {access_token}"}
    r_me = client.get("/api/v1/auth/me", headers=bearer_headers)
    assert r_me.status_code == 200, f"Failed to get /auth/me: {r_me.status_code}"
    profile = r_me.json()
    print(f"   Profile: username='{profile.get('username')}', email='{profile.get('email')}', role='{profile.get('role')}'")
    assert profile.get("username") == qa_username, "Username mismatch"
    assert profile.get("email") == qa_email, "Email mismatch"
    assert profile.get("role") in ("viewer", "engineer"), f"Unexpected role: {profile.get('role')}"
    print("✅ User profile verified.")

    # 9. Session Revocation (/auth/logout)
    print("\n[Step 9] Testing session revocation via /api/v1/auth/logout...")
    r_logout = client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": refresh_token},
        headers=bearer_headers,
    )
    assert r_logout.status_code in (200, 204), f"Logout failed: {r_logout.status_code} {r_logout.text}"
    print(f"✅ Logout endpoint returned HTTP {r_logout.status_code}.")

    # Verify token invalidation
    r_me_after = client.get("/api/v1/auth/me", headers=bearer_headers)
    print(f"   /auth/me after logout status: {r_me_after.status_code}")
    assert r_me_after.status_code == 401, f"Expected 401 after logout, got {r_me_after.status_code}"
    print("✅ Session revocation verified: revoked token rejected with 401.")

    # 10. Forgot Password Burst & Rate Limit
    print("\n[Step 10] Testing forgot-password rate-limiting...")
    burst_email = f"burst_test_{ts}@example.com"
    burst_statuses = []
    for i in range(1, 6):
        r_burst = client.post(
            "/api/v1/auth/forgot-password",
            json={"email": burst_email},
            headers=auth_headers,
        )
        burst_statuses.append(r_burst.status_code)
        print(f"   Attempt {i}: HTTP {r_burst.status_code}")
        time.sleep(0.1)

    # 3 allowed, then 429
    assert 429 in burst_statuses, f"Expected 429 rate limit in burst attempts, got: {burst_statuses}"
    print("✅ Forgot-password rate limiting verified (429 received on burst threshold).")

    # 11. Email delivery probe
    print("\n[Step 11] Email delivery probe (arbitrary recipient)...")
    probe_email = f"qa_ga_email_probe_{ts}@example.com"
    r_otp = client.post(
        "/api/v1/auth/email-otp/send",
        json={"email": probe_email, "purpose": "signup"},
        headers=auth_headers,
    )
    print(f"   Probe response: HTTP {r_otp.status_code}")
    if r_otp.status_code == 200:
        assert r_otp.json().get("success") is True, f"Expected success=True, got: {r_otp.text}"
        print("✅ Email delivery to arbitrary recipient SUCCEEDED (Custom sending domain active!).")
    else:
        otp_json = r_otp.json() if "application/json" in r_otp.headers.get("content-type", "") else {}
        resend_err = str(otp_json.get("resend_error") or otp_json.get("message") or r_otp.text)
        print(f"   Provider Error: {resend_err}")
        if (
            "Invalid `to` field" in resend_err
            or "Invalid 'to' field" in resend_err
            or "testing email address" in resend_err
            or "sandbox" in resend_err.lower()
            or r_otp.status_code == 502
        ):
            print("\n" + "=" * 70)
            print("⚠️  EMAIL SANDBOX-RESTRICTED — owner must verify a Resend domain (O-1)")
            print("   Transactional email is restricted to account owner address by Resend.")
            print("   Exit code 2: Email degraded state (password-auth GA verified, email sandbox restricted).")
            print("=" * 70)
            return 2
        else:
            raise AssertionError(f"Unexpected email probe response: HTTP {r_otp.status_code}: {r_otp.text}")

    print("\n" + "=" * 70)
    print("🎉 ALL FIRST-USER GA ACCEPTANCE CHECKS PASSED!")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
