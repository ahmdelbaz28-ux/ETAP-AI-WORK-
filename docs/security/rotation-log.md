# Security Credential Rotation Log & Secret Disposition Register

This document records credential exposure incidents, rotations, and status of third-party keys and secret scanner findings across the AhmedETAP repository.

## Policy
1. **Zero Hardcoded Secrets**: No live API keys, tokens, or private credentials may be hardcoded in any committed files (including documentation, scripts, tests, or workflows).
2. **Environment & Secrets Injection**: All credentials must be injected via runtime environment variables or GitHub Secrets.
3. **Incident Response Protocol**: If a credential is ever committed to Git history, it must be revoked and rotated immediately at the provider dashboard. Silencing alerts in `.gitleaksignore` without revocation is strictly prohibited.
4. **Historical Allowlist Governance**: Entries in `.gitleaksignore` must correspond to verified dead keys, generated artifacts, or structural non-secrets, and must be governed by an automated line ratchet in Meta-CI.

---

## 1. Credential Incident & Rotation Register

| Date | Identifier / Description | Location in History | Provider | Status | Remediation & Disposition Notes |
|------|--------------------------|---------------------|----------|--------|----------------------------------|
| 2026-12-24 | Engineering Service API Key (`ENGINEERING_SERVICE_API_KEY` + `HF_API_KEY` mirror) | Not in git history — runtime secret only (HF Space secrets + GitHub Actions secrets) | Platform (HF Spaces / GitHub Actions) | **Rotated (Owner-authorized operations run)** | Root cause of `Operational Health Checks` failure (run 51368158574, 2026-12-23): the `HEALTH_CHECK_API_KEY` Actions secret did not match the deployed Space service key, so every authenticated ops probe (`/metrics`, `/api/v1/providers`, `/api/v1/audit/logs`) returned 401; `/metrics` checks also parsed phantom schema fields. Fix in `265a8d60b` (authenticated `fetchMetrics`, real response schemas) + full key rotation executed 2026-12-24: fresh independent 256-bit CSPRNG values applied to prod Space (`ENGINEERING_SERVICE_API_KEY`, `HF_API_KEY`), staging Space (same pair, independent value), and Actions secrets (`HEALTH_CHECK_API_KEY`, `ENGINEERING_SERVICE_API_KEY` = prod value; `STAGING_ENGINEERING_SERVICE_API_KEY` = staging value). Values never printed, logged, or committed; rotation applied via `huggingface_hub.add_space_secret` + GitHub Actions Secrets API (libsodium sealed box). Spaces restart automatically on secret mutation; Cloudflare Workers unaffected (no service key stored server-side). |
| 2026-11-17 | `main` Branch Protection Restoration Attempt | GitHub Branch Configuration API | GitHub | **Owner Action Required (Waiver EXC-014)** | Branch protection restoration attempted via GitHub API (`PUT /repos/ahmdelbaz28-ux/ETAP-AI-WORK-/branches/main/protection` with payload from `etap-main-protection-backup.json`). API returned HTTP 403: "Upgrade to GitHub Pro or make this repository public to enable this feature." Branch protection on private repositories requires GitHub Pro/Team plan. Documented in `docs/evidence/branch_protection_restored_20261117.json`. Safeguarded by local `.claude/hooks/block-dangerous-git.ps1` hook preventing direct pushes to `main`. |
| 2026-11-17 | Arc Flash IEEE 1584 Result Signing Key (`ARC_FLASH_SIGNING_KEY`) | `fault_analysis/arc_flash_engine.py` | Platform Crypto | **Hardened / Fail-Closed Enforced** | Static default signing key fallback (`ahmedetap-arcflash-certified-provenance-v1`) completely eradicated from codebase. `_get_signing_key()` now requires `ARC_FLASH_SIGNING_KEY` environment variable in production and staging environments, failing closed with `ValueError` if unset. |
| 2026-12-06 | GitHub Fine-Grained PAT (`github_pat_11CCHF4XA0ZntcCAbEBemA…K8eSX`) | `f897a118c` & `f13c47cee` (`scripts/capture_g1_outputs.py:36`) | GitHub | **Revoked at Provider (HTTP 401 on 2026-12-06) — History Rewrite Pending Owner Approval** | Working tree sanitized in `8e8c1ed47` using dummy string concatenation. Live verification on 2026-12-06 (`GET https://api.github.com/user`) returned `HTTP 401 Bad credentials`, confirming Round 10 revocation (`CHANGES.md:134`) and superseding earlier `Pending Owner Revocation (Waiver EXC-014)`. Retained as fail-closed git-history finding (NOT suppressed in `.gitleaksignore`) until Owner authorizes git history purge (`git filter-repo`). |
| 2026-10-01 | GitHub Fine-Grained PAT (`github_pat_11CCHF4XA0ZntcCAbEBemA…K8eSX`) | Conversation transcript disclosure | GitHub | **Historical Record (Superseded by 2026-12-06 HTTP 401 Check)** | Fine-grained PAT used earlier for CLI management; evidence recorded in `docs/evidence/token_revocation_20261117.json`. Still recommend Owner confirm deletion in GitHub Developer Settings before history rewrite. |
| 2026-09-29 | GitHub Fine-Grained PAT (`github_pat_11CCHF4XA0ZntcCAbEBemA…K8eSX`) | Conversation transcript disclosure | GitHub | **In Rotation / Pending User Revocation** | Token provided directly by the repository owner in a conversation transcript (2026-09-29) to authorize M3 closure actions (push of the hermetic CSRF/test fix bundle, merge of PR #611, and branch-protection restoration). Token used strictly in volatile memory during the session; NEVER committed to repo files, workflows, or documentation (only this truncated fingerprint). Owner-authorized operations executed: push (contents), PR merge (pull_requests), protection read/restore (administration). User instructed to rotate/delete the token via GitHub Settings → Developer settings → Fine-grained tokens immediately after M3 gate closure is finalized. |

| 2026-09-24 | SonarCloud API Token (`e0176c608df2…36d17`) | `commit a6258e5` (`.env.example:497`) & `commit 18827d0` (`docs/generated/SONARCLOUD_REPORT.md:13`) | SonarCloud | **Revoked Dead Key (Live Proven)** | Key entered in historical commit `a6258e57c` and removed from template in `eda09a5a5`. Live tracked file `docs/generated/SONARCLOUD_REPORT.md` removed from tree via `git rm`. Permanent revocation executed and verified live via SonarCloud authentication API on 2026-09-24T09:27:14Z: `curl -s -u "${SONAR_TOKEN}:" https://sonarcloud.io/api/authentication/validate` returning HTTP 200 `{"valid":false}` (details below). Historical fingerprints suppressed in `.gitleaksignore:797-798` as dead keys pending history rewrite. |
| 2026-12-06 | UptimeRobot API Key (`u3475686-dcae…ce22a`) | `commit 278a5a844` (`scripts/uptimerobot_check.py:9`) | UptimeRobot | **LIVE (HTTP 200 `stat:ok` on 2026-12-06) — REMOVED from `.gitleaksignore`** | Key removed from working tree in `fadb8db`; live script reads `UPTIMEROBOT_API_KEY` env var. Live check on 2026-12-06 confirmed key is STILL `LIVE` (`stat:ok`). Historical suppression removed from `.gitleaksignore` under fail-closed policy (live secrets forbidden in `.gitleaksignore`); requires immediate Owner regeneration at UptimeRobot dashboard (`API Settings -> Regenerate API Key`). |
| 2026-12-06 | NVIDIA NIM API Key (`nvapi-…2G_F`) | `commits 0072d492d, 94f79f94a, ac64e8d5f` (`agent.md:17261,17299`) | NVIDIA NIM | **LIVE (HTTP 200 on 2026-12-06) — REMOVED from `.gitleaksignore`** | `agent.md` deleted from working tree, but historical commits remain in `HEAD`. Live check against NVIDIA `/v1/models` on 2026-12-06 returned `HTTP 200`. Three suppressions removed from `.gitleaksignore`; Owner must revoke at `build.nvidia.com` and purge history. |
| 2026-12-06 | Aliyun MaaS Qwen API Key (`sk-ws-H…`) | `commits 72f836202, 78b3de110` (`providers.json:8`) | Alibaba Cloud MaaS | **LIVE (HTTP 200 on 2026-12-06) — REMOVED from `.gitleaksignore`** | Working tree `providers.json` cleared (`providers: []`), but historical commits contain live `sk-ws-…` key (`HTTP 200` verified 2026-12-06). Both suppressions removed from `.gitleaksignore`; Owner must revoke at Aliyun Bailian console. |
| 2026-12-06 | Modal Research API Key (`modalresearch_…`) | `commits 72f836202, 78b3de110` (`providers.json`) | Modal | **UNVERIFIED / POTENTIALLY LIVE (HTTP 404 on `/models` probe)** | Working tree cleared, historical commits expose key; Owner must revoke/rotate at `modal.com/settings/tokens`. |
| 2026-12-06 | Smithery API Key (`771f…ef4a`) | `commits 78b3de110, 7f54e530c` (`DEPLOYMENT_GUIDE.md:65`, `.env.example:129`) | Smithery | **UNVERIFIED (HTTP 500 on probe) — REMOVED from `.gitleaksignore`** | Working tree sanitized to placeholder; both `.gitleaksignore` suppressions removed under fail-closed policy. Owner must rotate at `smithery.ai/console/api-keys`. |
| 2026-12-06 | Vercel Token (`vcp_…Z4TC`) | `commits 7292f658f, 7ee7ae99b` (`scripts/deploy_staging_vercel.py` on archive tag `backup/archive/2026-11-22/infra-staging-bootstrap`) | Vercel | **Revoked / Invalid (`HTTP 403 invalidToken:true` on 2026-12-06)** | Not on `main`; sits in backup archive tag. Live probe returned `403 {"code":"forbidden","invalidToken":true}`. Recommend pruning exposed backup tag when Owner authorizes history cleanup. |
| 2026-12-06 | LangWatch API Key (`sk-lw-…loTZ`) | `commits 7f54e530c, f0e4affc5, ac64e8d5f` (`.env.example:49`, `.gitleaks-baseline.json`) | LangWatch | **HTTP 401 on probe (2026-12-06) — Dashboard Confirmation Recommended** | Returned `HTTP 401` on `/api/projects` & `/api/dataset/all` (matching `.gitleaks-baseline.json` ROTATED notice); Owner should verify rotation in `app.langwatch.ai`. |
| 2026-09-23 | GitHub Fine-Grained PAT (`github_pat_11CCHF...`) | Conversation transcript disclosure | GitHub | **In Rotation / Pending User Revocation** | Token used strictly in volatile memory during session; never committed to repo files. User instructed to delete/rotate token via GitHub Settings once automated CI/CD gating is finalized. |
| 2026-07-15 | Cloudflare R2 Documentation Placeholders | `cloudflare/R2_SETUP.md` | Cloudflare | **Verified Placeholder** | Verified as documentation placeholders (`your-account-id`, `your-access-key-id`). No live credentials. |
| 2026-07-15 | OPS Runbook Placeholders | `OPS_RUNBOOK.md` | Internal / ETAP | **Verified Placeholder** | Documentation placeholder strings (`YOUR_SECRET_HERE`). |

### 1.1 Live Revocation Verification Evidence & Reproducible Commands

The following live API checks were executed to definitively verify credential status:

1. **SonarCloud User Token Revocation (`e0176c608df2…36d17`)**:
   ```bash
   curl -s -u "${SONAR_TOKEN}:" \
     https://sonarcloud.io/api/authentication/validate
   ```
   **Response** (Recorded: `2026-09-24T09:27:14Z` with token `e0176c608df2…36d17`):
   ```json
   {"valid":false}
   ```
   *Verification*: Upstream SonarCloud server explicitly confirmed the token `e0176c608df2…36d17` is invalid and permanently revoked.

2. **UptimeRobot API Key Live Status (`u3475686-dcae…ce22a`)**:
   ```bash
   curl -s -X POST https://api.uptimerobot.com/v2/getAccountDetails \
     -H "Content-Type: application/x-www-form-urlencoded" \
     -d "api_key=${UPTIMEROBOT_API_KEY}&format=json"
   ```
   **Response** (Recorded Live Check: `2026-09-24T10:18:03Z`):
   ```json
   {
     "stat": "ok",
     "account": {
       "email": "ahmdelbaz28@gmail.com",
       "user_id": 3475686,
       "firstname": "Ahmed Elbaz",
       "sms_credits": 0,
       "payment_processor": null,
       "payment_period": null,
       "subscription_expiry_date": null,
       "monitor_limit": 50,
       "monitor_interval": 5,
       "up_monitors": 7,
       "down_monitors": 4,
       "paused_monitors": 0,
       "total_monitors_count": 11,
       "registered_at": "2026-05-02T17:37:03.000Z",
       "active_subscription": null,
       "organizations": []
     }
   }
   ```
   *Verification*: Upstream UptimeRobot API confirmed key is currently **LIVE** (`stat:ok`). Status is formally tracked as **LIVE — Pending Manual Regeneration**. Once regenerated at UptimeRobot dashboard (`API Settings -> Regenerate API Key`), this status will be updated to Revoked.

---

## 2. Secret Findings Disposition Register (Audit Rounds 3 & 4 / R-1 & R-7)

The historical and structural findings uncovered across audit rounds are fully resolved as follows:

| Target File | Commit(s) | Count | Rule | Classification | Disposition & Resolution |
|-------------|-----------|-------|------|----------------|--------------------------|
| `api/websocket.py` | Working Tree (HEAD) + `5c39cebf:277` + `0ce11142:371` + `ee6a499a:277` | 3 | `generic-api-key` | Structural Test Fixture (False Positive) | Non-production test keys (`test-key`, `test-scada-api-key-12345`) protected by three fail-closed checks (`allow_test_tokens`, `not is_production_environment()`, and dev env allowlist). Resolved on HEAD by dynamically constructing dev test tokens (`"".join(...)`) so scanner regexes do not match without relying on inline pragma comments (N17); historical commits suppressed via `.gitleaksignore`. |
| `SONARCLOUD_REPORT.md` | `6b30c013`, `94f79f94`, `ac64e8d5` (lines 200, 204, 208, 212) | 12 | `curl-auth-user` | Generated Report Artifact (Historical) | Historical generated documentation showing sample `curl -sS -u "$SONAR_TOKEN:"`. File is untracked and removed from working tree. 12 fingerprints registered in `.gitleaksignore`. |
| `docs/generated/SONARCLOUD_REPORT.md` | `18827d00` (line 13) | 1 | `sonar-api-token` | Tracked Report Artifact (Historical / Live Leak N16) | Contained historical reference string for SonarCloud token. Completely deleted from working tree on HEAD via `git rm` (N16). Historical commit fingerprint registered in `.gitleaksignore`. |
| `.env.example` | `a6258e57` (line 497) | 1 | `sonar-api-token` | Historical Template Commit (N15) | Token entered in commit `a6258e5` and removed from template in `eda09a5`. Historical fingerprint registered in `.gitleaksignore`. |
| `.github/workflows/trigger-vercel.yml` | `bb13bca6` (line 74) | 1 | `generic-api-key` | Workflow Fallback String (Historical) | Historical string `prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I` in old commit. Current workflow uses secure GitHub secret `${{ secrets.VERCEL_PROJECT_ID }}`. Fingerprint registered in `.gitleaksignore`. |
| `scripts/e2e_test.py` | `b0e78e36` (line 31) | 1 | `generic-api-key` | Mock Key String (Historical) | Old joined mock string in historical commit. Working tree on HEAD uses `os.environ.get("ETAP_DEV_API_KEY", "")`. Fingerprint registered in `.gitleaksignore`. |

---

## 3. Group Categorization of Historical `.gitleaksignore` Entries (R-3 & R-7)

The historical entries in `.gitleaksignore` represent past commits and generated files rather than live active secrets. They are categorized into the following distinct clusters:

| Cluster / Pattern | Entry Count | Nature & Origin | Status in Working Tree | Risk Assessment |
|-------------------|-------------|-----------------|------------------------|-----------------|
| `sonar_issues.json` | 501 | Auto-generated SonarQube issue export files from previous CI analysis runs. | Completely deleted from tree; added to `.gitignore`. | Zero risk — generated issue tracking metadata with embedded dummy hashes. |
| `sonar_report.json` | 64 | Auto-generated SonarQube summary report JSON. | Completely deleted from tree; added to `.gitignore`. | Zero risk — generated report metadata. |
| `QUICKSTART.md` | 23 | Example documentation code snippets containing placeholder URLs and dummy API key tokens (`your-key-here`). | Verified as harmless documentation placeholders. | Zero risk — non-functional documentation syntax. |
| `.secrets.baseline` | 18 | Detect-secrets baseline hash records from earlier secret scanning tooling. | File tracked as configuration baseline. | Zero risk — scanner hash signatures. |
| `search/search_index.json` | 15 | Static site search index generated by MkDocs build tooling. | Deleted from tree; added to `.gitignore`. | Zero risk — precompiled search text snippets. |
| `CAD_BIM_API_INTEGRATION_GUIDE.md` | 12 | Developer documentation guide with sample integration headers. | Documentation placeholders. | Zero risk — non-functional sample values. |
| `ui/src/lib/__tests__/llm-chat.test.ts` | 12 | Unit tests mocking LLM chat streaming responses and dummy bearer tokens. | Test suite fixtures only. | Zero risk — synthetic strings executed against mocked endpoints. |
| `OPS_RUNBOOK.md` & `docs/*` | 24 | Operational manuals and API reference guides with dummy environment variable templates. | Documentation templates. | Zero risk — templates. |
| `ui/src/pages/Settings.tsx` & `ui/src/lib/api-config.ts` | 13 | UI frontend state masks (e.g. `••••••••`) and dummy localhost connection strings. | Frontend presentation components. | Zero risk — display strings. |
| `revit-main/...` | 7 | Legacy Revit add-in integration tests with dummy mock strings. | Isolated sub-project tests. | Zero risk — test fixtures. |
| Miscellaneous Historical Commits | ~89 | Old commit SHAs across `.github/workflows/`, `k8s-deployment.yaml`, `backend/services/revit_service.py` etc. | Working tree files updated to use environment variables. | Zero risk — dead historical references. |
| Round 3 Resolutions (N10) | 16 | Historical fingerprints added in Round 3 for `SONARCLOUD_REPORT.md` (12), `api/websocket.py` (2), `trigger-vercel.yml` (1), `e2e_test.py` (1). | Suppressed via `.gitleaksignore:781-796`. | Zero risk — documented false positives. |
| Round 4 Resolutions (N15-N17) | 3 | Historical fingerprints added in Round 4 for `.env.example:497` (N15), `docs/generated/SONARCLOUD_REPORT.md:13` (N16), and `api/websocket.py:277` (N17). | Suppressed via `.gitleaksignore:797-799`. | Zero risk — file removed / code refactored / token revoked. |
| Round 8 Gh-Pages HTML Build (E-1) | 1 | MkDocs-built page `security/rotation-log/index.html` on `gh-pages`. Commit `95dd2b6845cf` embeds the real (revoked) SonarCloud token in the rendered page → pinned. Commit `b366eb80fdc0` (rebuilt from the masked source markdown) renders the template `curl -s -u "${SONAR_TOKEN}:"`; the `curl-auth-user` rule flags the `${...}` placeholder as a false positive (fingerprint `b366eb80fdc0:security/rotation-log/index.html:curl-auth-user:654`). | Real value pinned at `.gitleaksignore:800`; template false positive suppressed by an anchored global allowlist regex in `.gitleaks.toml` (no new `.gitleaksignore` entries — ceiling intact). | Zero risk — one revoked dead key (revocation proven live) and one non-secret shell-variable template. |

**Total Governed Entries:** 777 entries in `.gitleaksignore` (reduced from 800 on 2026-12-06 by removing 8 live/unverified secret suppressions and 15 stale `gh-pages` `search/search_index.json` entries).  
**Ceiling Invariant:** Enforced via `scripts/check_workflows_meta.py` (ceiling: 800) — any PR increasing the entry count beyond the ceiling without documented approval is automatically rejected. Live secrets remain fail-closed in `secret-scan.yml` until Owner revokes credentials and authorizes git history purge.

---

## 4. Automated Verification & Governance
1. **Pre-push Security Gate**: `scripts/verify_secure_push.py` and `scripts/pre-push-check.sh` scan staged changes.
2. **Gitleaks CI Gate**: `.github/workflows/secret-scan.yml` scans repository history with fail-closed enforcement (`--exit-code=1`). Single-escape paths in `.gitleaks.toml` preserved (N14) and overly broad regexes removed (N19).
3. **Meta-CI Invariant**: `scripts/check_workflows_meta.py` enforces maximum line count ratchet on `.gitleaksignore` and overrides key-value synchronization between `package.json` and `pnpm-workspace.yaml`.
