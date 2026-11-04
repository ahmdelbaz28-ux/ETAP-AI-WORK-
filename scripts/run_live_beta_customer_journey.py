#!/usr/bin/env python3
"""
scripts/run_live_beta_customer_journey.py — Live Staging External Customer Onboarding Journey.

Executes the complete, authoritative external customer journey against the live Staging
environment (Worker Proxy: https://ahmedetap-staging-proxy.ahmedetap.workers.dev
and Vercel Frontend: https://etap-ai-work-staging.vercel.app):

1. Administrator (admin@ahmedetap.internal) issues an invitation for a brand new customer identity.
2. Verify Invitation Token Protection:
   - Database/API stores only SHA-256 hash.
   - Plaintext token never exposed in listings or logged in full.
   - Invite URL uses URL fragment transport (#invite_token=...) so edge proxies never log the token.
3. Customer completes registration via the actual staging React UI:
   - Opens staging registration page in headless browser.
   - Verifies authorized email is prefilled and locked (read-only).
   - Enters full name, password, confirms, and submits form.
4. Customer logs in and obtains JWT tokens.
5. Account verified to belong to dedicated isolated tenant.
6. Customer creates a study project within their isolated tenant.
7. Customer executes canonical Load Flow study through ExecutionOrchestrator.
8. Customer verifies genuine numerical convergence and voltage profile.
9. Exact study result persistence verified (GET /api/v1/results/{result_id}):
   - record.id == response.result_id
   - record.project_id == customer_project_id
   - record.tenant_id == customer_profile.tenant_id
   - record.study_type == "load_flow"
10. Customer verifies real-time Chat / SSE stream (FAIL-CLOSED):
    - Non-200 -> failure.
    - Zero content chunks -> failure.
    - Missing [DONE] terminal event -> failure.
    - Timestamps prove genuine incremental delivery span.
    - ETAP Expert endpoint HTTP 200 -> failure if non-200.
11. Arc Flash capability verified with mandatory NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL disclaimer.
12. Direct-ID Negative Cross-Tenant Isolation:
    - Sentinel tenant & project/result created.
    - Customer A attempts access to foreign project and result -> strictly 404 on Worker & Direct HF.
    - Customer A still has access to own project and result (200).
13. Invitation Simultaneous Redemption Atomicity:
    - Competing concurrent registrations tested; exactly one succeeds.
14. Customer logs out with durable server-side revocation.
15. Previously revoked JWT is rejected with HTTP 401.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import os
import pathlib
import sys
import time
import uuid
from typing import Any, Dict

import httpx

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

STAGING_WORKER = "https://ahmedetap-staging-proxy.ahmedetap.workers.dev"
STAGING_DIRECT_HF = "https://bazahmedux-ahmedetap.hf.space"
STAGING_FRONTEND = "https://etap-ai-work-staging.vercel.app"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AhmedETAP-BetaCustomer/1.0"


def get_admin_password() -> str:
    pw_path = pathlib.Path(os.environ.get("USERPROFILE", ""), ".staging_test_pw")
    if pw_path.exists():
        return pw_path.read_text().strip()
    return os.environ.get("STAGING_ADMIN_PASSWORD", "")


async def register_customer_via_playwright(
    frontend_base: str,
    raw_invite_token: str,
    customer_email: str,
    customer_username: str,
    customer_password: str,
) -> bool:
    from playwright.async_api import async_playwright

    print("  [+] Launching headless browser for real invitation UI registration...")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()

        # URL fragment transport: #invite_token=...&email=...
        # Never log or print the raw token!
        reg_url = f"{frontend_base}/register#invite_token={raw_invite_token}&email={customer_email}"
        print(f"  [+] Navigating to {frontend_base}/register#[REDACTED_INVITATION_FRAGMENT]")
        await page.goto(reg_url, wait_until="networkidle")

        # 1. Verify invitation active badge is rendered
        invite_badge = page.locator('[data-testid="invite-active-badge"]')
        await invite_badge.wait_for(state="visible", timeout=20000)
        badge_text = await invite_badge.inner_text()
        print(f"  [+] UI confirmed invitation active: {badge_text.splitlines()[0]}")

        # 2. Verify email input is prefilled and locked
        email_input = page.locator('#register-email')
        await email_input.wait_for(state="visible", timeout=10000)
        prefilled_val = await email_input.input_value()
        assert prefilled_val == customer_email, f"Email mismatch in UI! Expected {customer_email}, got {prefilled_val}"
        is_readonly = await email_input.get_attribute("readonly") is not None
        assert is_readonly, "Authorized invitation email field MUST be locked (readonly=True) in UI!"
        print(f"  [+] Verified email input is prefilled with '{customer_email}' and LOCKED (readonly=True)")

        # 3. Fill in name, password, confirm password
        name_input = page.locator('#register-name')
        await name_input.fill(customer_username)
        pwd_input = page.locator('#register-password')
        await pwd_input.fill(customer_password)
        cpwd_input = page.locator('#register-confirm-password')
        await cpwd_input.fill(customer_password)

        # 4. Click Submit
        submit_btn = page.locator('button[type="submit"]')
        await submit_btn.click()

        # 5. Wait for navigation to dashboard or token store
        await page.wait_for_url("**/dashboard", timeout=25000)
        print("  [+] UI registration succeeded, browser navigated to /dashboard")

        await browser.close()
        return True


def test_invitation_atomicity(
    client: httpx.Client,
    admin_token: str,
    csrf_token: str,
    unique_suffix: str,
) -> None:
    print("\n[STEP 13] Testing Simultaneous Invitation Redemption Atomicity...")
    atomic_email = f"atomic_{unique_suffix}@acme-grid.com"
    inv_resp = client.post(
        "/api/v1/auth/invites",
        json={"email": atomic_email, "role": "engineer", "company_name": f"Atomic Test ({unique_suffix})"},
        headers={"Authorization": f"Bearer {admin_token}", "X-CSRF-Token": csrf_token},
    )
    assert inv_resp.status_code == 201, f"Failed to create atomic invite: {inv_resp.text}"
    atomic_raw_token = inv_resp.json()["token"]

    def _attempt_reg(tag: str):
        with httpx.Client(base_url=STAGING_WORKER, headers={"User-Agent": USER_AGENT}, timeout=30.0) as c:
            c_csrf = c.get("/api/v1/csrf/token").json()["csrf_token"]
            return c.post(
                "/api/v1/auth/register",
                json={
                    "username": f"user_{tag}",
                    "email": atomic_email,
                    "password": f"SecureAtomic2026!_{tag}",
                    "invite_token": atomic_raw_token,
                },
                headers={"X-CSRF-Token": c_csrf},
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(_attempt_reg, f"req1_{unique_suffix}")
        f2 = executor.submit(_attempt_reg, f"req2_{unique_suffix}")
        r1 = f1.result()
        r2 = f2.result()

    statuses = [r1.status_code, r2.status_code]
    print(f"  [+] Simultaneous redemption responses: {statuses}")
    assert statuses.count(201) == 1, f"Exactly one request must succeed with 201, got {statuses}"
    assert any(s in (400, 403, 409) for s in statuses), f"Competing request must be rejected, got {statuses}"
    print("  [+] Invitation atomicity verified: Exactly one account created; competing request rejected.")


def main() -> int:
    print("=" * 80)
    print("LIVE EXTERNAL CUSTOMER ONBOARDING JOURNEY — STAGING ACCEPTANCE (REMEDIATED)")
    print("=" * 80)

    admin_pw = get_admin_password()
    if not admin_pw:
        print("ERROR: Admin password not found in .staging_test_pw or STAGING_ADMIN_PASSWORD")
        return 1

    client = httpx.Client(base_url=STAGING_WORKER, headers={"User-Agent": USER_AGENT}, timeout=45.0)

    # -------------------------------------------------------------------------
    # STEP 1: Admin Authentication & Invitation Creation
    # -------------------------------------------------------------------------
    print("\n[STEP 1] Administrator Login & Invitation Issuance...")
    csrf_resp = client.get("/api/v1/csrf/token")
    if csrf_resp.status_code != 200:
        print(f"FAILED to fetch CSRF token: HTTP {csrf_resp.status_code}")
        return 1
    csrf_token = csrf_resp.json()["csrf_token"]

    admin_login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin@ahmedetap.internal", "password": admin_pw},
        headers={"X-CSRF-Token": csrf_token},
    )
    if admin_login_resp.status_code != 200:
        print(f"FAILED Admin login: HTTP {admin_login_resp.status_code} {admin_login_resp.text}")
        return 1
    admin_token = admin_login_resp.json()["access_token"]
    print("  [+] Admin logged in successfully (role: admin)")

    # Generate unique disposable customer identity
    unique_suffix = uuid.uuid4().hex[:8]
    customer_email = f"beta_client_{unique_suffix}@acme-grid.com"
    customer_username = f"client_{unique_suffix}"
    customer_password = f"SecureBetaCustomer2026!_{unique_suffix}"
    company_name = f"ACME Power Grid ({unique_suffix})"

    print(f"  Target new customer: {customer_email} ({company_name})")

    # Issue invitation
    invite_create_resp = client.post(
        "/api/v1/auth/invites",
        json={
            "email": customer_email,
            "role": "engineer",
            "company_name": company_name,
        },
        headers={"Authorization": f"Bearer {admin_token}", "X-CSRF-Token": csrf_token},
    )
    if invite_create_resp.status_code != 201:
        print(f"FAILED to create invitation: HTTP {invite_create_resp.status_code} {invite_create_resp.text}")
        return 1
    invite_data = invite_create_resp.json()
    raw_invite_token = invite_data["token"]
    invite_id = invite_data["id"]
    assigned_tenant_id = invite_data["tenant_id"]

    print(f"  [+] Invitation created: ID={invite_id}")
    print(f"  [+] Dedicated customer tenant provisioned: {assigned_tenant_id}")
    print("  [+] One-time invite URL created with fragment transport (token kept out of logs)")

    # -------------------------------------------------------------------------
    # STEP 2: Verify Invitation Token Security (SHA-256 Digest in Listing)
    # -------------------------------------------------------------------------
    print("\n[STEP 2] Verifying Invitation Token Protection & No Raw Leak in Listing...")
    list_invites_resp = client.get(
        "/api/v1/auth/invites",
        headers={"Authorization": f"Bearer {admin_token}", "X-CSRF-Token": csrf_token},
    )
    if list_invites_resp.status_code != 200:
        print(f"FAILED to list invitations: HTTP {list_invites_resp.status_code}")
        return 1
    invites_list = list_invites_resp.json()
    found_invite = next((inv for inv in invites_list if inv["id"] == invite_id), None)
    if not found_invite:
        print("FAILED: Newly created invitation not found in listing")
        return 1
    if "token" in found_invite and found_invite["token"]:
        print("FAILED SECURITY CHECK: Raw token leaked in invitation listing!")
        return 1
    expected_digest = hashlib.sha256(raw_invite_token.encode("utf-8")).hexdigest()
    if found_invite.get("token_preview") != f"{expected_digest[:8]}...":
        print(f"FAILED SECURITY CHECK: token_preview does not match hash preview: {found_invite.get('token_preview')}")
        return 1
    print("  [+] Plaintext token is NEVER exposed in listings (stores SHA-256 digest only)")

    # -------------------------------------------------------------------------
    # STEP 3: Customer Registration via Actual Staging UI
    # -------------------------------------------------------------------------
    print("\n[STEP 3] Customer Completing Registration via Actual Staging UI (Playwright)...")
    try:
        asyncio.run(
            register_customer_via_playwright(
                frontend_base=STAGING_FRONTEND,
                raw_invite_token=raw_invite_token,
                customer_email=customer_email,
                customer_username=customer_username,
                customer_password=customer_password,
            )
        )
    except Exception as exc:
        print(f"FAILED Customer registration via UI: {exc}")
        return 1

    # Verify atomic single-use: Reusing the same invite token must be REJECTED
    cust_client = httpx.Client(base_url=STAGING_WORKER, headers={"User-Agent": USER_AGENT}, timeout=120.0)
    cust_csrf = cust_client.get("/api/v1/csrf/token").json()["csrf_token"]
    reuse_resp = cust_client.post(
        "/api/v1/auth/register",
        json={
            "username": f"reuse_{unique_suffix}",
            "email": customer_email,
            "password": customer_password,
            "invite_token": raw_invite_token,
        },
        headers={"X-CSRF-Token": cust_csrf},
    )
    if reuse_resp.status_code != 403:
        print(f"FAILED SECURITY CHECK: Reused invitation token was not rejected! Status: {reuse_resp.status_code}")
        return 1
    print("  [+] Atomic single-use verified: Reused invitation token strictly rejected (HTTP 403)")

    # -------------------------------------------------------------------------
    # STEP 4: Customer Login & Authenticated Profile Verification
    # -------------------------------------------------------------------------
    print("\n[STEP 4] Customer Login & Tenant Identity Verification...")
    cust_login_resp = cust_client.post(
        "/api/v1/auth/login",
        json={"username": customer_email, "password": customer_password},
        headers={"X-CSRF-Token": cust_csrf},
    )
    if cust_login_resp.status_code != 200:
        print(f"FAILED Customer login: HTTP {cust_login_resp.status_code} {cust_login_resp.text}")
        return 1
    login_data = cust_login_resp.json()
    cust_access_token = login_data["access_token"]
    print("  [+] Customer logged in successfully (JWT issued)")

    cust_auth_headers = {
        "Authorization": f"Bearer {cust_access_token}",
        "X-CSRF-Token": cust_csrf,
        "Content-Type": "application/json",
    }

    me_resp = cust_client.get("/api/v1/auth/me", headers=cust_auth_headers)
    if me_resp.status_code != 200:
        print(f"FAILED to fetch customer profile: HTTP {me_resp.status_code}")
        return 1
    cust_profile = me_resp.json()
    assert cust_profile.get("tenant_id") == assigned_tenant_id, (
        f"Tenant ID mismatch! Expected {assigned_tenant_id}, got {cust_profile.get('tenant_id')}"
    )
    print(f"  [+] Profile /me: email={cust_profile['email']}, role={cust_profile['role']}")
    print(f"  [+] Verified customer tenant ID matches invitation tenant: {cust_profile.get('tenant_id')}")

    # -------------------------------------------------------------------------
    # STEP 5: Customer Creates Project in Dedicated Tenant
    # -------------------------------------------------------------------------
    print("\n[STEP 5] Customer Workspace Project Creation...")
    proj_resp = cust_client.post(
        "/api/v1/projects",
        json={
            "name": f"Substation Alpha Expansion ({unique_suffix})",
            "description": "220kV/33kV Industrial Substation Feeder Study",
        },
        headers=cust_auth_headers,
    )
    if proj_resp.status_code != 201:
        print(f"FAILED to create project: HTTP {proj_resp.status_code} {proj_resp.text}")
        return 1
    proj_data = proj_resp.json()
    customer_project_id = proj_data["id"]
    print(f"  [+] Project created: ID={customer_project_id}, Name='{proj_data['name']}'")
    print(f"  [+] Project bound to customer tenant: {proj_data.get('tenant_id')}")

    # -------------------------------------------------------------------------
    # STEP 6: Execute Canonical Load Flow Study
    # -------------------------------------------------------------------------
    print("\n[STEP 6] Customer Executing Canonical Load Flow Study...")
    from scripts.test_all_engineering_capabilities import CANONICAL_IEEE_9BUS_SYSTEM

    load_flow_payload = {
        "study_type": "load_flow",
        "project_id": customer_project_id,
        "title": "Base Case Steady-State Power Flow (IEEE 9-Bus)",
        "system": CANONICAL_IEEE_9BUS_SYSTEM,
        "parameters": {
            "max_iterations": 50,
            "tolerance": 1e-5,
        },
    }

    lf_start = time.perf_counter()
    lf_resp = cust_client.post(
        "/api/v1/studies/run",
        json=load_flow_payload,
        headers=cust_auth_headers,
    )
    lf_elapsed = time.perf_counter() - lf_start

    if lf_resp.status_code != 200:
        print(f"FAILED Load Flow study: HTTP {lf_resp.status_code} {lf_resp.text}")
        return 1

    lf_result = lf_resp.json()
    print(f"  [+] Load Flow executed in {lf_elapsed:.2f}s (HTTP 200)")
    lf_data = lf_result.get("data", {}) or lf_result.get("result", {})
    converged = lf_data.get("converged", False)
    iterations = lf_data.get("iterations", 0)
    print(f"  [+] Solver Convergence: {converged} ({iterations} iterations)")
    if not converged:
        print("FAILED: Solver failed to converge!")
        return 1

    # Print key power flow values
    buses_res = lf_data.get("bus_results", {}) or lf_data.get("buses", {})
    for b_id, b_val in list(buses_res.items())[:3]:
        v_pu = b_val.get("voltage_magnitude", b_val.get("v_mag", 0.0))
        ang = b_val.get("voltage_angle", b_val.get("v_ang", 0.0))
        print(f"    Bus {b_id}: {v_pu:.4f} p.u. ∠ {ang:.2f}°")

    # -------------------------------------------------------------------------
    # STEP 7: Verify Study Result Persistence & Exact History Record Match
    # -------------------------------------------------------------------------
    print("\n[STEP 7] Customer Verifying Exact Persisted Calculation...")
    res_id = lf_result.get("result_id") or lf_result.get("resultId")
    assert res_id, f"Load flow study must return result_id/resultId! Received: {lf_result}"
    print(f"  [+] Captured study result_id from response: {res_id}")

    # Fetch exact record by ID
    res_record_resp = cust_client.get(f"/api/v1/results/{res_id}", headers=cust_auth_headers)
    assert res_record_resp.status_code == 200, (
        f"Failed to retrieve result record by ID: HTTP {res_record_resp.status_code}"
    )
    res_record = res_record_resp.json()

    # Exact field assertions
    assert res_record.get("id") == res_id, f"Record id mismatch! Expected {res_id}, got {res_record.get('id')}"
    assert res_record.get("project_id") == customer_project_id, (
        f"Project ID mismatch! Expected {customer_project_id}, got {res_record.get('project_id')}"
    )
    assert res_record.get("tenant_id") == cust_profile.get("tenant_id"), (
        f"Tenant ID mismatch! Expected {cust_profile.get('tenant_id')}, got {res_record.get('tenant_id')}"
    )
    study_type_in_record = res_record.get("study_type") or res_record.get("summary", {}).get("study_type")
    assert study_type_in_record == "load_flow", (
        f"Study type mismatch! Expected 'load_flow', got {study_type_in_record}"
    )

    print(f"  [+] Verified exact result record: ID={res_record['id']}")
    print(f"  [+] Verified project_id == customer_project_id ({customer_project_id})")
    print(f"  [+] Verified tenant_id == customer_profile.tenant_id ({cust_profile.get('tenant_id')})")
    print("  [+] Verified study_type == 'load_flow'")

    # -------------------------------------------------------------------------
    # STEP 8: Verify Live Chat & SSE Streaming Functionality (FAIL CLOSED)
    # -------------------------------------------------------------------------
    print("\n[STEP 8] Customer Engaging AI Engineering Assistant (Chat / SSE Streaming - Fail Closed)...")
    chat_chunks = []
    chunk_timestamps = []
    engineering_question = (
        "Explain the theoretical and computational differences between IEEE 3002.7 Newton-Raphson "
        "load flow and IEC 60909 short circuit calculations, including sequence network formulation, "
        "voltage c-factor scaling, and equipment thermal withstand verification."
    )
    stream_payload = {
        "session_id": f"sess_{unique_suffix}",
        "provider": "nvidia",
        "messages": [{"role": "user", "content": engineering_question}],
    }

    stream_resp = cust_client.send(
        cust_client.build_request(
            "POST",
            "/api/v1/chat/stream",
            json=stream_payload,
            headers={"Authorization": f"Bearer {cust_access_token}", "X-CSRF-Token": cust_csrf},
            timeout=120.0,
        ),
        stream=True,
    )
    assert stream_resp.status_code == 200, f"Chat SSE stream failed! HTTP {stream_resp.status_code}: {stream_resp.text}"

    has_done = False
    current_event = ""
    for line in stream_resp.iter_lines():
        if line.startswith("event:"):
            current_event = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_str = line[len("data:"):].strip()
            if data_str == "[DONE]" or current_event == "done":
                has_done = True
                break
            if current_event == "token" or (not current_event and data_str):
                try:
                    payload = json.loads(data_str)
                    delta = payload.get("delta") or payload.get("text") or data_str
                except Exception:
                    delta = data_str
                if delta:
                    chat_chunks.append(delta)
                    chunk_timestamps.append(time.perf_counter())
        elif not line.strip():
            current_event = ""

    stream_resp.close()

    assert len(chat_chunks) > 0, "SSE stream returned ZERO content-bearing chunks! Must fail closed."
    assert has_done, "SSE stream did not complete with terminal done event ('event: done' or '[DONE]')! Must fail closed."
    assert len(chunk_timestamps) >= 2, f"Expected multiple chunks, got {len(chunk_timestamps)}"
    elapsed_streaming = chunk_timestamps[-1] - chunk_timestamps[0]
    print(f"  [+] Chat SSE streaming verified: {len(chat_chunks)} chunks received over {elapsed_streaming:.3f}s, completed with terminal done event")
    assert elapsed_streaming > 0.05, f"Chunks were delivered instantaneously ({elapsed_streaming:.3f}s); expected incremental delivery."

    # Verify ETAP Expert assistant endpoint
    expert_chat_resp = cust_client.post(
        "/api/v1/agents/etap-expert/chat",
        json={"message": "What is the recommended IEEE 1584 arc flash calculation method?"},
        headers=cust_auth_headers,
    )
    assert expert_chat_resp.status_code == 200, f"ETAP Expert chat endpoint failed! HTTP {expert_chat_resp.status_code}: {expert_chat_resp.text}"
    print(f"  [+] ETAP Expert Assistant verified (HTTP 200): response length={len(expert_chat_resp.text)}")

    # -------------------------------------------------------------------------
    # STEP 9: Arc Flash Educational Disclaimer Verification
    # -------------------------------------------------------------------------
    print("\n[STEP 9] Executing Arc Flash & Verifying Educational Disclaimer...")
    arcflash_payload = {
        "study_type": "arc_flash",
        "project_id": customer_project_id,
        "system": {},
        "parameters": {
            "voltage_kv": 13.8,
            "bolted_fault_current_ka": 25.0,
            "arc_duration_sec": 0.1,
            "clearing_time_s": 0.1,
            "working_distance_mm": 914.0,
            "arc_gap_mm": 152.0,
            "gap_mm": 152.0,
            "electrode_config": "VCB",
            "enclosure_type": "box",
            "enclosure_width_mm": 508.0,
            "enclosure_height_mm": 508.0,
            "enclosure_depth_mm": 508.0,
        },
    }
    af_resp = cust_client.post(
        "/api/v1/studies/run",
        json=arcflash_payload,
        headers=cust_auth_headers,
    )
    if af_resp.status_code != 200:
        print(f"FAILED Arc Flash study: HTTP {af_resp.status_code} {af_resp.text}")
        return 1
    af_res = af_resp.json()
    af_data = af_res.get("data", {}) or af_res.get("result", {})
    compliance_status = af_data.get("compliance_status")
    compliance_disclaimer = af_data.get("compliance_disclaimer")
    print(f"  [+] Arc Flash Compliance Status: {compliance_status}")
    print(f"  [+] Arc Flash Disclaimer: {compliance_disclaimer}")
    assert compliance_status == "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL", (
        f"Arc Flash must be NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL, got {compliance_status}"
    )
    assert compliance_disclaimer is not None and len(compliance_disclaimer) > 10, "Mandatory disclaimer missing"

    # -------------------------------------------------------------------------
    # STEP 10: Negative Direct-ID Cross-Tenant Isolation Enforcement
    # -------------------------------------------------------------------------
    print("\n[STEP 10] Verifying Cross-Tenant Isolation with Negative Access Attempts...")
    # Create 2nd disposable tenant with Admin
    tenant_b_suffix = uuid.uuid4().hex[:8]
    tenant_b_email = f"sentinel_{tenant_b_suffix}@beta-b.com"
    inv_b = client.post(
        "/api/v1/auth/invites",
        json={"email": tenant_b_email, "role": "engineer", "company_name": f"Sentinel Tenant B ({tenant_b_suffix})"},
        headers={"Authorization": f"Bearer {admin_token}", "X-CSRF-Token": csrf_token},
    ).json()
    tenant_b_id = inv_b["tenant_id"]
    token_b = inv_b["token"]

    # Register User B
    with httpx.Client(base_url=STAGING_WORKER, headers={"User-Agent": USER_AGENT}, timeout=60.0) as b_client:
        b_csrf = b_client.get("/api/v1/csrf/token").json()["csrf_token"]
        b_reg = b_client.post(
            "/api/v1/auth/register",
            json={
                "username": f"user_b_{tenant_b_suffix}",
                "email": tenant_b_email,
                "password": "SecurePasswordB2026!",
                "invite_token": token_b,
            },
            headers={"X-CSRF-Token": b_csrf},
        )
        assert b_reg.status_code == 201

        # User B logs in
        b_login = b_client.post(
            "/api/v1/auth/login",
            json={"username": tenant_b_email, "password": "SecurePasswordB2026!"},
            headers={"X-CSRF-Token": b_csrf},
        ).json()
        b_token = b_login["access_token"]
        b_headers = {"Authorization": f"Bearer {b_token}", "X-CSRF-Token": b_csrf}

        # User B creates sentinel project
        b_proj = b_client.post(
            "/api/v1/projects",
            json={"name": f"Sentinel Project B ({tenant_b_suffix})"},
            headers=b_headers,
        ).json()
        sentinel_proj_id = b_proj["id"]

        # User B creates sentinel result
        b_res = b_client.post(
            "/api/v1/results",
            json={"project_id": sentinel_proj_id, "summary": {"study_type": "load_flow", "status": "completed"}},
            headers=b_headers,
        ).json()
        sentinel_result_id = b_res["id"]

    print(f"  [+] Provisioned Tenant B ({tenant_b_id}): Sentinel Project={sentinel_proj_id}, Sentinel Result={sentinel_result_id}")

    # Test negative direct-ID access via both Staging Worker and Direct HF Space
    for target_name, base_url in [("Staging Worker", STAGING_WORKER), ("Direct Staging HF", STAGING_DIRECT_HF)]:
        with httpx.Client(base_url=base_url, headers={"User-Agent": USER_AGENT}, timeout=60.0) as verify_client:
            neg_proj_resp = verify_client.get(f"/api/v1/projects/{sentinel_proj_id}", headers=cust_auth_headers)
            assert neg_proj_resp.status_code == 404, (
                f"Negative check failed on {target_name}! Expected 404 for foreign project, got {neg_proj_resp.status_code}"
            )

            neg_res_resp = verify_client.get(f"/api/v1/results/{sentinel_result_id}", headers=cust_auth_headers)
            assert neg_res_resp.status_code == 404, (
                f"Negative check failed on {target_name}! Expected 404 for foreign result, got {neg_res_resp.status_code}"
            )
            print(f"  [+] [{target_name}] Negative checks passed: foreign project and result strictly return HTTP 404")

    # Verify Customer A can STILL access their own project and result
    own_proj_resp = cust_client.get(f"/api/v1/projects/{customer_project_id}", headers=cust_auth_headers)
    assert own_proj_resp.status_code == 200, f"Customer A unable to access own project! HTTP {own_proj_resp.status_code}"
    own_res_resp = cust_client.get(f"/api/v1/results/{res_id}", headers=cust_auth_headers)
    assert own_res_resp.status_code == 200, f"Customer A unable to access own result! HTTP {own_res_resp.status_code}"
    print("  [+] Customer A can still access own project and result (HTTP 200)")

    # -------------------------------------------------------------------------
    # STEP 11 & 12: Customer Logout & Durable Revocation Check
    # -------------------------------------------------------------------------
    print("\n[STEP 11] Customer Logout & Durable Revocation Check...")
    logout_resp = cust_client.post(
        "/api/v1/auth/logout",
        headers=cust_auth_headers,
    )
    if logout_resp.status_code not in (200, 204):
        print(f"FAILED Logout: HTTP {logout_resp.status_code} {logout_resp.text}")
        return 1
    print(f"  [+] Customer logged out (HTTP {logout_resp.status_code})")

    # Verify that the revoked token is REJECTED by protected endpoints
    revoked_check_resp = cust_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {cust_access_token}", "X-CSRF-Token": cust_csrf},
    )
    if revoked_check_resp.status_code != 401:
        print(f"FAILED SECURITY CHECK: Revoked token was NOT rejected! Status: {revoked_check_resp.status_code}")
        return 1
    err_detail = revoked_check_resp.json().get("detail", "")
    print(f"  [+] Revoked token strictly rejected: HTTP 401 ({err_detail})")

    # -------------------------------------------------------------------------
    # STEP 13: Invitation Atomicity Test
    # -------------------------------------------------------------------------
    test_invitation_atomicity(client, admin_token, csrf_token, unique_suffix)

    print("\n" + "=" * 80)
    print("SUCCESS: FIRST EXTERNAL CUSTOMER ONBOARDING JOURNEY COMPLETED 100%")
    print(f"  Customer Email: {customer_email}")
    print(f"  Organization: {company_name}")
    print(f"  Tenant ID: {assigned_tenant_id}")
    print(f"  Project ID: {customer_project_id}")
    print(f"  Load Flow Calculation: CONVERGED ({iterations} iterations)")
    print(f"  Exact Results Persistence: VERIFIED (ID={res_id})")
    print(f"  SSE Streaming: VERIFIED ({len(chat_chunks)} chunks, elapsed={elapsed_streaming:.2f}s)")
    print("  Cross-Tenant Isolation: VERIFIED (404 on Worker & Direct HF)")
    print("  Invitation Atomicity: VERIFIED (single redemption enforced)")
    print("  Durable Token Revocation: VERIFIED (401 on reuse)")
    print("=" * 80)
    return 0


if __name__ == "__main__":
    sys.exit(main())
