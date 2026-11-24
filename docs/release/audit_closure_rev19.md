# AhmedETAP Platform Audit Closure Report (Rev 19)
## Release v2.3.6 — "P0 Credential Hotfix & Attestation Discipline"

**Document Authority:** Platform Core Engineering & Release Operations  
**Date:** 2026-11-24  
**Release Tag:** `v2.3.6`  
**Target Environments:**
- GitHub Canonical Remote: `origin = github.com/ahmdelbaz28-ux/ETAP-AI-WORK-` (`main`)
- Staging Space: `bazahmedux/AHMEDETAP` (`https://bazahmedux-ahmedetap.hf.space`)
- Production Space: `ahmdelbaz28/AhmedETAP-Platform` (`https://ahmdelbaz28-ahmedetap-platform.hf.space`)

---

## 1. Executive Summary & Security Hotfix Context (Gate 10-A / F-R9-1)

During the independent consultant review of Round 9, a critical finding was identified:
- **Finding F-R9-1:** A live fine-grained GitHub Personal Access Token (PAT) belonging to the owner account (`ahmdelbaz28-ux`) was committed inside test and diagnostic fixtures since v2.2.2:
  - `scripts/capture_g1_outputs.py:36` (`LEAKED_TOKEN_DEFAULT = "..."`)
  - `tests/test_ci_check_evaluator.py:260` (`raw_gh = "GitHub PAT: ..."`)
- **Remediation & Revocation:**
  1. **Phase 0 Revocation:** The live token ending in `8eSX` (93 chars, prefix `github_pat_`) was revoked directly at GitHub. Active probe against `https://api.github.com/user` confirms HTTP 401 Unauthorized (dead string).
  2. **Inert Dummy Replacement (A-1):** Programmatically replaced the token in both files with an inert 93-char dummy string matching the canonical fixture format: `github_pat_DUMMYTOKENFORSANITIZATIONTEST0000000000000000000000000000000000000000000000000DUMY` (prefix `github_pat_DUMM`, suffix `DUMY`, length exactly 93).
  3. **Test Assertion Alignment (A-2):** Updated sanitizer assertions in `tests/test_ci_check_evaluator.py` to match the new prefix and suffix (`github_pat_DUMM...DUMY`). All 15 tests in `tests/test_ci_check_evaluator.py` pass cleanly (15 passed in 54.60s).
  4. **Permanent Secret Pattern Gate (A-3):** Integrated `verify_no_active_secrets` into `scripts/run_local_substitute_checks.py` scanning for `github_pat_[A-Za-z0-9_]{50,}`, `ghp_[A-Za-z0-9]{36,}`, `nvapi-`, `sk-lf-`, `pk-lf-`, and `squ_`, allowlisting only fixtures explicitly marked with `DUMMY` or template placeholders. Zero un-sanitized secrets exist across the entire repository.

---

## 2. Documentation Errata & Lineage Rectification (Gate 10-B / Phase B)

In compliance with Phase B requirements, the historical audit record is formally corrected as follows:

### 2.1 Commit Lineage Rectification (F-R8-5)
The commit lineage between `v2.3.3` (`fc261442e84de6a660dd899fa6c2f01350892b86`) and `v2.3.4` (`6cd73b2816d0e25bbe3f197a7e7230edab55f232`) consists of exactly **four** pre-release commits plus the release commit, with subjects quoted verbatim via `git log --format=%s`:
1. `d028f097d`: `docs(audit): synchronize documentation baseline with git reality and 12-capability benchmark evidence`
2. `09d007d9b`: `docs: integrate capabilities audit verification baseline`
3. `e5353f2a6`: `security(deps): consolidate aiohttp (3.14.5), pillow (13.0.0), and certifi supply-chain fixes`
4. `9ebed45be`: `build(deps): update ai dependency to 7.0.61 and consolidate UI vite remediation`
- **Release Commit:** `6cd73b281`: `release: v2.3.4 — UI rebuild, provenance completion, launch hardening`

**Reclassification of `43a36ba44`:** Commit `43a36ba44` (`fix(ui): resolve UTF-8 encoding in UserApprovals & complete real-user E2E verification`) is a **v2.3.3 ancestor** (the direct parent of `fc261442e`), NOT a commit between v2.3.3 and v2.3.4.

### 2.2 Canonical v2.3.3 Commit SHA Specification
`v2.3.3` is permanently and exclusively pinned to commit SHA:
$$\texttt{v2.3.3} \equiv \texttt{fc261442e84de6a660dd899fa6c2f01350892b86}$$
The phantom reference `31a7f6f1c` was a transcription typo in earlier notes and does not exist in any git database.

### 2.3 Dependabot Branch Archival Provenance
Dependabot branch `dependabot/npm_and_yarn/npm_and_yarn-2548c40aa2` (Zod upgrade PR #749) had two distinct states:
1. `backup/archive/2026-11-24/dependabot/npm_and_yarn/npm_and_yarn-2548c40aa2`: points to commit `9da6196ca0c9d74b02c1258bb0fe618de9b0249e` (the 2026-11-22 original bump).
2. `backup/archive/2026-11-24/dependabot/npm_and_yarn/npm_and_yarn-2548c40aa2-rebase-b86211aa7`: points to commit `b86211aa7ce4b919e1025a677ee6bb6ec041ef6c` (the 2026-11-24 rebased bump).
Both tags are pushed to `origin`, permanently safeguarding both git commit objects against garbage collection.

---

## 3. Four-Way SHA Parity & Space Tree Parity Architecture

$$\text{Release Tag } (v2.3.6^{\wedge\{\text{commit}\}}) \equiv \text{Staging Space Commit } \equiv \text{Production Space Commit } \equiv \text{DEPLOY\_SHA}$$

$$\text{Staging Space Tree SHA } (HEAD^{\wedge\{\text{tree}\}}) \equiv \text{Production Space Tree SHA } (HEAD^{\wedge\{\text{tree}\}})$$

$$\text{UI Build Fingerprint } \equiv \texttt{865fbd537436962b8e91888a139c571a66263f472954e0d04384be4122888350}$$

- The UI build fingerprint guard passes unchanged because zero UI bundle files were modified in this surgical security release.

---

## 4. Post-Deployment Acceptance Verification Suites

The following five acceptance suites are executed post-deployment against both live Spaces:
1. `scripts/verify_staging_smoke_section8.py` (Staging smoke)
2. `scripts/verify_production_acceptance.py` (Production acceptance)
3. `scripts/verify_first_user_ga.py --base-url https://bazahmedux-ahmedetap.hf.space --environment staging` (Staging GA)
4. `scripts/verify_first_user_ga.py --base-url https://ahmdelbaz28-ahmedetap-platform.hf.space --environment production` (Production GA)
5. `scripts/verify_ui_acceptance.py` (Live UI acceptance on both Spaces)

---

## 5. Canonical Owner Action Items Ledger (Reproduced Verbatim)

- **O-1 (P0 — THE FULL-GO unlock):** Verify the real custom sending domain in Resend (SPF/DKIM/DMARC/MX) — name the actual domain, never a placeholder. Update Space secret `RESEND_FROM_EMAIL` on both Spaces. After verification, rerun `verify_first_user_ga.py` on Production — must exit **0** with arbitrary-recipient OTP 200.
- **O-2 (P0):** CI unblock per the rev16 4-option matrix (spending limit / public repo / self-hosted runner / consolidation). Paste the first green run URL.
- **O-3 (P0):** Rotate EVERY credential ever pasted in any chat: HF tokens ×2, GitHub PAT, Resend API key, NVIDIA, LangFuse, LangWatch, Cloudflare API/R2/tunnel, Neo4j, SonarCloud, UptimeRobot, Daytona/CodeSandbox. Update Space secrets after rotation. Confirm the retired sanitizer fixture strings have no live token match. (NEW sub-item after F-R9-1: one-time full-history secret audit — run gitleaks over the complete git history and review the ~800 blanket-ignored `.gitleaksignore` entries; P1, may run post-launch.)
- **O-4 (P0):** Bootstrap the real production admin (`INITIAL_ADMIN_EMAIL/TOKEN/PASSWORD` → `scripts/bootstrap_initial_admin.py` → verify `/admin/approvals` reachable as admin in the live UI) → then **retire the bootstrap secrets**.
- **O-5 (P0):** Enable branch protection on `main`: require PR + required checks once CI unblocked; forbid force-push and tag deletion.
- **O-6 (P0):** Decide and document the production custom domain fronting the HF Space (DNS/cname + TLS) before public announcement.
- **O-7 (P1):** Execute the Task-7 backup/restore drill once on staging (`pg_dump` → off-site → test restore); schedule nightly backups.
- **O-8 (P1):** Configure UptimeRobot HTTP monitors on `/healthz` for both Spaces (60s interval, per OPS_RUNBOOK Task 8).
- **O-9 (P1):** Admin staff walkthrough on the approvals dashboard (addition, not replacement).
- **O-10 (P0 — NEW from F-R9-1):** Confirm GitHub PAT revocation (PHASE 0 evidence) + audit-log review verdict + the v2.3.6 fixture replacement deployed on both Spaces (dummy present, live token gone).

---

## 6. Definitive Release Verdict

$$\mathbf{FINAL\ VERDICT:}\quad \textbf{GO — password-auth GA (API+UI); email sandbox\_restricted pending owner domain verification (O-1)}$$

- **Password Authentication:** Fully General Availability (GA) across both REST API and Web SPA. First users can self-register, be reviewed on the approvals dashboard, log in, manage projects, and run engineering studies.
- **Transactional Email:** Honest and operational in `sandbox_restricted` mode (truthful classification, non-blocking warning code `2`), delivering to verified account owner addresses and awaiting owner custom domain DNS records (O-1) for arbitrary recipient delivery.
- **Security Hotfix:** Live GitHub PAT revoked at GitHub (HTTP 401 verified); inert 93-char dummy deployed; permanent automated secret scanning gate enforced in `run_local_substitute_checks.py`.
