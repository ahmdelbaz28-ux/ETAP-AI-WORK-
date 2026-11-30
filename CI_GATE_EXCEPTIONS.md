# CI Gate Exceptions & Allowlist Registry

**Version:** 1.0.0  
**Effective Date:** 2026-10-07  
**Enforcement:** `.github/workflows/anti-greenwash.yml`  
**Owner:** Platform Core Team / Eng. Ahmed Elbaz  

---

## 1. Objective & Security Policy

AhmedETAP enforces a strict **Zero-Greenwashing / Fail-Closed** policy across all CI/CD workflows and deployment gates.
Silent error swallowing via `continue-on-error: true`, `|| true`, `|| exit 0`, or `--admin` bypass flags is strictly forbidden in:
- Production Deployment workflows (`cd.yml`, `deploy-*.yml`)
- Release gates (`release-gate.yml`)
- Security & Secret scanners (`secret-scan.yml`, `security.yml`, `security-audit.yml`)
- Core testing & compliance verification pipelines (`integration-tests.yml`, `no-mock-in-prod.yml`, `test.yml`)

Any legitimate, non-greenwashing exception (such as cleanup of test background processes or non-fatal diagnostic log fetching) must be explicitly registered and documented in this registry.

---

## 2. Approved CI Exception Registry

| ID | Workflow File | Pattern / Target | Rationale & Non-Greenwash Proof | Owner | Review Date |
|---|---|---|---|---|---|
| `EXC-001` | `.github/workflows/integration-tests.yml` | `pkill -f "engineering_service.py" 2>/dev/null \|\| true` | Post-test teardown cleanup of background mock servers. Failure to kill already terminated processes is non-fatal to test outcome. | Core Infra | 2027-01-01 |
| `EXC-002` | `.github/workflows/load-test.yml` | `pkill -f "engineering_service.py" 2>/dev/null \|\| true` | Teardown cleanup of local benchmarking daemon after load suite completion. | Performance Team | 2027-01-01 |
| `EXC-003` | `.github/workflows/security.yml` | `sudo rm -rf ... 2>/dev/null \|\| true` | Runner disk-space pre-clean in ephemeral container runner. Non-fatal if directories do not exist. | CI Team | 2027-01-01 |
| `EXC-004` | `.github/workflows/docker-validation.yml` | `docker rmi ... 2>/dev/null \|\| true` | Post-build cleanup of intermediate test container images on self-hosted runners. | DevOps | 2027-01-01 |
| `EXC-005` | `.github/workflows/etap-infra-integration.yml` | `kubectl -n etap logs ... \|\| true` | Diagnostic post-failure log dump gathering for GitHub Action summary. Actual gate assertions follow separately. | Kubernetes Team | 2027-01-01 |
| `EXC-006` | `.github/workflows/no-mock-in-prod.yml` | `grep ... 2>/dev/null \|\| true` | Subshell grep match collector. Captures outputs to `$matches` variable; downstream assertion fails closed if `$matches` is non-empty. | Security Team | 2027-01-01 |
| `EXC-007` | `.github/workflows/npm-audit.yml` | `grep -vE ... \|\| true` | Pipe exception parser for GHSA allowlist extraction. Handled downstream by Node validator. | AppSec Team | 2027-01-01 |
| `EXC-008` | `.github/workflows/ci.yml` | `sudo rm -rf ... 2>/dev/null \|\| true` | Runner disk-space pre-clean in GitHub-hosted ephemeral runner to prevent out-of-disk failures during container build. | CI Team | 2027-01-01 |
| `EXC-009` | `.github/workflows/nightly-regression.yml` | `pip cache purge \|\| true; docker image prune ... \|\| true` | Scheduled cron runner cache cleanup between nightly regression runs. | Core Infra | 2027-01-01 |
| `EXC-010` | `.github/workflows/hf-production-tests.yml` | `curl -sf -m 15 "$HF_SPACE_URL/health" > /dev/null 2>&1 \|\| true` | Non-blocking HTTP wake probe sent when HF Space stage is reported as SLEEPING; subsequent polling strictly requires stage to reach RUNNING before smoke suite executes. | DevOps | 2027-01-01 |
| `EXC-011` | `.github/workflows/rollback.yml` | `"$ALERT_WEBHOOK" \|\| true` | Best-effort webhook notification post-rollback; actual rollback gate status remains strictly bound to container health. | SRE Team | 2027-01-01 |
| `EXC-012` | `.github/workflows/security-audit.yml` | `grep ... \|\| true` | Pipe collector for grep zero-match exit code suppression when assigning match counts to shell variables. | Security Team | 2027-01-01 |
| `EXC-013` | PR Checks / Snyk Cloud | `security/snyk (ahmdelbaz28-ux)` | Cloud dependency scan report (1 failing check). Transitive security pins (`protobuf>=5.29.6`, `urllib3>=2.8.0`, `nltk>=3.10.3`, `transformers>=5.17.0`) applied in requirements; ignore/override requires Owner dashboard access. | AppSec / Platform Owner | 2027-01-01 |
| `EXC-014` | GitHub Settings / API | Branch Protection on `main` | Branch protection API on private repositories requires GitHub Pro/Team subscription (returns HTTP 403). Local pre-push hook `.claude/hooks/block-dangerous-git.ps1` prevents direct pushes to main. | Platform Owner | 2027-01-01 |
| `EXC-015` | GitHub Actions Runners | Hosted runner jobs (`runner_id=0`) | GitHub Actions runner quota exhausted on free personal account (`runner_id=0`, `steps: []`). Authoritative local substitute verification (`scripts/run_local_substitute_checks.py`) strictly enforces a 100% clean working tree (`clean_tree: true`, `allow_dirty: false` by default; `--allow-dirty` is strictly quarantined for local debugging and permanently rejected from release evidence), executing 12 verification suites (194 tests) and generating machine-readable evidence artifact `docs/local_substitute_checks_result.json` with classification `LOCAL_SUBSTITUTE_VERIFICATION`. Release gate fails closed as `BLOCKED_ON_HOSTED_CI_QUOTA` pending hosted CI runner quota replenishment. | DevOps / Platform Owner | 2027-01-01 |
| `EXC-015-CM` | Conditional Merge Exception (`PR #774`, `PR #775`, `PR #776` → `main`) | `anti-greenwash.yml` `ubuntu-latest` (`runner_id=0`, `steps=[]`) | Owner-signed temporary conditional merge exception issued 2026-11-30 (`قرار-1`) after confirmed post-start retries `46404278890` & `46404360664` on `release/v2.4.1-rc1` continued failing pre-execution (`runner_id=0, steps=[]`) with `wsl-runner-01/02` offline. **Scope extended 2026-11-30** to include PR #776 (`fix/export-streaming-asyncpg-503`) merging at `a3b4ea2a20e197b18a7e1dce80c4b3d78ee3a0fe` — root-cause fix for HTTP 503 on `/api/v1/auth/refresh` after `/api/v1/export/{id}/pdf`. **Conditions (all 5 mandatory):** (1) Full local DoD baseline — PR #776 pre-merge: `129 passed` (SHA `5f620eb832ca85893e802bedc56abb1bb849d804`) + clean `ruff` + `uv lock --check` + `ALL_SUBSTITUTE_GUARDS_OK` + `git grep = exit 1`; PR #776 post-merge `main@a3b4ea2a2`: **`129 passed` in 234s** (2026-11-30T12:45:55Z) + clean `ruff` + `uv lock --check` + `ALL_SUBSTITUTE_GUARDS_OK` + `git grep = exit 1`; (2) Merge commits tagged `[EXC-015-CONDITIONAL-MERGE]`; (3) Exception scope/date/conditions recorded here (auto-expires immediately once `Meta-Guard` succeeds on `main`); (4) `Meta-Guard` re-triggered on `main` post-merge (run `46421000325` on `a3b4ea2a2` — still `runner_id=0` infrastructure quota); Production (`G5`) gated on `12/12` Staging `--golden-journey` on deployed `a3b4ea2a2`; (5) Rule 3 remains intact with zero permanent relaxation or workflow modification. | Platform Owner / Release Operator | Auto-expires on green `Meta-Guard` on `main` |

---

## 3. Prohibited Patterns (Hard Fail)

The Meta-Guard scanner automatically rejects any PR introducing:
1. `continue-on-error: true` in gate, test, security, or deploy steps.
2. `|| true` or `|| exit 0` on test commands, curl health probes, lint checks, or build commands.
3. `--admin` flags in GitHub CLI or auto-merge scripts to bypass branch protection rules.
4. `[skip ci]` in release or deployment trigger events.
