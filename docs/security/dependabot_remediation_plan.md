# Dependabot Remediation Plan (Gate E — J.1–J.3)

**Branch:** `meta/honesty-metadata`
**Audit Source:** GitHub Dependabot Alerts API (`ahmdelbaz28-ux/ETAP-AI-WORK-`)
**Policy:** No blind `npm audit fix` or automated merges (Rule 0.3 / Rule 0.5). `.github/workflows/dependabot-auto-merge.yml` edits require explicit owner authorization.

---

## 1. Alert Summary (79 Open Alerts)

| Severity | Count | Ecosystems |
|----------|-------|------------|
| **High** | **28** | `pip`: 26, `npm`: 2 |
| **Medium** | **41** | `pip`: 24+, `npm`: 17- |
| **Low** | **10** | `pip` / `npm` |
| **Total** | **79** | `pip`: 60, `npm`: 19 |

---

## 2. Workflow Security Audit (J.0 — `.github/workflows/dependabot-auto-merge.yml`)

**Status:** Read-only audit complete; **ZERO edits** applied pending owner authorization (Rule 0.5).

Five vulnerabilities identified in `.github/workflows/dependabot-auto-merge.yml`:
1. **Grouped PR package extraction bug:** Regex `/bump\s+([^\s]+)/i` extracts `"the"` on grouped Dependabot PR titles (e.g. `Bump the pip group ...`).
2. **Major/Critical bypass on grouped PRs:** `isMajor` check requires `from X to Y` pattern absent from grouped PRs → grouped major/critical bumps evaluate `safe=true`.
3. **Actor vs. committer verification:** Relies on `github.actor == 'dependabot[bot]'` without verifying commit signature / committer identity.
4. **Over-broad workflow permissions:** `contents: write` and `pull-requests: write` declared at workflow level instead of minimal job-level scope.
5. **Neutral check status treated as passing:** `conclusion == 'neutral'` accepted as passing gate.

---

## 3. High-Severity Alert Classification (28 Alerts)

### 3.1 `npm` High Alerts (2 Alerts)

| Package | Advisory | Classification | Remediation |
|---------|----------|----------------|-------------|
| `zod` | CVE-2023-54404 (ReDoS / validation bypass) | **REACHABLE-BUILD / EXPLOITABLE-PROD** | Upgrade `zod` in `package.json` & `pnpm-lock.yaml`; verify Mastra compatibility (`mastra` server requires `zod ^4.6.7`, core uses `^3.25`). Test with `pnpm test` + `pnpm build` before merge. |

### 3.2 `pip` High Alerts (26 Alerts)

| Package | Alert Count | Classification | Remediation |
|---------|-------------|----------------|-------------|
| `pypdf` | 10 | **EXPLOITABLE-PROD** (if PDF ingestion active) | Upgrade `pypdf` to latest patched version in `pyproject.toml` & regenerate `uv.lock`. |
| `oauthlib` | 1 | **EXPLOITABLE-PROD** (auth dependency chain) | Upgrade `oauthlib` to patched version in `uv.lock`. |
| `dnspython` | 2 | **REACHABLE-BUILD / PROD** (network/httpx chain) | Upgrade `dnspython` to patched version in `uv.lock`. |
| `pyasn1` | 4 | **REACHABLE-BUILD / PROD** (crypto/jose chain) | Upgrade `pyasn1` to patched version in `uv.lock`. |
| `soupsieve` | 2 | **REACHABLE-BUILD** (HTML parsing / BeautifulSoup) | Upgrade `soupsieve` in `uv.lock`. |
| `virtualenv` | 5 | **DEV-ONLY** (local dev/CI tooling) | Upgrade `virtualenv` in dev dependencies / `uv.lock`. |
| `filelock` | 1 | **DEV-ONLY / BUILD** (tooling lockfile) | Upgrade `filelock` in `uv.lock`. |
| `black` | 1 | **DEV-ONLY** (formatter) | Upgrade `black` in dev dependencies / `uv.lock`. |

---

## 4. Execution Sequence (Pending Owner Authorization)

1. **Owner O-2 / Rule 0.5 Authorization:** Approve fixing the 5 vulnerabilities in `.github/workflows/dependabot-auto-merge.yml` (or disable auto-merge workflow).
2. **Python Lockfile Refresh:** Update `pyproject.toml` minimum bounds for `pypdf`, `oauthlib`, `dnspython`, `pyasn1`, `soupsieve`, `virtualenv`, `filelock`, `black` and run `uv lock --upgrade-package ...`.
3. **Node Lockfile Refresh:** Align `zod` version across root and `ui/` workspaces (`pnpm install --frozen-lockfile` + full `pnpm test` + `pnpm build`).
4. **Verification:** Re-query Dependabot API to confirm 0 open `high` alerts.
