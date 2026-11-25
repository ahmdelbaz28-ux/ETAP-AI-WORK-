# Merge Runbook — `v2.3.6.2` (Seven-Step Sequenced Branch Integration — `O-11`)

**Audience:** Repository Owner (`Eng. Ahmed Elbaz`)
**Status:** **PREPARED ONLY — DO NOT EXECUTE WITHOUT WRITTEN O-11 AUTHORIZATION**
**Baseline `main`:** `75eab0a12152f3aea69d4ef0272b49eccce14e70`

> [!IMPORTANT]
> Re-verify all branch SHAs on `origin` immediately before execution, as Round 18 advances `feature/security-r15-gate-n1`, `feature/cad-bim-engine`, and `meta/honesty-metadata`.

---

## 1. Verified Seven-Step Merge Sequence

1. **Step A:** `security/cors-lockfile-hotfix` @ `46ac34c12` → `main` *(0 conflicts)* → **Tag `v2.3.6.1` & Deploy**
2. **Step C:** `meta/honesty-metadata` @ `ecd725c44` *(or latest Round 18 SHA)* → `main` *(1 known conflict — see §2)*
3. **Step B:** `feature/cad-bim-engine` @ `31d75bc2e` *(or latest Round 18 SHA)* → `main` *(0 conflicts)*
4. **Step D:** `meta/test-debt-triage` @ `8cdc53051` → `main` *(0 conflicts)*
5. **Step E:** `feature/security-r15-gate-n1` @ `41c62c533` → `main` *(0 conflicts)*
6. **Step F:** `feature/ui-quality-r15-gate-n4` @ `8e8a76c2b` → `main` *(0 conflicts)*
7. **Step G:** `feature/voice-copilot` @ `7ac92d10a` → `main` *(0 conflicts)*

---

## 2. Single Expected Conflict (`api/health.py` at Step C)

- **Conflicting file:** `api/health.py` (both `security/cors-lockfile-hotfix` and `meta/honesty-metadata` modified it).
- **Auto-merged cleanly in simulation:** `hf-space/app.py` and `pyproject.toml`.
- **Mandatory resolution procedure:**
  1. Run `git diff --cc api/health.py` for manual diff review (never blind `--theirs`/`--ours`).
  2. **Decision criterion:** Keep the `meta/honesty-metadata` version as chronologically newer (`AvailabilityStatus`, `/info` restriction + rate-limit), while preserving any independent version/probe keys introduced by `security/cors-lockfile-hotfix`.

---

## 3. Post-Merge Verification Commands (Literal)

```bash
# 1. Gate N1 security tests
python -m pytest tests/test_gate_n1_security.py -v --tb=short

# 2. Gate N2 CAD/BIM suites
python -m pytest tests/test_command_registry_contract.py tests/test_cad_bim_honesty_and_sld.py tests/test_cad_bim_transport.py -v --tb=short

# 3. Meta-Guard
python scripts/ci_anti_greenwash_guard.py

# 4. Final pyproject.toml sanity check
python -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb'))['project']['requires-python'])"
```

---

## 4. Tag & Deploy (`v2.3.6.1` / `v2.3.6.2`)

Follow the exact tag, deploy, live `curl` verification (`Origin: https://evil.example`, `/api/v1/info`, `/version`, `/healthz`, `/readyz`), and rollback steps (`git revert -m 1 HEAD`) documented in `docs/release/merge_runbook_v2.3.6.1.md`.
