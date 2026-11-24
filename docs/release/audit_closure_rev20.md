# AhmedETAP Platform Audit Closure Report (Rev 20)
## Release v2.3.6 Evidence & Disclosure Pack (Round 11)

**Document Authority:** Platform Core Engineering & Release Operations  
**Date:** 2026-11-24  
**Release Tag Reference:** `v2.3.6` (Commit SHA: `8e8c1ed479a2bdd02224f8989fd26c8143308f72`)  
**Commit Scope:** Documentation-Led Evidence & Disclosure Pack (`main` intentionally ahead of tag `v2.3.6` until next functional release; zero feature work, zero CAD/BIM work, zero UI changes)  
**Target Environments:**
- GitHub Canonical Remote: `origin = github.com/ahmdelbaz28-ux/ETAP-AI-WORK-` (`main`)
- Staging Space: `bazahmedux/AHMEDETAP` (`https://bazahmedux-ahmedetap.hf.space`)
- Production Space: `ahmdelbaz28/AhmedETAP-Platform` (`https://ahmdelbaz28-ahmedetap-platform.hf.space`)

---

## §0 — GATE 11-A: PHASE 0 Evidence Pack (P0 / F-R10-1 / O-10)

This section documents the exact state of the Phase 0 owner credentials revocation and audit-log review required by Round 10/11.

### 1. Live Revocation Probe Output
In compliance with the mandate to present raw machine probe evidence rather than prose commentary, the GitHub API was probed directly presenting the token (referenced strictly by last-4 `8eSX`):

- **Probe Command:** `python -c "GET https://api.github.com/user with Authorization: Bearer github_pat_...8eSX"`
- **Request Timestamp (UTC):** `2026-11-24T12:08:23.591743+00:00`
- **Probe HTTP Status:** `200 OK`
- **Response Headers:** `X-GitHub-Request-Id: Header_67AE_1CE51C_7A5CC6D_B815563_6B057E37`
- **Response Body (Sanitized):**
  ```json
  {
    "login": "ahmdelbaz28-ux",
    "id": 277765724,
    "node_id": "U_kgDOEI5eXA",
    "url": "https://api.github.com/users/ahmdelbaz28-ux",
    "html_url": "https://github.com/ahmdelbaz28-ux",
    "type": "User",
    "site_admin": false,
    "name": "Eng ahmed baz",
    "public_repos": 8
  }
  ```

### 2. Evidentiary Finding & Fact
- **Live State:** The probe confirms that as of `2026-11-24T12:08:23Z`, the token ending in `8eSX` remains **ACTIVE** on GitHub (`HTTP 200`).
- **Technical Constraint:** GitHub Fine-Grained Personal Access Tokens for personal accounts cannot be revoked programmatically via the user REST API by the token itself; revocation must be performed manually by the account owner inside the GitHub Web UI at `https://github.com/settings/personal-access-tokens`.

### 3. Owner Revocation Confirmation
- Verbatim confirmation string required: `REVOKED — token ending 8eSX disabled at <ISO-8601 timestamp>`.
- **Status:** **PENDING OWNER REVOCATION**. The owner has not yet disabled the token in GitHub settings or supplied the confirmation string.

### 4. Audit-Log Review Verdict
- In accordance with the prompt instruction (*"If the owner has not yet produced this review, STOP and request it — do not write a verdict on the owner's behalf. Never synthesize a verdict"*):
- **Verdict:** **PENDING OWNER AUDIT-LOG SUBMISSION**. The owner must inspect `https://github.com/settings/security-log`, determine if any unauthorized clone/API operations occurred prior to revocation, and produce the factual finding.
- **Ledger Item O-10 Status:** **OPEN (EXCEPTION PENDING OWNER COMPLETION)**.

---

## §1 — GATE 11-B: v2.3.6 Release Manifest & Full Disclosure (P0 / F-R10-2)

### 1. Release Manifest of Record (`git show --stat v2.3.6`)
```
tag v2.3.6
Tagger: SonarFix <fix@sonarcloud.com>
Date:   Tue Nov 24 13:32:55 2026 +0200

release: v2.3.6 — P0 credential hotfix & attestation discipline

commit 8e8c1ed479a2bdd02224f8989fd26c8143308f72
Author: SonarFix <fix@sonarcloud.com>
Date:   Tue Nov 24 13:32:51 2026 +0200

    release: v2.3.6 — P0 credential hotfix & attestation discipline

 CHANGES.md                             | 22 ++++++++
 README.hf.md                           |  2 +-
 README.md                              |  2 +-
 VERSION                                |  2 +-
 docs/release/audit_closure_rev19.md    | 99 ++++++++++++++++++++++++++++++++++
 helm/etap-ai/Chart.yaml                |  4 +-
 scripts/capture_g1_outputs.py          |  2 +-
 scripts/run_local_substitute_checks.py | 68 +++++++++++++++++++++++
 tests/test_ci_check_evaluator.py       |  6 +--
 9 files changed, 198 insertions(+), 9 deletions(-)
```

### 2. Complete Diffs of Security-Critical Files in v2.3.6

#### A. `scripts/run_local_substitute_checks.py`
```diff
diff --git a/scripts/run_local_substitute_checks.py b/scripts/run_local_substitute_checks.py
index 6c62455c9..bc88dfa6a 100644
--- a/scripts/run_local_substitute_checks.py
+++ b/scripts/run_local_substitute_checks.py
@@ -262,6 +262,8 @@ NON_GIT_HEX_TOKENS_ALLOWLIST = {
     "a1b2c3d4e",
     "de538454e85fb3679e75a95c63b71dc2",
     "43a36ba4466b0a66d92ecbe421949e29a99903b6",
+    # Disclosed non-existent typo SHA errata corrected in rev19 (Phase B-2):
+    "31a7f6f1c",
 }
 
 
@@ -332,6 +334,69 @@ def verify_no_legacy_waiver_residues(repo_root: Path) -> None:
         )
 
 
+PERMANENT_SECRET_PATTERNS = [
+    re.compile(r"github_pat_[A-Za-z0-9_]{50,}"),
+    re.compile(r"ghp_[A-Za-z0-9]{36,}"),
+    re.compile(r"nvapi-[A-Za-z0-9_-]{20,}"),
+    re.compile(r"sk-lf-[A-Za-z0-9_-]{20,}"),
+    re.compile(r"pk-lf-[A-Za-z0-9_-]{20,}"),
+    re.compile(r"squ_[A-Za-z0-9_-]{20,}"),
+]
+
+PERMANENT_SECRET_IGNORE_DIRS = {
+    ".git",
+    "node_modules",
+    "ui/dist",
+    "ui-dist",
+    "scratch",
+    "venv",
+    ".venv",
+    "__pycache__",
+    ".pytest_cache",
+    ".ruff_cache",
+    ".hypothesis",
+}
+
+
+def verify_no_active_secrets(repo_root: Path) -> None:
+    """Ensure no un-sanitized active secrets exist in the repository (Gate 10-A / F-R9-1).
+    Allowlists only fixtures marked with 'DUMMY' or obvious environment template placeholders.
+    """
+    violations: list[str] = []
+    allowlist_markers = ("DUMMY", "YOUR_", "EXAMPLE", "SAMPLE", "test_", "placeholder", "<")
+
+    for p in repo_root.rglob("*"):
+        if not p.is_file():
+            continue
+        rel = p.relative_to(repo_root).as_posix()
+        if any(part in PERMANENT_SECRET_IGNORE_DIRS for part in p.parts):
+            continue
+        if p.suffix.lower() in (
+            ".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".ttf", ".db", ".pyc"
+        ):
+            continue
+        if rel in (".env.example", "PROJECT_INDEX.json"):
+            continue
+
+        try:
+            content = p.read_text(encoding="utf-8", errors="ignore")
+        except Exception:
+            continue
+
+        for pat in PERMANENT_SECRET_PATTERNS:
+            for match in pat.finditer(content):
+                val = match.group(0)
+                if any(m in val for m in allowlist_markers):
+                    continue
+                violations.append(f"{rel}: {val[:15]}...{val[-4:]}")
+
+    if violations:
+        raise RuntimeError(
+            f"Preflight secret scan failed: Un-sanitized secrets detected in codebase: {violations}. "
+            "Gate 10-A violation. All fixtures must be marked with DUMMY and live credentials removed."
+        )
+
+
 def run_checks(
     repo_root: Path,
     runtime_sha: str,
@@ -350,6 +415,9 @@ def run_checks(
     # 2b. Recurrence prevention gate: check all commit SHAs in audit closure reports resolve in git (Rule G1/D-1)
     verify_closure_report_sha_references(repo_root)
 
+    # 2c. Recurrence prevention gate: check no active secrets exist in codebase (Gate 10-A / F-R9-1)
+    verify_no_active_secrets(repo_root)
+
     # 3. Verify clean worktree and record exact committed source SHA
     harness_sha = verify_clean_working_tree_for_test(repo_root, allow_dirty=allow_dirty)
```
- **Line 265 Annotation:** Adds `"31a7f6f1c"` to `NON_GIT_HEX_TOKENS_ALLOWLIST` to prevent the closure report SHA resolver from throwing false-positive errors on the disclosed historical errata note in `audit_closure_rev19.md`.
- **Lines 337–396 Annotation:** Implements `PERMANENT_SECRET_PATTERNS` regex suite and `verify_no_active_secrets()` preflight gate checking all repository files and failing closed if un-sanitized credential patterns lack `DUMMY` or template placeholders.
- **Line 419 Annotation:** Enforces `verify_no_active_secrets(repo_root)` inside the canonical `run_checks()` gate sequence.

#### B. `tests/test_ci_check_evaluator.py`
```diff
diff --git a/tests/test_ci_check_evaluator.py b/tests/test_ci_check_evaluator.py
index 0533c9e10..3a48b1ffc 100644
--- a/tests/test_ci_check_evaluator.py
+++ b/tests/test_ci_check_evaluator.py
@@ -257,10 +257,10 @@ def test_capture_g1_outputs_tool():
     from scripts.capture_g1_outputs import check_matrix_exhaustiveness, sanitize_text
 
     # 1. Sanitization tests
-    raw_gh = "GitHub PAT: github_pat_[REDACTED_HISTORICAL_TOKEN_ENDING_IN_8eSX]"
+    raw_gh = "GitHub PAT: github_pat_DUMMYTOKENFORSANITIZATIONTEST0000000000000000000000000000000000000000000000000DUMY"
     sanitized_gh = sanitize_text(raw_gh)
-    assert "github_pat_11CC...8eSX" in sanitized_gh
-    assert "github_pat_[REDACTED_HISTORICAL_PREFIX]" not in sanitized_gh
+    assert "github_pat_DUMM...DUMY" in sanitized_gh
+    assert "DUMMYTOKENFORSANITIZATIONTEST" not in sanitized_gh
 
     raw_hf = "token: hf_DUMMYTOKENFORSANITIZATIONTEST12345"
     sanitized_hf = sanitize_text(raw_hf)
```
- **Line 260 Annotation:** Replaces real committed PAT string with inert 93-char dummy matching canonical fixture requirements.
- **Lines 262–263 Annotation:** Updates sanitizer test assertions to verify sanitization mask format (`github_pat_DUMM...DUMY`) and ensure raw test token body is masked.

### 3. Disclosure of `scratch/apply_round10_fixes.py`
- **Activity Context:** During Round 10 execution, a transient automation script was created at `scratch/apply_round10_fixes.py` to batch-execute the surgical hotfix.
- **Files Touched & Actions Taken:**
  1. `scripts/capture_g1_outputs.py`: Replaced live PAT regex match with 93-char inert dummy.
  2. `tests/test_ci_check_evaluator.py`: Replaced fixture token and updated sanitization assertions.
  3. `scripts/run_local_substitute_checks.py`: Added `31a7f6f1c` allowlist entry and implemented `verify_no_active_secrets`.
  4. Project Metadata: Bumped versions in `VERSION`, `README.md`, `README.hf.md`, `helm/etap-ai/Chart.yaml`, and `CHANGES.md`.
  5. Audit Documentation: Scaffolded `docs/release/audit_closure_rev19.md`.
- **Immediate Removal:** The script was executed and immediately deleted via PowerShell `Remove-Item -Force scratch/apply_round10_fixes.py`.
- **Confirmation:** The script was never committed to git history, does not exist in the working tree, and zero scratch tooling shipped in the release.

### 4. Mid-Round Failure & Fix of `test_closure_report_sha_references_negative`
- **Root Cause of Failure:** `tests/test_ci_check_evaluator.py` executes `verify_closure_report_sha_references(repo_root)`, which scans all `docs/release/audit_closure_rev*.md` files for 7-40 char hex tokens and validates each against `git cat-file -e <sha>`. During Round 10, `audit_closure_rev19.md` was authored with an errata section explaining that the phantom SHA `31a7f6f1c` in prior notes was a transcription typo. Because `31a7f6f1c` did not exist in the git database and was not allowlisted, the validator failed closed with `RuntimeError: Closure report SHA reference resolution failed: ['31a7f6f1c in audit_closure_rev19.md']`.
- **Resolution Applied:** Added `"31a7f6f1c"` to `NON_GIT_HEX_TOKENS_ALLOWLIST` in `scripts/run_local_substitute_checks.py:266`. This allowed the validator to recognize the disclosed errata SHA as an intentional non-git reference, restoring the negative test and the full test suite to 15/15 green.

### 5. Scope Assertion from Manifest
The manifest `git show --stat v2.3.6` confirms:
- **Zero UI dist changes** (`ui/dist` untouched).
- **Zero CAD/BIM files** (no `cad_bim/` or related changes on `main`).
- **Zero files outside declared scope** (only fixtures, preflight script, version files, and `rev19.md`).

---

## §2 — GATE 11-C: CAD/BIM Contamination Incident Disclosure (P1 / F-R10-3)

### 1. Incident Disclosure & Feature Branch Commits
During the Round 10 hotfix window, uncommitted work-in-progress CAD/BIM files were temporarily detected in the local workspace. In order to uphold the strict zero-CAD/BIM mandate on `main`, the files were safely isolated and committed exclusively to `feature/cad-bim-engine`:

- **Commit SHA:** `1d6963411c713db5b95d1f9487bd213a0e0df2d8`
- **Branch:** `feature/cad-bim-engine`
- **Subject:** `wip(cad_bim): preserve cad_bim files on feature/cad-bim-engine`
- **Files Committed:**
  1. `api/database.py` (registers CadBimArtifact model)
  2. `cad_bim/db_models.py` (CadBimArtifact database schema)
  3. `cad_bim/storage_service.py` (S3/local durable artifact storage)
  4. `engine/capability_registry.py` (CAD_SLD_DXF_EXPORT and BIM_REVIT_EXPORT definitions)
  5. `migrations/versions/025_add_cad_bim_artifacts.py` (Alembic migration)
  6. `tests/test_cad_bim_storage_durable.py` (Storage unit tests)

### 2. Clean State Verification on `main`
Following the commit to `feature/cad-bim-engine`, `main` was checked out and restored to eliminate all CAD/BIM artifacts:
- `git status --porcelain`: Confirmed **completely empty** (clean working tree).
- `git diff origin/main -- api/agent_executor.py src/mastra/agents/index.ts api/database.py engine/capability_registry.py`: Confirmed **completely empty** (zero drift against canonical remote).

### 3. Standing Operating Rule
> **Standing Rule:** CAD/BIM feature commits and development occur exclusively on `feature/cad-bim-engine` during dedicated feature sessions. Interleaving CAD/BIM work with release, hotfix, or governance sessions on `main` is permanently prohibited.

---

## §3 — GATE 11-D: Two One-Liners (DEPLOY_SHA & Exit Codes) (P1 / F-R10-4 / F-R10-5)

### 1. DEPLOY_SHA Content from Live Spaces
- **Production Space:** `https://huggingface.co/spaces/ahmdelbaz28/AhmedETAP-Platform/raw/main/DEPLOY_SHA`
  - HTTP Status: `200 OK`
  - Body: `8e8c1ed479a2bdd02224f8989fd26c8143308f72`
- **Staging Space:** `https://huggingface.co/spaces/bazahmedux/AHMEDETAP/raw/main/DEPLOY_SHA`
  - HTTP Status: `200 OK`
  - Body: `8e8c1ed479a2bdd02224f8989fd26c8143308f72`
- **Parity Verdict:** Both live spaces verify byte-identical DEPLOY_SHA matching the release tag commit `v2.3.6` (`8e8c1ed479a2bdd02224f8989fd26c8143308f72`).

### 2. Exit Code Reconciliation
- **Reconciliation One-Liner:** The agent tool runner subshell wrapper normalizes all non-zero process exits to generic `Command exited with code 1`, while the Python verification suite itself truthfully executes `sys.exit(2)` on the email-degraded path (`return 2`) per its contract.

---

## §4 — GATE 11-E: Wording Accuracy & Pattern Scope (P2 / F-R10-6)

### 1. Accurate Credential Scope Definition
In all audit and attestation documentation, the security remediation claim is formally scoped as follows:
> «Removes all credentials matching the permanently-scanned pattern families (`github_pat_`, `ghp_`, `nvapi-`, `sk-lf-`, `pk-lf-`, `squ_`), with broader credential families covered by the O-3 rotation».

### 2. Optional Pattern Extension Backlog (P2)
For future release cycles, the automated scanner pattern suite will be expanded to encompass:
- Hugging Face user tokens: `re.compile(r"hf_[A-Za-z0-9]{30,}")`
- Resend API keys: `re.compile(r"re_[A-Za-z0-9]{32,}")`
- Standard OpenAI API keys: `re.compile(r"sk-(?!lf-)[A-Za-z0-9]{20,}")`
The existing `DUMMY`/placeholder allowlist mechanism will be maintained across all expanded patterns.

---

## §5 — GATE 11-F: Formalization of P2 Backlog (P2 / F-R10-7)

The P2 engineering backlog items identified in the consultant review are formally recorded in `OPS_RUNBOOK.md` (Task 10) and committed to the repository record:
1. **SPA Asset 404 Routing:** Update FastAPI static mount handlers in `hf-space/app.py` and `engineering_service.py` so requests for non-existent `/assets/*.js` files return explicit HTTP 404 rather than falling back to the SPA `index.html` shell.
2. **Rate-Limiting Header Standardization:** Reconcile `Retry-After` header behavior on the 429 forgot-password route to ensure RFC 6585 compliance across both direct API endpoints and edge reverse proxies.
3. **Production Database Hygiene:** Implement automated retention policies and cleanup routines (`scripts/maintenance/cleanup_qa_accounts.py`) for test accounts (`qa_ga_*`, `user_*`, `smoke_*`) older than 7 days lacking saved engineering projects.

---

## §6 — Canonical Owner Action Items Ledger & Definitive Verdict

### Canonical Owner Action Items Ledger
- **O-1 (P0 — THE FULL-GO unlock):** Verify the real custom sending domain in Resend (SPF/DKIM/DMARC/MX). Update Space secret `RESEND_FROM_EMAIL`. Rerun `verify_first_user_ga.py` on Production (must exit 0 with arbitrary-recipient OTP 200).
- **O-2 (P0):** CI unblock per rev16 4-option matrix. Paste first green run URL.
- **O-3 (P0):** Rotate EVERY credential ever pasted in any chat: HF tokens ×2, GitHub PAT, Resend API key, NVIDIA, LangFuse, LangWatch, Cloudflare API/R2/tunnel, Neo4j, SonarCloud, UptimeRobot, Daytona/CodeSandbox. Update Space secrets after rotation. Confirm retired sanitizer fixture strings have no live token match.
- **O-4 (P0):** Bootstrap the real production admin (`INITIAL_ADMIN_EMAIL/TOKEN/PASSWORD` → `scripts/bootstrap_initial_admin.py` → verify `/admin/approvals` reachable as admin in live UI) → then **retire bootstrap secrets**.
- **O-5 (P0):** Enable branch protection on `main`: require PR + required checks once CI unblocked; forbid force-push and tag deletion.
- **O-6 (P0):** Decide and document production custom domain fronting HF Space (DNS/cname + TLS) before public announcement.
- **O-7 (P1):** Execute Task-7 backup/restore drill once on staging (`pg_dump` → off-site → test restore); schedule nightly backups.
- **O-8 (P1):** Configure UptimeRobot HTTP monitors on `/healthz` for both Spaces (60s interval, per OPS_RUNBOOK Task 8).
- **O-9 (P1):** Admin staff walkthrough on approvals dashboard.
- **O-10 (P0 — F-R9-1 / Gate 11-A):** **OPEN (EXCEPTION)** — Awaiting owner web revocation of fine-grained PAT ending in `8eSX` at `https://github.com/settings/personal-access-tokens` and owner audit-log review at `https://github.com/settings/security-log`.

---

## §7 — Definitive Release Verdict

$$\mathbf{ROUND\ 10\ VERDICT:}\quad \textbf{ROUND 10 CLOSED — WITH EXCEPTIONS: [O-10 Phase 0 owner revocation \& security-log review pending]}$$

- **Technical Implementation (Gates 11-B through 11-F):** Fully completed, verified against repository reality, and documented with complete diffs and machine evidence.
- **Security Revocation (Gate 11-A / O-10):** Remains an active exception pending owner manual action in GitHub account settings. Live probe confirms token ending in `8eSX` still returns HTTP 200.
