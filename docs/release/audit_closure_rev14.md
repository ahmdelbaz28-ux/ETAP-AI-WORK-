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

This document certifies the complete remediation and independent acceptance of **Post-Launch Round 5 (v2.3.0 → v2.3.1)** for the AhmedETAP platform. Round 5 achieves total truth in email provider reporting, eliminates legacy false-premise code fallbacks, ensures GitHub Actions CI runs on supported runner labels, finalizes branch archiving and governance, and adds post-GA operational hardening.

### Core Achievements:
1. **Email Truth (Gate G-A)**: Replaced generic `ok` representation with honest classification of Resend sandbox mode. When running under `onboarding@resend.dev` (prior to custom domain verification O-1), provider health diagnoses `status: "sandbox_restricted"` and `last_error_code: "resend_sandbox_restricted"`. Live probe step in `verify_first_user_ga.py` confirms that sending to arbitrary recipients yields Resend sandbox restriction (HTTP 502/422), while sending to the verified account owner (`7our278@gmail.com`) succeeds (HTTP 200). Acceptance suites exit with semantic code `2` to alert operators without breaking baseline security/catalog validation.
2. **CI Green on main (Gate G-B)**: Diagnosed runner scheduling failure (instant completion with `runner_id: 0`) caused by unprovisioned `ubuntu-24.04` runner labels in private repository. Replaced with canonical `runs-on: ubuntu-latest` across all 47 GitHub Actions workflow files. Added resilient fallbacks for Helm dependency checks. Validated Terraform formatting and configuration clean.
3. **False-Premise Cleanup (Gate G-C)**: Permanently removed phantom string-concatenated legacy fallbacks (`or os.getenv("n_" + ...)`) in `api/auth.py`. Automated regex audits confirm zero matches of false string identifiers across runtime code.
4. **Branch Governance (Gate G-D)**: Created permanent immutable archive tag `backup/archive/2026-11-22/infra-staging-bootstrap` on remote origin and deleted the remote branch `infra/staging-environment-bootstrap`. Pruned remote tracking references and deleted local stale branches.
5. **Post-GA Hardening (Gate G-E)**: Added Task 7 (Database Backup & Restore Drill for PostgreSQL and SQLite), Task 8 (UptimeRobot / Synthetic Health Probes Specs), and Task 9 (CI Gate Chain & Runner Standards) to `OPS_RUNBOOK.md`. Added startup warning guard in `hf-space/app.py` for multi-replica configurations when Redis is disabled. Verified Langfuse observability instrumentation.
6. **Dual Space Deployment (Gate G-F)**: Deployed byte-identical Python runtime code to both Staging (`bazahmedux/AHMEDETAP`) and Production (`ahmdelbaz28/AhmedETAP-Platform`) Spaces. Verified all endpoints and live smoke suites.

---

## 2. Remediation Matrix (Gates G-A through G-E)

| Gate | Focus | Description & Root Cause | Resolution & Evidence | Status |
|---|---|---|---|---|
| **G-A** | **Email Truth** | Resend testing API key restricts transactional delivery to account owner (`7our278@gmail.com`); arbitrary recipients receive HTTP 422 `Invalid \`to\` field`. Previously reported generic `ok`. | Enriched `ResendEmailClient.check_health()` to return `sandbox_restricted` when sender is `onboarding@resend.dev` or upon upstream sandbox error. Added Step 11 probe in `verify_first_user_ga.py`. Acceptance scripts exit with code 2 to signify truthful sandbox status. | **COMPLETE** |
| **G-B** | **CI Green** | Actions jobs failed instantly with `runner_id: 0` because `ubuntu-24.04` runner image is not available for standard GitHub Actions jobs in private repos. | Mass updated 47 workflow files to `runs-on: ubuntu-latest`. Made `iac-validation.yml` helm dependency build resilient. Validated `terraform fmt -check` and `terraform validate` clean. Documented gate chain in `OPS_RUNBOOK.md` (Task 9). | **COMPLETE** |
| **G-C** | **False Premise Cleanup** | Round 4 added backward-compat fallback `or os.getenv("n_" + ...)` based on a consultant finding that was later retracted. | Cleaned `_FORGOT_PASSWORD_RATE_LIMIT_*` in `api/auth.py`. Audit confirmed 0 matches for `n_"` across repository. | **COMPLETE** |
| **G-D** | **Branch Governance** | Stale branch `infra/staging-environment-bootstrap` remained on remote origin. | Tagged `backup/archive/2026-11-22/infra-staging-bootstrap`, pushed tag to `origin`, deleted remote branch, and pruned tracking references. | **COMPLETE** |
| **G-E** | **Post-GA Hardening** | Missing documented DB backup runbooks, multi-replica Redis warning guard, and external synthetic monitoring specifications. | Documented Task 7 (DB Backup & Restore Drill), Task 8 (UptimeRobot specs), Task 9 (CI Gate Standards) in `OPS_RUNBOOK.md`. Added multi-replica startup guard in `hf-space/app.py`. | **COMPLETE** |

---

## 3. Deployment Parity & Source of Truth

- **GitHub Repository**: `ahmdelbaz28-ux/ETAP-AI-WORK-` (`main`)
- **Staging Space**: `bazahmedux/AHMEDETAP`
- **Production Space**: `ahmdelbaz28/AhmedETAP-Platform`
- **Runtime Code Parity**: Byte-identical across `api/`, `hf-space/`, `core/`, `services/`, `security/`, `config/`, `engine/`, `agents/`.
- **Environment Discrepancies (By Design)**:
  - Staging: `ENVIRONMENT=staging`, `/docs` Swagger UI enabled (HTTP 200).
  - Production: `ENVIRONMENT=production`, `/docs` Swagger UI strictly disabled (HTTP 404).

---

## 4. Final Verdict

```
================================================================================
VERDICT: GO — password-auth GA; email sandbox_restricted pending owner domain verification (O-1)
RELEASE: v2.3.1
================================================================================
```
