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
