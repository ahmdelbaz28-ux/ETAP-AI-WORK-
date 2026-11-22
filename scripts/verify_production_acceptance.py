import argparse
import json
import os
import re
import sys
import time

import httpx

parser = argparse.ArgumentParser(description="Production Acceptance Verification")
parser.add_argument(
    "--allow-email-degraded",
    action="store_true",
    help="Allow degraded email provider status (NOT launch-ready, operational fallback)",
)
args = parser.parse_args()
allow_email_degraded = args.allow_email_degraded

BASE_URL = "https://ahmdelbaz28-ahmedetap-platform.hf.space"
client = httpx.Client(base_url=BASE_URL, timeout=30.0, follow_redirects=True)

print(f"=== Running Production Acceptance Verification against {BASE_URL} ===\n")

# 1. GET /healthz
r1 = client.get("/healthz")
print(f"[1] GET /healthz: status={r1.status_code}")
print(f"    Payload: {r1.text}")
assert r1.status_code == 200, f"Expected 200, got {r1.status_code}"
h_data = r1.json()
assert h_data.get("status") == "ok", f"Expected ok, got {h_data.get('status')}"
assert h_data.get("database") == "postgresql", f"Expected postgresql, got {h_data.get('database')}"
print("    Database status: postgresql confirmed!")

# 2. GET /version
r2 = client.get("/version")
print(f"\n[2] GET /version: status={r2.status_code}")
print(f"    Payload: {r2.text}")
assert r2.status_code == 200, f"Expected 200, got {r2.status_code}"
v_data = r2.json()
print(f"    Version: {v_data.get('version')}")
print(f"    Commit SHA: {v_data.get('commit_sha')}")
print(f"    Environment: {v_data.get('environment')}")
assert re.match(r"^\d+\.\d+\.\d+$", str(v_data.get("version", ""))), f"Expected semver format ^\\d+\\.\\d+\\.\\d+$, got '{v_data.get('version')}'"
assert v_data.get("environment") == "production", f"Expected environment production, got {v_data.get('environment')}"

# 3. GET /docs (Must return 404 in strict production)
r3 = client.get("/docs")
print(f"\n[3] GET /docs: status={r3.status_code}")
print(f"    Payload excerpt: {r3.text[:150]}")
assert r3.status_code == 404, f"Expected 404 for /docs in production, got {r3.status_code}"
print("    Confirmation: Swagger /docs is strictly disabled (404) in production!")

# 4. CSRF Token
r_csrf = client.get("/api/v1/csrf/token")
print(f"\n[4a] GET /api/v1/csrf/token: status={r_csrf.status_code}")
csrf_data = r_csrf.json()
csrf_token = csrf_data.get("csrf_token")
assert csrf_token, "Missing csrf_token"
auth_headers = {
    "x-csrf-token": csrf_token,
    "Origin": BASE_URL,
    "Content-Type": "application/json",
}

# 4b. Anonymous forgot-password
r4 = client.post(
    "/api/v1/auth/forgot-password",
    json={"email": "nonexistent_prod_user@example.com"},
    headers=auth_headers,
)
print(f"[4b] POST /api/v1/auth/forgot-password (Anonymous): status={r4.status_code}")
print(f"     Payload: {r4.text}")
assert r4.status_code == 200, f"Expected 200, got {r4.status_code}"

# 5. Anonymous OTP endpoint
otp_recipient = os.getenv("TEST_RECIPIENT_EMAIL", "7our278@gmail.com")
r5 = client.post(
    "/api/v1/auth/email-otp/send",
    json={"email": otp_recipient, "purpose": "signup"},
    headers=auth_headers,
)
print(f"\n[5] POST /api/v1/auth/email-otp/send (Anonymous): status={r5.status_code}")
print(f"    Payload: {r5.text[:150]}")
if r5.status_code == 429:
    print(f"    ℹ️  OTP cooldown active ({r5.text[:100]}), accepted as valid delivery rate limit")
elif r5.status_code == 502 and allow_email_degraded:
    print("    ⚠️  EMAIL DEGRADED — NOT LAUNCH-READY: OTP returned 502 (allowed by --allow-email-degraded)")
else:
    assert r5.status_code == 200, f"Expected 200 for OTP send, got {r5.status_code}: {r5.text}"
    assert r5.json().get("success") is True, f"Expected success=True, got: {r5.text}"

# 6. Settings keys RBAC test
# Anonymous POST to settings keys must return 401
r6_anon_post = client.post(
    "/api/v1/settings/keys/openai",
    json={"api_key": "sk-attempt-anon"},
    headers=auth_headers,
)
print(f"\n[6a] POST /api/v1/settings/keys/openai (Anonymous): status={r6_anon_post.status_code}")
assert r6_anon_post.status_code == 401, f"Expected 401 for anonymous settings mutation, got {r6_anon_post.status_code}"

# Attempt signup or login as viewer user to test authenticated-but-forbidden 403
viewer_token = None
viewer_username = f"prod_viewer_{int(time.time())}"
viewer_email = f"{viewer_username}@example.com"
r_reg = client.post(
    "/api/v1/auth/register",
    json={"username": viewer_username, "email": viewer_email, "password": "ViewerPass123!@#"},
    headers=auth_headers,
)
if r_reg.status_code in (200, 201):
    r_login = client.post(
        "/api/v1/auth/login",
        json={"email": viewer_email, "password": "ViewerPass123!@#"},
        headers=auth_headers,
    )
    if r_login.status_code == 200:
        viewer_token = r_login.json().get("access_token")

# Pre-flight Gate (BLOCKER-B): Email Provider Diagnostics & Registration Mode Check
health_headers = dict(auth_headers)
if viewer_token:
    health_headers["Authorization"] = f"Bearer {viewer_token}"
elif os.getenv("ENGINEERING_SERVICE_API_KEY"):
    health_headers["X-API-Key"] = os.getenv("ENGINEERING_SERVICE_API_KEY")
else:
    print("\n❌ HARD GATE FAILURE: Neither viewer_token nor ENGINEERING_SERVICE_API_KEY is available to probe /settings/health.")
    print("   Fail-closed under BLOCKER-B!\n")
    sys.exit(1)

r_health = client.get(
    "/api/v1/settings/health",
    headers=health_headers,
)
assert r_health.status_code == 200, f"Expected 200 for /settings/health, got {r_health.status_code}: {r_health.text}"
h_data = r_health.json().get("data", {})
email_prov = h_data.get("email_provider", "unknown")
email_detail = h_data.get("email_details", "")
reg_mode = h_data.get("registration_mode", "unknown")
print(f"\n[6-health] Email Provider Diagnostics: {email_prov} ({email_detail})")
print(f"           Active Registration Mode: {reg_mode}")
if email_prov in ("invalid_key", "error"):
    print(f"\n❌ HARD GATE FAILURE: Email provider status is '{email_prov}'.")
    print("   Transactional email is dead — launch blocked under BLOCKER-B!\n")
    sys.exit(1)
elif email_prov == "sandbox_restricted":
    print("\n⚠️  [Pre-flight] EMAIL SANDBOX-RESTRICTED — owner must verify a Resend domain (O-1)")
    print("   Sending restricted to account owner address by Resend.\n")

if viewer_token:
    r6_viewer = client.post(
        "/api/v1/settings/keys/openai",
        json={"api_key": "sk-fake-key-test"},
        headers={**auth_headers, "Authorization": f"Bearer {viewer_token}"},
    )
    print(f"[6b] POST /api/v1/settings/keys/openai (Viewer JWT): status={r6_viewer.status_code}")
    assert r6_viewer.status_code == 403, f"Expected 403 for authenticated viewer, got {r6_viewer.status_code}"
    print("    RBAC confirmation: Viewer role is strictly rejected with 403 FORBIDDEN!")
else:
    # If registration is INVITE_ONLY, test with non-admin bearer header
    r6_mutate = client.post(
        "/api/v1/settings/keys/openai",
        json={"api_key": "sk-fake-key-test"},
        headers={**auth_headers, "Authorization": "Bearer invalid_or_viewer_token"},
    )
    print(f"[6b] POST /api/v1/settings/keys/openai (Non-admin token): status={r6_mutate.status_code}")
    assert r6_mutate.status_code in (401, 403), f"Expected 401 or 403, got {r6_mutate.status_code}"

# 6c. Public agents catalog check (Must be 200 for anonymous visitors)
r6_agents = client.get("/api/v1/agents")
print(f"\n[6c] GET /api/v1/agents (Anonymous Visitor): status={r6_agents.status_code}")
assert r6_agents.status_code == 200, f"Expected 200 for public catalog, got {r6_agents.status_code}"
agents_payload = r6_agents.json()
agents_list = agents_payload.get("agents", []) if isinstance(agents_payload, dict) else agents_payload
print(f"    Public agents count: {len(agents_list)}")
assert len(agents_list) == 25, f"Expected 25 agents, got {len(agents_list)}"
assert "sk-" not in r6_agents.text and "secret" not in r6_agents.text.lower()

# 7. Forged email webhook
r7 = client.post(
    "/api/v1/email/webhooks/resend",
    content=json.dumps({"type": "email.delivered", "data": {"id": "fake_event"}}),
    headers={
        "Content-Type": "application/json",
        "webhook-secret": "attacker_supplied_secret_value",
        "svix-id": "msg_fake_123",
        "svix-timestamp": str(int(time.time())),
        "svix-signature": "v1,fake_signature_hash",
    },
)
print(f"\n[7] POST /api/v1/email/webhooks/resend (Forged webhook): status={r7.status_code}")
assert r7.status_code in (401, 403, 503), f"Expected 401/403/503 for forged webhook, got {r7.status_code}"
assert r7.status_code != 200, "Forged webhook must never return 200 OK!"

print("\n" + "=" * 60)
if email_prov == "sandbox_restricted":
    print("⚠️  PRODUCTION ACCEPTANCE COMPLETE — EMAIL SANDBOX-RESTRICTED")
    print("   All security, catalog, RBAC, and core endpoints PASSED.")
    print("   Transactional email is restricted to account owner address (O-1).")
    print("   Exit code 2: Email sandbox-restricted state.")
    print("=" * 60)
    sys.exit(2)
else:
    print("✅ ALL PRODUCTION ACCEPTANCE CHECKS PASSED SUCCESSFULLY!")
    print("=" * 60)
    sys.exit(0)
