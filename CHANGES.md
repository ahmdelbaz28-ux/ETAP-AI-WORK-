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
