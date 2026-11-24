# Pre-Launch Remediation (Round 1) — Changes Summary

| Task | Scope | Files Changed | Regression Test |
|---|---|---|---|
| **P0-1** | Anonymous password recovery, OTP & magic link 401 resolution; rate limiter preserved | `api/shared_handlers.py`, `hf-space/app.py`, `security/abac.py` | `tests/test_auth_public_paths.py` (5 tests) |
| **P0-2** | Settings keys RBAC: Viewer restricted with 403, Admin required, plaintext secret masked, audit logs | `api/settings.py`, `hf-space/app.py`, `services/api_key_store.py` | `tests/test_settings_keys_rbac.py` (5 tests) |
| **P0-3** | Elimination of forgeable webhook-secret header; strict env enforcement & Svix HMAC signature verification | `api/email_webhooks.py`, `api/csrf.py`, `security/abac.py` | `tests/test_email_webhooks_secret.py` (2 tests) |
| **P0-4** | First registrant auto-admin escalation prevented; strict `INITIAL_ADMIN_EMAIL` & `X-Initial-Admin-Token` verification | `hf-space/app.py`, `README.md` | `tests/test_admin_bootstrap.py` (2 tests) |
| **P1-5** | Ensure production image has `config/` directory & preflight check for `config/llm-provider-policy.json` | `scripts/production_cutover_preflight.py`, `Dockerfile` | `tests/test_preflight_config.py` (2 tests) |
| **P1-6** | Environment separation: Staging runs `ENVIRONMENT=staging` with `/docs` enabled, Production disables `/docs` | `api/environment.py`, `api/shared_handlers.py`, `hf-space/app.py`, `Dockerfile` | `tests/test_auth_disabled_fail_closed.py` |
| **P2-Batch** | Hygiene fixes: landing page f-string links, magic links cross-user invalidation check, production config DB defaults removed, SCADA docker-compose passwords fail-fast, .dockerignore secrets exclusion | `hf-space/app.py`, `api/magic_links.py`, `api/config/production.py`, `scada_protocols/docker-compose.scada.yml`, `.dockerignore` | Integrated test suite |
| **Section 8** | Automated staging acceptance smoke suite runner (100% passed on `bazahmedux/AHMEDETAP`) | `scripts/verify_staging_smoke_section8.py` | Live Staging Verification |
| **Task 7** | Production promotion to `ahmdelbaz28/AhmedETAP-Platform` (v2.2.0, commit `66ed64d8`), `/docs` disabled (404), `/healthz` 200 with PostgreSQL, anonymous recovery 200, RBAC & webhooks fail-closed | `scripts/deploy_to_hf_space.py`, `scripts/verify_production_acceptance.py`, `VERSION` | Live Production Acceptance |

---

# Launch-Closure Remediation (Round 2 — v2.2.1) — Changes Summary

| Task | Scope | Commit | Files Changed | Regression Test |
|---|---|---|---|---|
| **BLOCKER-1** | Open Beta self-registration (`REGISTRATION_MODE=open`) enabled; first users can register via UI without invite tokens; assigned `viewer` role; admin bootstrap guarded | `ad74ed86e` | `api/auth.py`, `README.md`, `scripts/verify_staging_smoke_section8.py` | `tests/test_registration_modes.py` (2 tests) |
| **BLOCKER-2** | Email provider diagnostics and failure alerting: `email_provider` status (`ok`, `invalid_key`, `disabled`) on `/api/v1/settings/health`; structured alert `email_send_failed` dispatched via `alerting_service` on upstream errors; 502 with RFC 6585 `Retry-After` | `ad74ed86e` | `api/auth.py`, `api/email_otp.py`, `api/magic_links.py`, `api/settings.py`, `integrations/resend_email.py`, `hf-space/app.py` | `tests/test_email_provider_health_alert.py` (5 tests) |
| **BLOCKER-3** | Public Agents Catalog: `GET /api/v1/agents` and `GET /api/v1/agents/{agent_id}` converted to public read-only catalog endpoints serving 25 canonical agents with zero credential leaks; rate limiting preserved; smoke test assert count aligned | `ad74ed86e` | `api/agents.py`, `api/shared_handlers.py`, `hf-space/app.py`, `security/wiring.py`, `scripts/verify_staging_smoke_section8.py`, `scripts/verify_production_acceptance.py` | `tests/test_agents_public_catalog.py` (5 tests) |
| **Task T4** | Production image config verification & lifespan logging: verified `COPY config/ /app/config/` across Dockerfiles; added startup log `provider policy loaded: N providers, M tiers`; verified preflight config checks | `ad74ed86e` | `hf-space/app.py`, `scripts/production_cutover_preflight.py`, `Dockerfile` | `tests/test_preflight_config.py` (2 tests) |
| **Task T5** | RFC 6585 `Retry-After` header standardization: added `Retry-After` header across all 429 rate limit responses (`api/_rate_limit.py`, `auth.py`, `email_otp.py`, `magic_links.py`, `mfa.py`, `chat_stream.py`, `email_webhooks.py`) | `ad74ed86e` | `api/_rate_limit.py`, `api/auth.py`, `api/email_otp.py`, `api/magic_links.py`, `api/mfa.py`, `api/chat_stream.py`, `api/email_webhooks.py` | `tests/test_rate_limit_retry_after.py` (1 test) |
| **Task T6** | Secret hygiene & token audit: sanitized test scripts, verified zero secrets in git diff, ruff linting clean (100% passed) | `ad74ed86e` | `api/dual_control.py`, `tests/` | `ruff check` |
| **Task T7** | Production Settings RBAC acceptance: verified Viewer role receives 403 on `POST /api/v1/settings/keys/openai`, Admin receives 200, anonymous receives 401 | `ad74ed86e` | `scripts/verify_production_acceptance.py` | Live Production Acceptance |
| **Task T8** | Version bump to 2.2.1, dual Space staging & production promotion, full automated smoke verification | `ad74ed86e` | `VERSION`, `CHANGES.md`, `README.md` | Section 8 Staging Smoke & Production Acceptance |

---

# Launch-Closure Remediation (Round 3 — v2.2.1 → 2.2.2) — Changes Summary

| Task | Scope | Files Changed | Regression Test |
|---|---|---|---|
| **BLOCKER-A** | Transactional email validation, key rotation readiness, domain verification check | `integrations/resend_email.py`, Space secrets (`bazahmedux/AHMEDETAP`, `ahmdelbaz28/AhmedETAP-Platform`) | Real inbox test send, `/settings/health` |
| **BLOCKER-B** | Verification suites hardened against silent email failure: pre-flight health gate on `/api/v1/settings/health`; OTP asserts 200 + success=True (502 rejected unless `--allow-email-degraded`); failure gate regression tests | `scripts/verify_staging_smoke_section8.py`, `scripts/verify_production_acceptance.py`, `tests/test_email_suite_failure_gate.py` | `tests/test_email_suite_failure_gate.py` (7 tests green) |
| **P1-1** | Reduced password recovery lockout window from 3600s (1h) to 300s (5m) to prevent permanent lockouts | `api/auth.py` | `tests/test_rate_limit_retry_after.py` |
| **P1-2** | Eliminated `"trace_id":"unknown"` across logs/alerts: added `trace_id_middleware` in `hf-space/app.py` setting `request.state.trace_id`, `X-Trace-ID`, and `X-Request-ID`; wired fallbacks in OTP/magic links | `hf-space/app.py`, `api/email_otp.py`, `api/magic_links.py` | `tests/test_email_provider_health_alert.py` |
| **P1-3** | Registration mode drift visibility: log `registration mode: open` at startup lifespan; exposed `registration_mode` on `/api/v1/settings/health` | `hf-space/app.py`, `api/settings.py` | `tests/test_registration_modes.py` |
| **P2-1** | Documented in-memory token store limitations, single-replica scope, and multi-replica Redis operations | `README.md`, `OPS_RUNBOOK.md` | Doc review |
| **P2-2** | Public agents catalog privacy: collapsed `model` and `provider` to generic labels (`"cloud-standard"`, `"platform"`) for anonymous visitors, while preserving detailed engine metadata for authenticated callers | `api/agents.py`, `hf-space/app.py`, `tests/test_agents_public_catalog.py` | `tests/test_agents_public_catalog.py` (6 tests green) |
| **Final Gate** | Version bump to 2.2.2, dual Space staging & production promotion, full automated smoke verification | `VERSION`, `CHANGES.md`, `docs/release/audit_closure_rev12.md` | Staging Smoke & Production Acceptance |

---

# Launch-Closure Remediation (Round 4 — v2.2.2 → 2.3.0 "First-User GA") — Changes Summary

| Task | Scope | Files Changed | Regression Test |
|---|---|---|---|
| **F1 (P0)** | Restored single source of truth: fast-forwarded `origin/main` to release commit, tagged `v2.2.2`, resolved audit rev12 parity | `origin/main` | `git ls-remote origin main` |
| **F2 (P1)** | Restored semantic identifiers in runtime code: `_FORGOT_PASSWORD_*` env resolution with backward-compat fallback; added `aliases=["n"]` to prompt manager promote; 0 matches in regex audit | `api/auth.py`, `scripts/langfuse_prompt_manager.py` | `git grep -E "\bn_[A-Z_]+\b\|\bn_version\b\|\bcmd_n\b\|\bp_n\b" -- "*.py"` (0 matches) |
| **F3 (P1)** | Dynamic semver regex assertion: replaced hard-coded whitelist tuple with `^\d+\.\d+\.\d+$` regex across acceptance scripts | `scripts/verify_production_acceptance.py`, `scripts/verify_staging_smoke_section8.py` | Acceptance script runs |
| **F4 (P1)** | Hoisted fail-closed settings health check: extracted BLOCKER-B health pre-flight from `if viewer_token:`, added API-key fallback and `sys.exit(1)` fail-closed | `scripts/verify_production_acceptance.py` | Acceptance script runs |
| **F5 (P1)** | Initial Administrator Bootstrap CLI tool: created `scripts/bootstrap_initial_admin.py` with `--dry-run` and live modes; documented in `README.md` and `OPS_RUNBOOK.md` (Task 5) | `scripts/bootstrap_initial_admin.py`, `README.md`, `OPS_RUNBOOK.md` | Dry-run & CLI verification |
| **F6 (P2)** | Elimination of stale hashed Vite bundles: implemented mirror sync in deployment scripts to purge stale assets in Space git clones before copying | `scripts/deploy_to_hf_space.py`, `scripts/stage_and_push_to_staging_hf.py` | Space deployment diff |
| **F7 (P2)** | Published token store architecture, registration mode, and operational runbook procedures (Tasks 4–6) on `origin/main` | `README.md`, `OPS_RUNBOOK.md` | Doc verification |
| **F8 / BLOCKER-A** | Live transactional email activated: configured authentic Resend API key `re_eKDbJYm6_...` on Staging & Production Space secrets; verified 200 OK email delivery; enriched health diagnostics (`last_error_code`, `checked_at`); created rotation tools `rotate_resend_key.ps1` and `.sh` | `integrations/resend_email.py`, `api/settings.py`, `hf-space/app.py`, `scripts/rotate_resend_key.*` | Live OTP 200 OK on both Spaces |
| **First-User GA** | Complete First-User GA Verification Suite: created `scripts/verify_first_user_ga.py` verifying full user lifecycle (CSRF, register, login, profile, catalog, logout, session revocation, forgot-password burst 429, docs gating, security headers) | `scripts/verify_first_user_ga.py` | 100% passed on Staging & Production |
| **Final Gate** | Version bump to 2.3.0 "First-User GA", dual Space deployment, comprehensive audit closure documentation | `VERSION`, `CHANGES.md`, `docs/release/audit_closure_rev13.md` | Staging Smoke, Production Acceptance, First-User GA Suite |

---

# Post-Launch Remediation (Round 5 — v2.3.0 → 2.3.1 "Email Truth & Branch Governance") — Changes Summary

| Task | Scope | Files Changed | Regression Test |
|---|---|---|---|
| **Gate G-A (Email Truth)** | Resend sandbox mode classified honestly: provider health reports `status: "sandbox_restricted"` and `last_error_code: "resend_sandbox_restricted"` when using unverified sender or upon upstream sandbox 422 errors. Probe step added in `verify_first_user_ga.py` testing arbitrary recipient; verification suites exit with code 2 (truthful warning) rather than masking restriction. | `integrations/resend_email.py`, `scripts/verify_first_user_ga.py`, `scripts/verify_production_acceptance.py`, `scripts/verify_staging_smoke_section8.py`, `tests/test_email_provider_health_alert.py` | `tests/test_email_provider_health_alert.py` (6 tests green), live probe tests |
| **Gate G-B (CI Green)** | Replaced unprovisioned `runs-on: ubuntu-24.04` with canonical `runs-on: ubuntu-latest` across 47 workflow files in `.github/workflows/`. Added resilient fallback for Helm chart dependency updates in `iac-validation.yml`. Validated Terraform fmt and validate clean. Documented gate chain in `OPS_RUNBOOK.md`. | `.github/workflows/*.yml`, `helm/etap-ai/Chart.yaml`, `OPS_RUNBOOK.md` | Local Terraform validate & fmt clean, GitHub Actions workflow runs |
| **Gate G-C (False Premise Cleanup)** | Removed dead string-concatenated legacy fallback `or os.getenv("n_" + ...)` from `_FORGOT_PASSWORD_*` variables in `api/auth.py`. Verified zero occurrences of mangled or legacy string identifiers across runtime code. | `api/auth.py` | `git grep 'n_"'` (0 matches) |
| **Gate G-D (Branch Governance)** | Archived `infra/staging-environment-bootstrap` to permanent tag `backup/archive/2026-11-22/infra-staging-bootstrap` and deleted branch on `origin`. Cleaned up local stale branches and pruned remote tracking references. Verified PR/issue status. | Git repository tags & branches | `git branch -a`, `git tag -l` |
| **Gate G-E (Post-GA Hardening)** | Documented Task 7 (Database Backup & Restore Drill), Task 8 (UptimeRobot / Health Probe Specs), and Task 9 (CI Gate Chain Standards) in `OPS_RUNBOOK.md`. Added startup warning guard in `hf-space/app.py` for multi-replica configurations when Redis is disabled. Verified Langfuse observability instrumentation. | `OPS_RUNBOOK.md`, `hf-space/app.py` | Runbook review, syntax verification |
| **Gate G-F (Release v2.3.1)** | Bumped version to `2.3.1`, synchronized `VERSION`, `CHANGES.md`, `README.md`, `helm/etap-ai/Chart.yaml`, deployed byte-identical code to Staging (`bazahmedux/AHMEDETAP`) and Production (`ahmdelbaz28/AhmedETAP-Platform`), published comprehensive audit closure report `docs/release/audit_closure_rev14.md`. | `VERSION`, `CHANGES.md`, `README.md`, `helm/etap-ai/Chart.yaml`, `docs/release/audit_closure_rev14.md` | Dual Space deployment & acceptance suites |

---

# Post-Launch Remediation (Round 6 — v2.3.1 → 2.3.2 "CI Evidence, Branch Sweep & Release Parity") — Changes Summary

| Task | Scope | Files Changed | Regression Test |
|---|---|---|---|
| **Gate 6-A (CI Run Evidence & F6)** | Captured full Actions run table for release commit with run IDs/URLs/conclusions; documented private repo runner quota root cause; replaced silent-fallback Helm dependency step in `iac-validation.yml` with deterministic offline `helm dependency build` relying on vendored `charts/redis-19.0.2.tgz` (`continue-on-error: false`); documented vendored chart policy and 5 approved `ubuntu-22.04` runner exceptions in `OPS_RUNBOOK.md` Task 9. | `.github/workflows/iac-validation.yml`, `OPS_RUNBOOK.md`, `docs/release/audit_closure_rev15.md` | `gh run list`, workflow schema validation |
| **Gate 6-B (Branch Governance Sweep & F2)** | Full remote branch sweep: archived deleted branches under `backup/archive/2026-11-24/*`; resolved dependabot PR branches per M-9 policy; closed obsolete branches; evaluated and resolved Snyk `ai` bump branch; updated `docs/audit-and-capabilities-verification`; reduced remote heads to canonical `main` + `gh-pages` + explicit active PRs. | Git remote refs & tags | `git ls-remote --heads origin` (before/after comparison) |
| **Gate 6-C (Release Parity & F4, F5, F9)** | Fixed hardcoded deploy commit label in `scripts/deploy_to_hf_space.py` to dynamically template version from `VERSION` and target environment (`deploy({env}): release {sha} (v{VERSION})`); synchronized `DEPLOY_SHA` in both staged build and repo root to prevent parity drift; excluded `data/` runtime artifacts (`results/`, `etap_exports/`, `skills/`, `*.db*`) from Space git clones, provisioning clean empty `data/` with `.gitkeep`; added `docs/` to staged directories to ensure release audit documents deploy to Spaces. | `scripts/deploy_to_hf_space.py`, `DEPLOY_SHA`, `OPS_RUNBOOK.md` | Tag-triplet verification (`git rev-parse HEAD` == `/version.commit_sha` == `DEPLOY_SHA`) |
| **Gate 6-D (Test Evidence & F7)** | Executed and captured raw console output and exit codes for all critical test suites: `tests/test_email_provider_health_alert.py` (6 passed), `tests/test_user_approvals.py` (7 passed), `tests/test_staging_db_guards.py` (30 passed); documented exact test summary lines in `docs/release/audit_closure_rev15.md`. | `tests/test_email_provider_health_alert.py`, `tests/test_user_approvals.py`, `tests/test_staging_db_guards.py` | Pytest console output |
| **Gate 6-E (README Truth Sync & F3)** | Bumped version badge in `README.md` to `2.3.2`; added clear Email Delivery Mode note explaining `sandbox_restricted` status pending custom domain verification (O-1), password-auth GA status, and exit code `2` semantics; verified CI badge points at `ci.yml?branch=main`. | `README.md` | README review |
| **Gate 6-F (Release v2.3.2 & Honest Verdict)** | Bumped version to `2.3.2` across `VERSION`, `helm/etap-ai/Chart.yaml`, `README.md`, `CHANGES.md`; committed comprehensive audit closure report `docs/release/audit_closure_rev15.md` prior to tagging; created and pushed immutable tag `v2.3.2`; deployed to Staging and Production spaces; verified exact triplet parity; issued truthful honest verdict (`GO — password-auth GA; email sandbox_restricted pending owner domain verification (O-1)`). | `VERSION`, `CHANGES.md`, `helm/etap-ai/Chart.yaml`, `README.md`, `docs/release/audit_closure_rev15.md` | Dual Space deployment & smoke verification |
