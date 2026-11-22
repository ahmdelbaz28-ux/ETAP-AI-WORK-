import httpx
import json
import sys
import time
from pathlib import Path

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
assert v_data.get("version") == "2.2.0", f"Expected version 2.2.0, got {v_data.get('version')}"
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
r5 = client.post(
    "/api/v1/auth/email-otp/send",
    json={"email": "nonexistent_prod_user@example.com", "purpose": "login"},
    headers=auth_headers,
)
print(f"\n[5] POST /api/v1/auth/email-otp/send (Anonymous): status={r5.status_code}")
print(f"    Payload: {r5.text[:150]}")
assert r5.status_code in (200, 400, 422, 502, 503), f"Unexpected status {r5.status_code}"
assert r5.status_code != 401, "OTP endpoint must not require API key or return 401!"

# 6. Settings keys RBAC test
# Craft a test JWT with role 'viewer' signed with random key (or anonymous)
# Since production has secret JWT key, an unauthenticated request to settings/keys returns 401
r6_anon = client.get("/api/v1/settings/keys")
print(f"\n[6a] GET /api/v1/settings/keys (Anonymous): status={r6_anon.status_code}")
assert r6_anon.status_code == 401, f"Expected 401 for anonymous settings keys, got {r6_anon.status_code}"

# Try to mutate keys with invalid/viewer authorization
r6_mutate = client.post(
    "/api/v1/settings/keys/openai",
    json={"api_key": "sk-fake-key-test"},
    headers={**auth_headers, "Authorization": "Bearer invalid_or_viewer_token"},
)
print(f"[6b] POST /api/v1/settings/keys/openai (Non-admin token): status={r6_mutate.status_code}")
assert r6_mutate.status_code in (401, 403), f"Expected 401 or 403, got {r6_mutate.status_code}"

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
print("✅ ALL PRODUCTION ACCEPTANCE CHECKS PASSED SUCCESSFULLY!")
print("=" * 60)
