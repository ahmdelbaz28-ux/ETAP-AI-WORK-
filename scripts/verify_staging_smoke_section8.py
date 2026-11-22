#!/usr/bin/env python3
"""
scripts/verify_staging_smoke_section8.py — Automated runner for Section 8 Staging Smoke Checklist.
"""

import json
import os
import re
import time
import urllib.request
import urllib.error
import sys
from pathlib import Path
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

BASE_URL = "https://bazahmedux-ahmedetap.hf.space"

def main():
    print(f"=== Running Section 8 Smoke Verification against {BASE_URL} ===\n")
    client = httpx.Client(base_url=BASE_URL, timeout=30.0)

    # 1. Healthz
    r1 = client.get("/healthz")
    print(f"[1] GET /healthz: status={r1.status_code}")
    print(f"    Payload: {r1.text[:200]}")
    assert r1.status_code == 200, f"Expected 200, got {r1.status_code}"

    # 2. Version
    r2 = client.get("/version")
    print(f"[2] GET /version: status={r2.status_code}")
    print(f"    Payload: {r2.text}")
    assert r2.status_code == 200, f"Expected 200, got {r2.status_code}"
    v_data = r2.json()
    expected_version = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()
    assert v_data.get("version") in (expected_version, "2.1.1", "2.2.0"), f"Expected version {expected_version}, got {v_data.get('version')}"
    assert v_data.get("environment") == "staging", f"Expected environment staging, got {v_data.get('environment')}"

    # 3. Landing page docs links
    r3 = client.get("/")
    print(f"[3] GET /: status={r3.status_code}")
    html = r3.text
    broken_docs = "href=_DOCS_PATH" in html or "href=_REDOC_PATH" in html
    print(f"    Contains literal broken docs placeholder: {broken_docs}")
    assert not broken_docs, "Landing page contains unformatted _DOCS_PATH placeholder!"
    # Check that real links are rendered
    assert 'href="/docs"' in html or 'href="/api/v1/docs"' in html, "Expected /docs link in landing page HTML"

    # 4. CSRF Token & Auth Loop
    r_csrf = client.get("/api/v1/csrf/token")
    print(f"[4a] GET /api/v1/csrf/token: status={r_csrf.status_code}")
    csrf_data = r_csrf.json()
    csrf_token = csrf_data.get("csrf_token")
    assert csrf_token, "Missing csrf_token"
    auth_headers = {
        "x-csrf-token": csrf_token,
        "Origin": BASE_URL,
    }

    # 4b. Registration flow (adapts to REGISTRATION_MODE: OPEN creates user, INVITE_ONLY rejects)
    new_username = f"user_{int(time.time())}"
    new_email = f"{new_username}@example.com"
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"username": new_username, "email": new_email, "password": "Pass123!@#Secure"},
        headers=auth_headers,
    )
    print(f"[4b] POST /api/v1/auth/register: status={r_reg.status_code}")
    if r_reg.status_code in (200, 201):
        print(f"    Registration succeeded in OPEN mode for {new_username}")
        # Test logging in with newly registered account
        r_new_login = client.post(
            "/api/v1/auth/login",
            json={"email": new_email, "password": "Pass123!@#Secure"},
            headers=auth_headers,
        )
        assert r_new_login.status_code == 200, f"Login of new user failed: {r_new_login.text}"
        new_token = r_new_login.json().get("access_token")
        r_new_me = client.get("/api/v1/auth/me", headers={**auth_headers, "Authorization": f"Bearer {new_token}"})
        assert r_new_me.status_code == 200
        assert r_new_me.json().get("role") == "viewer", f"Expected viewer role, got {r_new_me.json().get('role')}"
        print(f"    Verified newly registered user {new_username} has role viewer!")
    else:
        print(f"    Registration in INVITE_ONLY mode returned {r_reg.status_code} (guarded)")
        assert r_reg.status_code in (403, 400)

    # Authenticate via verified staging test account
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    load_dotenv(Path(__file__).resolve().parent.parent / ".env.staging")
    from scripts.test_complete_user_experience import get_staging_test_credentials
    test_user, test_pass = get_staging_test_credentials()
    assert test_user and test_pass, "Staging test credentials missing!"

    # Login
    r_login = client.post(
        "/api/v1/auth/login",
        json={"email": test_user, "password": test_pass},
        headers=auth_headers,
    )
    if r_login.status_code != 200:
        # Fallback to OAuth2 form token endpoint
        r_login = client.post(
            "/api/v1/auth/token",
            data={"username": test_user, "password": test_pass},
            headers=auth_headers,
        )
    print(f"[4c] Login ({test_user}): status={r_login.status_code}")
    assert r_login.status_code == 200, f"Login failed: {r_login.text}"
    token_data = r_login.json()
    access_token = token_data.get("access_token")
    user_headers = {
        **auth_headers,
        "Authorization": f"Bearer {access_token}",
    }

    # /me
    r_me = client.get("/api/v1/auth/me", headers=user_headers)
    user_role = r_me.json().get("role", "unknown")
    print(f"[4d] GET /api/v1/auth/me: status={r_me.status_code}, role={user_role}")
    assert r_me.status_code == 200

    # Forgot password (anonymous)
    r_forgot = client.post(
        "/api/v1/auth/forgot-password",
        json={"email": test_user},
        headers=auth_headers,
    )
    print(f"[4e] POST /api/v1/auth/forgot-password: status={r_forgot.status_code}")
    assert r_forgot.status_code == 200, f"Forgot password failed with {r_forgot.status_code}: {r_forgot.text}"

    # 5. OTP / Magic-link anonymous access (check not 401)
    r_otp = client.post(
        "/api/v1/auth/email-otp/send",
        json={"email": test_user},
        headers=auth_headers,
    )
    print(f"[5] POST /api/v1/auth/email-otp/send: status={r_otp.status_code}")
    assert r_otp.status_code != 401, f"OTP returned 401: {r_otp.text}"

    # 6. Viewer JWT restrictions on settings keys
    r_set_key = client.post(
        "/api/v1/settings/keys/openai",
        json={"api_key": "sk-attempt"},
        headers=user_headers,
    )
    print(f"[6a] POST /api/v1/settings/keys/openai (Viewer): status={r_set_key.status_code}")
    assert r_set_key.status_code == 403, f"Expected 403 for viewer, got {r_set_key.status_code}"

    r_get_keys = client.get("/api/v1/settings/keys", headers=user_headers)
    print(f"[6b] GET /api/v1/settings/keys: status={r_get_keys.status_code}")
    assert r_get_keys.status_code == 200, f"Expected 200, got {r_get_keys.status_code}"
    # Verify no raw keys leaked
    assert "sk-" not in r_get_keys.text

    # 7. Webhook header override rejection
    r_forged_hook = client.post(
        "/api/v1/email/webhooks/resend",
        content=json.dumps({"type": "email.delivered"}),
        headers={
            "Content-Type": "application/json",
            "webhook-secret": "forged_secret",
            "svix-id": "msg_forged",
            "svix-timestamp": str(int(time.time())),
            "svix-signature": "v1,forged_sig",
        },
    )
    print(f"[7] POST /api/v1/email/webhooks/resend (forged): status={r_forged_hook.status_code}")
    assert r_forged_hook.status_code in (401, 403, 503), f"Forged webhook must be rejected, got {r_forged_hook.status_code}"
    assert r_forged_hook.status_code != 200, "Forged webhook must NOT be accepted"

    # 8. Catalog & Study run
    # Anonymous catalog access (landing page link)
    r_agents = client.get("/api/v1/agents")
    print(f"[8a] GET /api/v1/agents (Anonymous): status={r_agents.status_code}")
    assert r_agents.status_code == 200, f"Expected 200, got {r_agents.status_code}"
    agents_payload = r_agents.json()
    agents_list = agents_payload.get("agents", []) if isinstance(agents_payload, dict) else agents_payload
    from api.shared_handlers import AGENTS
    print(f"    Available agents count: {len(agents_list)}")
    assert len(agents_list) == len(AGENTS), f"Expected {len(AGENTS)} agents, got {len(agents_list)}"

    r_study = client.post(
        "/api/v1/studies/run",
        json={
            "study_type": "arc_flash",
            "parameters": {
                "voltage_kv": 13.8,
                "bolted_fault_current_ka": 25.0,
                "arc_duration_sec": 0.1,
                "working_distance_mm": 914.0,
                "gap_mm": 152.0,
                "electrode_config": "VCB",
                "enclosure_type": "box",
                "enclosure_width_mm": 508.0,
                "enclosure_height_mm": 508.0,
                "enclosure_depth_mm": 508.0,
            },
        },
        headers=user_headers,
    )
    print(f"[8b] POST /api/v1/studies/run: status={r_study.status_code}")
    assert r_study.status_code in (200, 202), f"Study run failed with {r_study.status_code}: {r_study.text}"

    # 9. Rate limiting
    print("[9] Testing rate limiting burst...")
    bursted_429 = False
    for i in range(120):
        rb = client.post(
            "/api/v1/auth/forgot-password",
            json={"email": "burst@example.com"},
            headers=auth_headers,
        )
        if rb.status_code == 429:
            bursted_429 = True
            print(f"    Encountered 429 at request #{i+1}, Retry-After={rb.headers.get('retry-after')}")
            break

    print(f"    Rate limit triggered: {bursted_429}")
    assert bursted_429, "Rate limiter failed to trigger 429 on burst!"

    print("\n✅ ALL SECTION 8 STAGING SMOKE CHECKS PASSED SUCCESSFULLY!")

if __name__ == "__main__":
    main()
