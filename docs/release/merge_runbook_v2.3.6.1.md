# Merge Runbook — `v2.3.6.1` Hotfix & Sequenced Branch Integration

**Audience:** Repository Owner (`Eng. Ahmed Elbaz`)
**Status:** **PREPARED ONLY — DO NOT EXECUTE WITHOUT WRITTEN O-11 AUTHORIZATION**
**Baseline `main`:** `75eab0a12152f3aea69d4ef0272b49eccce14e70`

---

## 1. Mandatory Merge Order

1. **Track A** (`security/cors-lockfile-hotfix` @ `46ac34c12`) → `main` → **Tag `v2.3.6.1` & Deploy**
2. **Track C** (`meta/honesty-metadata` @ `HEAD`) → `main`
3. **Track B** (`feature/cad-bim-engine` @ `HEAD`) → `main` *(unlocks Gate N3 once merged alongside Track A+C)*
4. **Track D** (`meta/test-debt-triage` @ `8cdc53051`) → `main`

> [!IMPORTANT]
> **Workflow Guard (`A.4`):** Before restoring CI minutes (`O-2`), apply the J.0 hardening diff to `.github/workflows/dependabot-auto-merge.yml` (`contents: read`, `pull-requests: read`, `if: false` on job) so vulnerable packages cannot auto-merge.

---

## 2. Explicit Disclosures (Scope Transparency)

- **Track B (`feature/cad-bim-engine`) carries CI workflow changes from commit `50f5bf0e`:**
  - `.github/workflows/ci.yml` (`4 +--`: feature branch CI triggers from prior round)
  - `.github/workflows/quality-gates.yml` (`2 +-`)
  - `cad_bim/storage_service.py` (`+6`), `docs/cad_bim/windows_physical_qa_checklist.md` (`+35`)
- **Track D (`meta/test-debt-triage`) carries UI streaming timeout fix:**
  - `ui/src/store/chatStore.ts` (`+32 / -2` lines: adds `CHAT_STREAM_TIMEOUT_MS` 15s inactivity abort timer in `sendMessage` to fix `chat-surgical.test.ts:225`).

---

## 3. Execution Commands (Run Only After Written O-11)

```bash
# Step 1: Merge Track A -> main and tag v2.3.6.1
git checkout main
git pull origin main
git merge --no-ff origin/security/cors-lockfile-hotfix -m "release: v2.3.6.1 — strict CORS allowlist, lockfile sync, version unification"
git tag -a v2.3.6.1 -m "v2.3.6.1 security hotfix"
git push origin main --tags

# Step 2: Merge Track C -> main
git merge --no-ff origin/meta/honesty-metadata -m "feat: Track C — 3-state ETAP availability, capability alignment, /info restriction"
git push origin main

# Step 3: Merge Track B -> main
git merge --no-ff origin/feature/cad-bim-engine -m "feat: Track B + Gate N2 — CAD honesty, headless bridges, command contract, truth package"
git push origin main

# Step 4: Merge Track D -> main
git merge --no-ff origin/meta/test-debt-triage -m "fix: Track D — test debt triage and stale assertion fixes"
git push origin main
```

---

## 4. Mandatory Post-Deploy Live Verification (`v2.3.6.1`)

Replace `<PROD_URL>` with the deployed Hugging Face Space / production URL:

```bash
# 1. Disallowed Origin -> ZERO access-control-expose-headers: * and ZERO allow-credentials: true
curl -s -D - -o /dev/null -H "Origin: https://evil.example" https://<PROD_URL>/healthz

# 2. Unauthenticated /api/v1/info -> restricted {name, version, status} ONLY (no agents/standards)
curl -s https://<PROD_URL>/api/v1/info

# 3. Version & Health probes
curl -s https://<PROD_URL>/version
curl -s https://<PROD_URL>/healthz
curl -s https://<PROD_URL>/readyz
```

Expected:
- `Origin: https://evil.example`: **0** `access-control-allow-origin`, **0** `access-control-allow-credentials: true`, **0** `access-control-expose-headers: *`.
- `/api/v1/info` (unauthenticated): only `{"name": ..., "version": "2.3.6.1", "status": "healthy"}`.
- `/version`: `"2.3.6.1"` + deployed `DEPLOY_SHA`.

---

## 5. Rollback Plan

If any live verification check fails after deploying `v2.3.6.1`:

```bash
git checkout main
git revert -m 1 HEAD
git push origin main
# Redeploy previous tag v2.3.6 (8e8c1ed47) to HF Space / staging immediately
```

---

## 6. CI Strategy Comparison (`O-2` — Running 5,393 Pytest Items on Linux)

On Windows (`%TEMP%\etap-audit-snap`), `pytest -n auto` crashed 40 xdist workers (`maximum crashed workers reached: 40`) and `pytest -n 4` projected ~100 minutes. Linux CI options:

| Option | Runner / Topology | Estimated Runtime | Pros | Cons |
|---|---|---|---|---|
| **Option 1: Larger Single Linux Runner** | `ubuntu-latest-8-cores` (or 16-core self-hosted), `pytest -n 8 --timeout=30` | ~12–18 min | Single artifact/report; zero matrix merge overhead; simple `ci.yml` | Higher per-minute runner cost |
| **Option 2: Sharded Linux Matrix (PR-only + local proof)** | 4× `ubuntu-latest` (2-core) using `pytest-split` (`--splits 4 --group ${{ matrix.shard }}`) | ~15–20 min wall-clock | Works on standard GitHub-hosted free/pro runners; isolates OOM/slow suites | Requires `pytest-split` in dev deps + `.github/workflows/ci.yml` edit (`O-11`) |
