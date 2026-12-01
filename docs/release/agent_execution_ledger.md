# AhmedETAP Agent Execution Ledger (`W-01` .. `W-18`)

- **Started:** 2026-12-01
- **Verified Code Baseline:** `main@8c43382fb`
- **Verified Live Deploy Baseline (Pre-Run):** Production & Staging both at `91b5480fd` (`v2.4.1`, `/readyz` PostgreSQL schema `026_add_kill_switch_state`).

## Audit Verification Summary (Original Report vs Code & Live Checks)

1. **Confirmed Live Parity Gap:** Both `ahmdelbaz28-ahmedetap-platform.hf.space` and `bazahmedux-ahmedetap.hf.space` report `91b5480fd`, while `main` is at `8c43382fb`. Staging serves `/docs` (200) and `/openapi.json` (200); Production serves 404 on both. Both return `etap-gui-agent` with `"status": "active"` in `/api/v1/agents`.
2. **Confirmed Root Causes in CI Failures (NOT just billing quota):**
   - `fedc695ac` workflows ran on Dec 1 (`13m14s` on `CI`), failing on concrete defects that caused `Release Gate` on `workflow_run` to skip:
     - `CI / Unit Tests`: `@ai-sdk/gateway@4.0.154` overridden to `@ai-sdk/provider-utils@4.0.45`, missing `EXPERIMENTAL_SPEECH_STREAM_START_FRAME_TYPE`.
     - `CI / Integration Tests`: `test_cad_bim_storage_durable.py:48,69` Linux path backslash bug; `test_canonical_execution.py` & `test_structural_anti_bypass_regressions.py` missing M4-B `user_role` / `service_tenant_dev` / `GATED_CAPABILITY_KEYS` updates.
     - `UI Quality & Security`: `ui/src/hooks/__tests__/useVoiceControl.test.tsx:572` has 1 `@typescript-eslint/no-this-alias` error breaking `--max-warnings=0`.
     - `UI Tests`: runs root `pnpm test` instead of `pnpm --prefix ui test` and runs `customer-journey.spec.ts` without `STAGING_TEST_PASSWORD`.
     - `npm Audit` & `Security Scans`: `cross-spawn` (`GHSA-ghv9-86vm-4v8m`) and `react-router` (`GHSA-2rq8-3rm6-2w8f`, `GHSA-qhgm-jj2j-75wj`).
     - `Meta CI`: `package.json` `pnpm.overrides` vs `pnpm-workspace.yaml` drift and missing `timeout-minutes` in `ci-sharded.yml`.
     - `Quality Gates`: undocumented env keys reported by `scripts/check_env_docs.py`.
     - `Security Audit` / `Secret Scan`: fixture strings flagged by `scripts/security_scan.py`.
3. **Confirmed Product & Security Bugs (§2.23):**
   - `W-03`: `api/services/study_execution_service.py:47-48` uses `MAX() + FOR UPDATE` (invalid in PostgreSQL); `api/studies.py` writes `ResultStore` while `api/export.py:348` queries only SQL `StudyResult`.
   - `W-06`: `api/routes.py:122` vs `hf-space/app.py:261-263` `/docs` drift.
   - `W-07`: `api/etap_draw.py:142,712` and `integrations/zenon_network_export/live_values.py:35` call `_load_flags()` instead of `is_strict_feature_enabled`.
   - `W-08`: `api/shared_handlers.py:259` hardcodes `"status": "active"` for `etap-gui-agent`.
   - `W-15`: 4 negative acceptance tests fail without `FEATURE_FLAG_*` env injection (`7` total local failures reproduced in target batch).
   - `W-18`: `pint` missing from `pyproject.toml` (breaks `DesignAgent` & `CableSizingAgent` under `uv`); `breaker_duty` `DISABLED`; `load_flow.py:515` calls non-existent `store_warm_start`; `model2vec==0.9.0` missing from `pyproject.toml`/`hf-space/requirements.hf.txt`; `generative_design` marked `PRODUCTION` in `capability_registry.py:721`; `api/redis_client.py` defaults to `redis://localhost:6379/0` with `5.0s` timeout.

---

## Work Items Execution Log

| ID | Summary | Status | Commit SHA | Notes / Gate Evidence |
|---|---|---|---|---|
| W-01 | Revive hosted CI green gate | IN_PROGRESS | — | Root causes identified on `fedc695ac` |
| W-02 | Deploy `main` to Staging + customer-journey | PENDING | — | — |
| W-03 | Fix export data path (`MAX+FOR UPDATE`, `StudyResult`/`ResultStore`, PDF >10KB) | PENDING | — | — |
| W-04 | Production Admin access & snapshot | PENDING | — | — |
| W-05 | Promote A-class flags to Production (`earth_grid`, `chat_history_prune`) | PENDING | — | — |
| W-06 | Unify `/docs` policy | PENDING | — | — |
| W-07 | Eliminate `_load_flags()` disk bypass | PENDING | — | — |
| W-08 | Derive public `AGENTS` catalog status truthfully | PENDING | — | — |
| W-09 | Documentation truth pass (`ROADMAP`, `CHANGELOG`, `STATUS`, `README`, `PLATFORM_ROADMAP`) | PENDING | — | — |
| W-10 | Automated `CAPABILITY_TRUTH_MATRIX` generator & sync test | PENDING | — | — |
| W-11 | Clean release provenance (`v2.4.2-rc1` + GitHub Release) | PENDING | — | — |
| W-12 | Branch-protection compensation & direct-push report | PENDING | — | — |
| W-13 | CI Secrets scan green (`gitleaks` + `security_scan.py`) | PENDING | — | — |
| W-14 | JS CVE overrides + Dependabot security wave merges | PENDING | — | — |
| W-15 | Fix 4 negative acceptance tests + promote GA flags | PENDING | — | — |
| W-16 | `data_import` persistent preview hardening | PENDING | — | — |
| W-17 | `etap_engineer_agent_v2.yaml` rebuild + `chat_structured` live QA | PENDING | — | — |
| W-18 | Fix `breaker_duty`, `use_warm_start`, `rag_model2vec`/`pint`, `generative_design`, Redis fast-fail | PENDING | — | — |
