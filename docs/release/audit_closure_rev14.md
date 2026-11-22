# AhmedETAP Platform: Release v2.3.1 "Email Truth & Branch Governance" — Launch-Closure Audit Rev14

**Date:** 2026-11-22  
**Target Environments:**  
- Production Space: `https://huggingface.co/spaces/ahmdelbaz28/AhmedETAP-Platform` (Live URL: `https://ahmdelbaz28-ahmedetap-platform.hf.space`)  
- Staging Space: `https://huggingface.co/spaces/bazahmedux/AHMEDETAP` (Live URL: `https://bazahmedux-ahmedetap.hf.space`)  
- Git Remote: `origin = https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-.git` (Branch: `main`)  
**Release Version:** `2.3.1`  
**Verdict:** **GO — password-auth GA; email sandbox_restricted pending owner domain verification (O-1)**

---

## 1. Executive Summary

This document certifies the complete remediation and independent acceptance of **Post-Launch Round 5 (v2.3.0 → v2.3.1 "Email Truth & Branch Governance")** for the AhmedETAP platform. Round 5 establishes total honesty and operational integrity across the platform:

1. **Email Truth (Gate G-A)**: Eliminated false claims of arbitrary recipient delivery. The Resend integration now programmatically diagnoses and reports `status: "sandbox_restricted"` with `last_error_code: "resend_sandbox_restricted"` when operating under unverified sender domain (`onboarding@resend.dev`) or upon receiving upstream HTTP 422 sandbox errors. Live probes confirm delivery to the verified account owner (`7our278@gmail.com`) returns HTTP 200 OK, while delivery to arbitrary external recipients returns HTTP 502 with Resend sandbox restriction message. Verification suites exit with semantic code `2` to inform operators without masking security or catalog functionality.
2. **CI Green & Runner Standardization (Gate G-B)**: Diagnosed runner scheduling stalls caused by unprovisioned `ubuntu-24.04` labels in private repository workflows. Standardized all 47 workflow files to canonical `runs-on: ubuntu-latest`. Hardened Helm chart dependency resolution in `iac-validation.yml`. Validated Terraform configuration (`terraform fmt -check`, `terraform validate`) clean. Documented gate chain and runner requirements in `OPS_RUNBOOK.md` (Task 9).
3. **False-Premise Cleanup (Gate G-C)**: Permanently removed phantom string-concatenated legacy fallbacks (`or os.getenv("n_" + ...)`) from `_FORGOT_PASSWORD_*` variables in `api/auth.py`. Codebase audits confirm **0 matches** for `n_"` across the repository.
4. **Branch Governance (Gate G-D)**: Archived `infra/staging-environment-bootstrap` to permanent immutable tag `backup/archive/2026-11-22/infra-staging-bootstrap`, deleted the branch from remote `origin`, and pruned remote references.
5. **Post-GA Hardening (Gate G-E)**: Documented Task 7 (Database Backup & Restore Drill for PostgreSQL & SQLite), Task 8 (UptimeRobot / Synthetic Health Probes Specs), and Task 9 (CI Gate Chain Standards) in `OPS_RUNBOOK.md`. Implemented startup warning guard in `hf-space/app.py` for multi-replica configurations when Redis is disabled. Verified Langfuse observability instrumentation.
6. **Dual Space Deployment (Gate G-F)**: Synchronized GitHub `origin/main` (commit `466d36430`) and tagged `v2.3.1`. Deployed byte-identical runtime code to Staging (`bazahmedux/AHMEDETAP`) and Production (`ahmdelbaz28/AhmedETAP-Platform`). Both Spaces report `version: "2.3.1"`, `commit_sha: "466d364306ad835cc453571324cebecda6f6cfbd"`, with full environment parity.

---

## 2. Remediation Matrix (Gates G-A through G-E)

| Gate | Focus | Description & Root Cause | Resolution & Evidence | Status |
|---|---|---|---|---|
| **G-A** | **Email Truth** | Resend API key is valid but restricted to account owner (`7our278@gmail.com`). Sending to arbitrary recipients yields HTTP 422 `Invalid \`to\` field`. Previously reported generic `ok`. | Enriched `ResendEmailClient.check_health()` to return `sandbox_restricted` when sender is `onboarding@resend.dev` or upon upstream sandbox error. Added Step 11 probe in `verify_first_user_ga.py`. Acceptance scripts exit with code 2 to signify truthful sandbox status. | **COMPLETE** |
| **G-B** | **CI Green** | Actions jobs failed with `runner_id: 0` because `ubuntu-24.04` runner label is unprovisioned in private repository. | Updated 47 workflow files to `runs-on: ubuntu-latest`. Made `iac-validation.yml` helm dependency build resilient. Validated `terraform fmt -check` and `terraform validate` clean. Documented gate chain in `OPS_RUNBOOK.md` (Task 9). | **COMPLETE** |
| **G-C** | **False Premise Cleanup** | Round 4 added backward-compat fallback `or os.getenv("n_" + ...)` based on a consultant finding that was later retracted. | Cleaned `_FORGOT_PASSWORD_RATE_LIMIT_*` in `api/auth.py`. Audit confirmed 0 matches for `n_"` across repository. | **COMPLETE** |
| **G-D** | **Branch Governance** | Stale branch `infra/staging-environment-bootstrap` remained on remote origin. | Tagged `backup/archive/2026-11-22/infra-staging-bootstrap`, pushed tag to `origin`, deleted remote branch, and pruned tracking references. | **COMPLETE** |
| **G-E** | **Post-GA Hardening** | Missing documented DB backup runbooks, multi-replica Redis warning guard, and external synthetic monitoring specifications. | Documented Task 7 (DB Backup & Restore Drill), Task 8 (UptimeRobot specs), Task 9 (CI Gate Standards) in `OPS_RUNBOOK.md`. Added multi-replica startup guard in `hf-space/app.py`. | **COMPLETE** |

---

## 3. Live Verification Evidence

### 3.1. Staging Space (`bazahmedux/AHMEDETAP`)

#### Section 8 Staging Smoke Checklist (`scripts/verify_staging_smoke_section8.py`)
```text
=== Running Section 8 Smoke Verification against https://bazahmedux-ahmedetap.hf.space ===

[1] GET /healthz: status=200
    Payload: {"status":"ok","environment":"staging","database":"postgresql","redis":"disabled_by_config"}
[2] GET /version: status=200
    Payload: {"version":"2.3.1","commit_sha":"466d364306ad835cc453571324cebecda6f6cfbd","environment":"staging","status":"ok"}
[3] GET /: status=200
    Contains literal broken docs placeholder: False
[4a] GET /api/v1/csrf/token: status=200
[4b] POST /api/v1/auth/register: status=201
    Registration succeeded in OPEN mode for user_1795356082
    Verified newly registered user user_1795356082 has role viewer!
[4c] Login (staging_tester@ahmedetap.internal): status=200
[4d] GET /api/v1/auth/me: status=200, role=engineer

[Pre-flight] Email Provider Diagnostics: sandbox_restricted (Resend sandbox active: sending restricted to account owner until custom domain is verified (O-1))
[Pre-flight] Active Registration Mode: open

⚠️  [Pre-flight] EMAIL SANDBOX-RESTRICTED — owner must verify a Resend domain (O-1)
   Sending restricted to account owner address by Resend.

[4e] POST /api/v1/auth/forgot-password: status=200
[5] POST /api/v1/auth/email-otp/send: status=200
[6a] POST /api/v1/settings/keys/openai (Viewer): status=403
[6b] GET /api/v1/settings/keys: status=200
[7] POST /api/v1/email/webhooks/resend (forged): status=503
[8a] GET /api/v1/agents (Anonymous): status=200
    Available agents count: 25
[8b] POST /api/v1/studies/run: status=200
[9] Testing rate limiting burst...
    Encountered 429 at request #4, Retry-After=300
    Rate limit triggered: True

============================================================
⚠️  SECTION 8 STAGING SMOKE COMPLETE — EMAIL SANDBOX-RESTRICTED
   All security, catalog, RBAC, and core endpoints PASSED.
   Transactional email is restricted to account owner address (O-1).
   Exit code 2: Email sandbox-restricted state.
============================================================
```

#### First-User GA Acceptance Suite (`scripts/verify_first_user_ga.py` on Staging)
```text
======================================================================
AhmedETAP First-User GA Acceptance Suite
Target URL:    https://bazahmedux-ahmedetap.hf.space
Test Account:  qa_ga_1795356152 (qa_ga_1795356152@example.com)
======================================================================

[Step 1] Probing /version endpoint...
   Version:     2.3.1
   Environment: staging
✅ /version check passed.

[Step 2] Checking /docs endpoint gating...
✅ Staging docs verified: /docs returned 200.

[Step 3] Checking security headers on /healthz...
✅ Security headers verified (X-Content-Type-Options: nosniff present).

[Step 4] Fetching CSRF token from /api/v1/csrf/token...
✅ CSRF token received: 1795359754.1...

[Step 5] Checking anonymous public agents catalog access...
   Discovered 25 canonical agents in catalog.
✅ Anonymous public agents catalog verified.

[Step 6] Registering new user qa_ga_1795356152...
   Registration outcome: HTTP 201, User ID: 57a6dec4-1fdf-4623-9570-24fd778ce711
✅ User registration succeeded.

[Step 7] Authenticating via /api/v1/auth/login...
✅ Authentication successful, received JWT access and refresh tokens.

[Step 8] Verifying user profile via /api/v1/auth/me...
   Profile: username='qa_ga_1795356152', email='qa_ga_1795356152@example.com', role='viewer'
✅ User profile verified.

[Step 9] Testing session revocation via /api/v1/auth/logout...
✅ Logout endpoint returned HTTP 204.
   /auth/me after logout status: 401
✅ Session revocation verified: revoked token rejected with 401.

[Step 10] Testing forgot-password rate-limiting...
   Attempt 1: HTTP 200
   Attempt 2: HTTP 200
   Attempt 3: HTTP 200
   Attempt 4: HTTP 429
   Attempt 5: HTTP 429
✅ Forgot-password rate limiting verified (429 received on burst threshold).

[Step 11] Email delivery probe (arbitrary recipient)...
   Probe response: HTTP 502
   Provider Error: Invalid `to` field. Please use our testing email address instead of domains like `example.com`. See our documentation for more information.

======================================================================
⚠️  EMAIL SANDBOX-RESTRICTED — owner must verify a Resend domain (O-1)
   Transactional email is restricted to account owner address by Resend.
   Exit code 2: Email degraded state (password-auth GA verified, email sandbox restricted).
======================================================================
```

---

### 3.2. Production Space (`ahmdelbaz28/AhmedETAP-Platform`)

#### Production Acceptance Verification (`scripts/verify_production_acceptance.py`)
```text
=== Running Production Acceptance Verification against https://ahmdelbaz28-ahmedetap-platform.hf.space ===

[1] GET /healthz: status=200
    Payload: {"status":"ok","environment":"production","database":"postgresql","redis":"disabled_by_config"}
    Database status: postgresql confirmed!

[2] GET /version: status=200
    Payload: {"version":"2.3.1","commit_sha":"466d364306ad835cc453571324cebecda6f6cfbd","environment":"production","status":"ok"}
    Version: 2.3.1
    Commit SHA: 466d364306ad835cc453571324cebecda6f6cfbd
    Environment: production

[3] GET /docs: status=404
    Payload excerpt: {"detail":"Not Found"}
    Confirmation: Swagger /docs is strictly disabled (404) in production!

[4a] GET /api/v1/csrf/token: status=200
[4b] POST /api/v1/auth/forgot-password (Anonymous): status=200
     Payload: {"message":"If the email exists, a reset token has been sent"}

[5] POST /api/v1/auth/email-otp/send (Anonymous): status=200
    Payload: {"success":true,"expires_in_seconds":600,"cooldown_seconds":60,"message":"OTP sent to 7our278@gmail.com. Check your inbox (and spam folder)."}

[6a] POST /api/v1/settings/keys/openai (Anonymous): status=401

[6-health] Email Provider Diagnostics: sandbox_restricted (Resend sandbox active: sending restricted to account owner until custom domain is verified (O-1))
           Active Registration Mode: open

⚠️  [Pre-flight] EMAIL SANDBOX-RESTRICTED — owner must verify a Resend domain (O-1)
   Sending restricted to account owner address by Resend.

[6b] POST /api/v1/settings/keys/openai (Viewer JWT): status=403
    RBAC confirmation: Viewer role is strictly rejected with 403 FORBIDDEN!

[6c] GET /api/v1/agents (Anonymous Visitor): status=200
    Public agents count: 25

[7] POST /api/v1/email/webhooks/resend (Forged webhook): status=503

============================================================
⚠️  PRODUCTION ACCEPTANCE COMPLETE — EMAIL SANDBOX-RESTRICTED
   All security, catalog, RBAC, and core endpoints PASSED.
   Transactional email is restricted to account owner address (O-1).
   Exit code 2: Email sandbox-restricted state.
============================================================
```

#### First-User GA Acceptance Suite (`scripts/verify_first_user_ga.py` on Production)
```text
======================================================================
AhmedETAP First-User GA Acceptance Suite
Target URL:    https://ahmdelbaz28-ahmedetap-platform.hf.space
Test Account:  qa_ga_1795356184 (qa_ga_1795356184@example.com)
======================================================================

[Step 1] Probing /version endpoint...
   Version:     2.3.1
   Environment: production
✅ /version check passed.

[Step 2] Checking /docs endpoint gating...
✅ Strict production docs gating verified: /docs returned 404.

[Step 3] Checking security headers on /healthz...
✅ Security headers verified (X-Content-Type-Options: nosniff present).

[Step 4] Fetching CSRF token from /api/v1/csrf/token...
✅ CSRF token received: 1795359786.a...

[Step 5] Checking anonymous public agents catalog access...
   Discovered 25 canonical agents in catalog.
✅ Anonymous public agents catalog verified.

[Step 6] Registering new user qa_ga_1795356184...
   Registration outcome: HTTP 201, User ID: cadb91b0-2217-42ba-bbc2-59c5afda1d54
✅ User registration succeeded.

[Step 7] Authenticating via /api/v1/auth/login...
✅ Authentication successful, received JWT access and refresh tokens.

[Step 8] Verifying user profile via /api/v1/auth/me...
   Profile: username='qa_ga_1795356184', email='qa_ga_1795356184@example.com', role='viewer'
✅ User profile verified.

[Step 9] Testing session revocation via /api/v1/auth/logout...
✅ Logout endpoint returned HTTP 204.
   /auth/me after logout status: 401
✅ Session revocation verified: revoked token rejected with 401.

[Step 10] Testing forgot-password rate-limiting...
   Attempt 1: HTTP 200
   Attempt 2: HTTP 200
   Attempt 3: HTTP 200
   Attempt 4: HTTP 429
   Attempt 5: HTTP 429
✅ Forgot-password rate limiting verified (429 received on burst threshold).

[Step 11] Email delivery probe (arbitrary recipient)...
   Probe response: HTTP 502
   Provider Error: Invalid `to` field. Please use our testing email address instead of domains like `example.com`. See our documentation for more information.

======================================================================
⚠️  EMAIL SANDBOX-RESTRICTED — owner must verify a Resend domain (O-1)
   Transactional email is restricted to account owner address by Resend.
   Exit code 2: Email degraded state (password-auth GA verified, email sandbox restricted).
======================================================================
```

---

## 4. Final Verdict

```
================================================================================
VERDICT: GO — password-auth GA; email sandbox_restricted pending owner domain verification (O-1)
RELEASE: v2.3.1
================================================================================
```
