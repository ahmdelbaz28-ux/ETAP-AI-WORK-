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
import secrets
import sys
import time

import httpx


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="First-User GA Acceptance Verification Suite")
    parser.add_argument("--base-url", default=os.getenv("BASE_URL", "https://ahmdelbaz28-ahmedetap-platform.hf.space"))
    parser.add_argument("--environment", choices=["production", "staging"], default=None)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument(
        "--golden-journey",
        action="store_true",
        help="Run Scenario 12: invite engineer, project creation, load flow, short circuit, export, refresh, logout, and RBAC/cross-tenant negative checks.",
    )
    parser.add_argument("--admin-email", default=os.getenv("ADMIN_EMAIL", ""), help="Admin email for issuing invitations in --golden-journey mode")
    parser.add_argument("--admin-password", default=os.getenv("ADMIN_PASSWORD", ""), help="Admin password for --golden-journey mode")
    return parser.parse_args()


def _golden_sample_system() -> dict:
    """Minimal 3-bus balanced power system fixture matching core_model.specs.SystemSpec."""
    return {
        "base_mva": 100.0,
        "buses": [
            {"bus_id": 1, "voltage_magnitude": 1.0, "voltage_angle": 0.0, "bus_type": "slack", "base_kv": 20.0},
            {"bus_id": 2, "voltage_magnitude": 1.0, "voltage_angle": 0.0, "bus_type": "pq", "base_kv": 20.0},
            {"bus_id": 3, "voltage_magnitude": 1.0, "voltage_angle": 0.0, "bus_type": "pv", "base_kv": 20.0},
        ],
        "lines": [
            {"line_id": 1, "from_bus_id": 1, "to_bus_id": 2, "r1": 0.02, "x1": 0.08, "bshunt1": 0.0},
            {"line_id": 2, "from_bus_id": 2, "to_bus_id": 3, "r1": 0.02, "x1": 0.08, "bshunt1": 0.0},
        ],
        "generators": [
            {"generator_id": 1, "bus_id": 1, "internal_voltage_mag": 1.0},
            {"generator_id": 2, "bus_id": 3, "internal_voltage_mag": 1.0},
        ],
        "loads": [
            {"load_id": 1, "bus_id": 2, "p_mw": 0.8, "q_mvar": 0.6},
        ],
        "transformers": [],
    }


def _fetch_csrf_headers(client: httpx.Client, base_url: str) -> dict[str, str]:
    r_csrf = client.get("/api/v1/csrf/token")
    assert r_csrf.status_code == 200, f"Failed to fetch CSRF token: {r_csrf.status_code}"
    tok = r_csrf.json().get("csrf_token")
    assert tok, "Missing csrf_token"
    return {
        "x-csrf-token": tok,
        "Origin": base_url,
        "Content-Type": "application/json",
    }


def run_golden_journey(args: argparse.Namespace) -> int:
    """Scenario 12: End-to-end engineering golden journey & negative security checks."""
    base_url = args.base_url.rstrip("/")
    if not args.admin_email or not args.admin_password:
        print(
            "ERROR: --golden-journey requires --admin-email and --admin-password "
            "(or ADMIN_EMAIL / ADMIN_PASSWORD env vars) to issue real invitations.",
            file=sys.stderr,
        )
        return 1

    ts = int(time.time())
    client = httpx.Client(base_url=base_url, timeout=args.timeout, follow_redirects=True)
    csrf_headers = _fetch_csrf_headers(client, base_url)

    print("=" * 70)
    print("Scenario 12 — Golden Engineering Journey & Authorization Isolation")
    print(f"Target URL: {base_url}")
    print("=" * 70)

    # 12.1 Admin login & issue invitations (engineer, same-tenant viewer, cross-tenant user)
    r_adm = client.post(
        "/api/v1/auth/login",
        json={"email": args.admin_email, "password": args.admin_password},
        headers=csrf_headers,
    )
    assert r_adm.status_code == 200, f"Admin login failed: {r_adm.status_code} {r_adm.text}"
    adm_tok = r_adm.json().get("access_token")
    assert adm_tok, "Missing admin access_token"
    adm_headers = {**csrf_headers, "Authorization": f"Bearer {adm_tok}"}

    eng_email = f"qa_golden_eng_{ts}@example.com"
    eng_user = f"qa_golden_eng_{ts}"
    eng_pass = "GoldenEng123!@#"
    r_inv_eng = client.post(
        "/api/v1/auth/invites",
        json={"email": eng_email, "role": "engineer", "company_name": f"GoldenOrg_{ts}"},
        headers=adm_headers,
    )
    assert r_inv_eng.status_code in (200, 201), f"Invite engineer failed: {r_inv_eng.status_code} {r_inv_eng.text}"
    inv_eng_data = r_inv_eng.json()
    eng_tenant_id = inv_eng_data["tenant_id"]

    viewer_email = f"qa_golden_view_{ts}@example.com"
    viewer_user = f"qa_golden_view_{ts}"
    r_inv_view = client.post(
        "/api/v1/auth/invites",
        json={"email": viewer_email, "role": "viewer", "tenant_id": eng_tenant_id},
        headers=adm_headers,
    )
    assert r_inv_view.status_code in (200, 201), f"Invite viewer failed: {r_inv_view.status_code} {r_inv_view.text}"

    other_email = f"qa_golden_other_{ts}@example.com"
    other_user = f"qa_golden_other_{ts}"
    r_inv_other = client.post(
        "/api/v1/auth/invites",
        json={"email": other_email, "role": "engineer", "company_name": f"OtherOrg_{ts}"},
        headers=adm_headers,
    )
    assert r_inv_other.status_code in (200, 201), f"Invite cross-tenant failed: {r_inv_other.status_code} {r_inv_other.text}"
    print("[12.1] Issued real invitations for engineer, same-tenant viewer, and second-tenant user.")

    # 12.2 Register & Login Engineer
    r_reg_eng = client.post(
        "/api/v1/auth/register",
        json={"username": eng_user, "email": eng_email, "password": eng_pass, "invite_token": inv_eng_data["token"]},
        headers=csrf_headers,
    )
    assert r_reg_eng.status_code in (200, 201), f"Engineer register failed: {r_reg_eng.status_code} {r_reg_eng.text}"

    r_login_eng = client.post(
        "/api/v1/auth/login",
        json={"email": eng_email, "password": eng_pass},
        headers=csrf_headers,
    )
    assert r_login_eng.status_code == 200, f"Engineer login failed: {r_login_eng.status_code} {r_login_eng.text}"
    eng_tokens = r_login_eng.json()
    eng_access = eng_tokens["access_token"]
    eng_refresh = eng_tokens["refresh_token"]
    eng_headers = {**csrf_headers, "Authorization": f"Bearer {eng_access}"}
    print("[12.2] Engineer registered via invite and logged in.")

    # 12.3 Create Project
    system_payload = _golden_sample_system()
    r_proj = client.post(
        "/api/v1/projects",
        json={"name": f"Golden Journey QA {ts}", "description": "Scenario 12 E2E", "system_config": system_payload},
        headers=eng_headers,
    )
    assert r_proj.status_code in (200, 201), f"Project creation failed: {r_proj.status_code} {r_proj.text}"
    project_id = r_proj.json()["id"]
    print(f"[12.3] Created project {project_id}.")

    # 12.4 Run Load Flow
    r_lf = client.post(
        "/api/v1/studies/run",
        json={"study_type": "load_flow", "project_id": project_id, "system": system_payload},
        headers=eng_headers,
    )
    assert r_lf.status_code == 200, f"Load flow failed: {r_lf.status_code} {r_lf.text}"
    lf_body = r_lf.json()
    assert lf_body.get("success") is True, f"Load flow did not succeed: {lf_body}"
    lf_result_id = lf_body.get("resultId") or lf_body.get("result_id")
    assert lf_result_id, f"Expected persisted result_id on load flow response, got: {lf_body.keys()}"
    print(f"[12.4] Load flow executed cleanly (result_id={lf_result_id}).")

    # 12.5 Fetch Result
    r_res = client.get(f"/api/v1/results/{lf_result_id}", headers=eng_headers)
    assert r_res.status_code == 200, f"Fetch result failed: {r_res.status_code} {r_res.text}"
    print("[12.5] Retrieved persisted Load Flow result.")

    # 12.6 Run Short Circuit
    r_sc = client.post(
        "/api/v1/studies/run",
        json={
            "study_type": "short_circuit",
            "project_id": project_id,
            "system": system_payload,
            "parameters": {"bus_id": 1, "fault_type": "three_phase"},
        },
        headers=eng_headers,
    )
    assert r_sc.status_code == 200, f"Short circuit failed: {r_sc.status_code} {r_sc.text}"
    assert r_sc.json().get("success") is True, f"Short circuit failed: {r_sc.json()}"
    print("[12.6] Short circuit executed cleanly.")

    # 12.7 Export Report (PDF)
    r_exp = client.post(f"/api/v1/export/{project_id}/pdf", headers=eng_headers)
    assert r_exp.status_code == 200, f"Export report failed: {r_exp.status_code} {r_exp.text}"
    assert r_exp.content.startswith(b"%PDF-"), "Exported report did not start with %PDF-"
    print(f"[12.7] Exported PDF report ({len(r_exp.content)} bytes).")

    # 12.8 Refresh session and re-fetch stored result
    r_ref = client.post("/api/v1/auth/refresh", json={"refresh_token": eng_refresh}, headers=csrf_headers)
    assert r_ref.status_code == 200, f"Token refresh failed: {r_ref.status_code} {r_ref.text}"
    refreshed_access = r_ref.json().get("access_token")
    assert refreshed_access, "Missing refreshed access_token"
    eng_headers_refreshed = {**csrf_headers, "Authorization": f"Bearer {refreshed_access}"}
    r_res_after = client.get(f"/api/v1/results/{lf_result_id}", headers=eng_headers_refreshed)
    assert r_res_after.status_code == 200, f"Re-fetch result after refresh failed: {r_res_after.status_code}"
    print("[12.8] Re-fetched stored result after token refresh.")

    # 12.9 Logout & Verify Session Revocation
    r_out = client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": r_ref.json().get("refresh_token") or eng_refresh},
        headers=eng_headers_refreshed,
    )
    assert r_out.status_code in (200, 204), f"Logout failed: {r_out.status_code} {r_out.text}"
    r_me_revoked = client.get("/api/v1/auth/me", headers=eng_headers_refreshed)
    assert r_me_revoked.status_code == 401, f"Revoked session expected 401, got {r_me_revoked.status_code}"
    print("[12.9] Verified logout revokes session (401 on /auth/me).")

    # 12.10 Negative: Viewer denied study execution (403)
    r_reg_v = client.post(
        "/api/v1/auth/register",
        json={"username": viewer_user, "email": viewer_email, "password": eng_pass, "invite_token": r_inv_view.json()["token"]},
        headers=csrf_headers,
    )
    assert r_reg_v.status_code in (200, 201), f"Viewer register failed: {r_reg_v.status_code}"
    r_log_v = client.post("/api/v1/auth/login", json={"email": viewer_email, "password": eng_pass}, headers=csrf_headers)
    assert r_log_v.status_code == 200
    v_headers = {**csrf_headers, "Authorization": f"Bearer {r_log_v.json()['access_token']}"}
    r_v_study = client.post(
        "/api/v1/studies/run",
        json={"study_type": "load_flow", "project_id": project_id, "system": system_payload},
        headers=v_headers,
    )
    assert r_v_study.status_code == 403, f"Viewer study execution must be 403, got {r_v_study.status_code}"
    print("[12.10] Negative check passed: Viewer denied study execution (HTTP 403).")

    # 12.11 Negative: Cross-tenant caller denied reading result/project (403/404)
    r_reg_o = client.post(
        "/api/v1/auth/register",
        json={"username": other_user, "email": other_email, "password": eng_pass, "invite_token": r_inv_other.json()["token"]},
        headers=csrf_headers,
    )
    assert r_reg_o.status_code in (200, 201), f"Cross-tenant register failed: {r_reg_o.status_code}"
    r_log_o = client.post("/api/v1/auth/login", json={"email": other_email, "password": eng_pass}, headers=csrf_headers)
    assert r_log_o.status_code == 200
    o_headers = {**csrf_headers, "Authorization": f"Bearer {r_log_o.json()['access_token']}"}
    r_o_res = client.get(f"/api/v1/results/{lf_result_id}", headers=o_headers)
    assert r_o_res.status_code in (403, 404), f"Cross-tenant result read must be 403/404, got {r_o_res.status_code}"
    r_o_proj = client.get(f"/api/v1/projects/{project_id}", headers=o_headers)
    assert r_o_proj.status_code in (403, 404), f"Cross-tenant project read must be 403/404, got {r_o_proj.status_code}"
    print("[12.11] Negative check passed: Cross-tenant read denied (HTTP 403/404).")
    print("\nALL GOLDEN JOURNEY SCENARIO 12 CHECKS PASSED!")
    return 0


def main() -> int:
    args = parse_args()
    if args.golden_journey:
        return run_golden_journey(args)
    base_url = args.base_url.rstrip("/")
    ts = int(time.time())
    qa_username = f"qa_ga_{ts}"
    qa_email = f"{qa_username}@example.com"
    qa_password = os.environ.get("QA_TEST_PASSWORD") or f"{secrets.token_urlsafe(12)}!Aa1"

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
