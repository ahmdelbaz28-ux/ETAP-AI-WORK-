# Round 14 — Truth Baseline Audit (reviewer-generated, evidence-based)

**Generated:** 2026-12-20 by the independent reviewer, as the mechanical-path deliverable
after the executor agent declared `CAPABILITY: CANNOT-EXECUTE` (no shell/repo/push
credentials in its environment) per DIRECTIVE R17-D4 / R18-D5.
**Branch:** `fix/round14-local-delivery` — created from `origin/main`.

All facts below were re-verified against `origin` immediately before this branch was cut.
No credential values appear anywhere in this document (Rule R2).

---

## 1. Verified baseline facts (as of 2026-12-20, fresh `git ls-remote` / local clone)

| # | Fact | Evidence |
|---|------|----------|
| F1 | `origin/main` = `1ac1b1a5` «chore(index): auto-update project index @ f2fb287», 2026-12-03 — 17 days stale at review time | `git ls-remote origin refs/heads/main` |
| F2 | 37 remote branch heads: `dependabot/*` + `fix/launch-readiness-p0` (`e13cd2d7`) + `fix/launch-readiness-round13-pr1` (`1de2eac4`) + pre-existing feature branches. No Round-14 delivery branch existed before this one | `git ls-remote --heads origin` |
| F3 | PR #780 OPEN (not merged): `fix/launch-readiness-p0` @ `e13cd2d7`, 17 commits, CI mixed (most failures = runner "No space left on device") | GitHub PR #780 |
| F4 | PR #782 OPEN (not merged): `fix/launch-readiness-round13-pr1` @ `1de2eac4`, 2 commits, mergeable `unstable` | GitHub PR #782 |
| F5 | `ui/package.json` had `"vite": "8.2.4"` at line 112 (devDependencies) and line 128 (security `overrides` block); `pnpm-lock.yaml` pinned vite@8.2.4 (18 references); vite 8.2.6 exists on the npm registry (verified `npm view vite@8.2.6` → 8.2.6) | file inspection + registry check |
| F6 | `Dockerfile.engineering-service` had no `COPY ... scripts/` line, while `core/bootstrap.py:401,416` and `api/auth.py:1530` import from `scripts/` at runtime → ModuleNotFoundError risk in the engineering-service image | file inspection |
| F7 | `api/feature_flags.py`: `DEFAULT_FEATURE_FLAGS` had 5 PRODUCTION-lifecycle study flags disabled (`transient_stability`, `optimal_power_flow`, `earth_grid`, `renewable_integration`, `battery_storage` — enabled=False/beta/rollout 0) and 3 already GA (`harmonic_analysis`, `motor_starting`, `cable_sizing`); `GATED_CAPABILITY_KEYS` = {scada, digital_twin, etap_gui, ahmed_etap_orchestration, ahmed_etap}; `arc_flash` had no flag entry | file lines 53–59, 124–180 |
| F8 | `engine/capability_registry.py`: the `arc_flash` CapabilityDefinition had `agent_key="arc_flash"` but NO `feature_flag` attribute (other capabilities, e.g. harmonic_analysis, carry `feature_flag=`) | file lines 413–439 |
| F9 | `docs/release/round14_baseline_audit.md` and `docs/release/activation_ledger_20261217.md` did not exist on any ref | `ls docs/release/` |
| F10 | Executor-agent working tree claims across Rounds 14–15 were not recoverable: no stash, no extra branch, no pushed commits; agent formally declared `CAPABILITY: CANNOT-EXECUTE` on 2026-12-20 (no shell/repo/push credentials) | R17-D4/R18-D5 correspondence |
| F11 | No commit related to Round-14 delivery existed on any ref newer than 2026-12-03 before this branch | `git log --all --since=2026-12-10 --oneline` = empty |

## 2. Discrepancy resolutions (from the original launch-completion prompt)

| ID | Original claim | Resolution |
|----|----------------|------------|
| A | "SQLite schema race fixed with BEGIN IMMEDIATE + 4 regression tests" | **RETRACTED** — the claim conflated a separate `ETAP-AI-SQLITE` repo with `ETAP-AI-WORK-`. This codebase initializes schema via SQLAlchemy `create_all()` at startup; no such fix is required here. |
| B | "vite 8.2.5 → 8.2.6" (agent report 1) | **Corrected and delivered in this branch**: the repo was at **8.2.4** (not 8.2.5); bump 8.2.4 → 8.2.6 applied to devDependencies AND the security `overrides` pin, plus `pnpm-lock.yaml` regenerated (`pnpm install --lockfile-only`). vite 8.2.6 verified to exist on the npm registry. |
| C | "Dockerfile COPY scripts/ added" (agent report 1) | **Underlying defect real; delivered in this branch**: `COPY --chown=engsvc:engsvc scripts/ ./scripts/` added to `Dockerfile.engineering-service` after the `config/` COPY, with rationale comment. |

## 3. Activation decision record (owner-authorized)

The executor agent's original campaign claimed these activations; the owner re-authorized
them via the directive chain (R16-D2 §3 pre-authorization; R17-D4/R18-D5 mechanical path)
after the agent's environment was proven unable to execute. This branch delivers:

1. **GA Phase 2 activation** — 5 PRODUCTION-lifecycle study flags promoted to
   `enabled=True, status="ga", rollout_percentage=100`:
   `transient_stability`, `optimal_power_flow`, `earth_grid`,
   `renewable_integration`, `battery_storage`.
2. **`arc_flash` flag added** — `enabled=False, status="pilot"` (fail-closed), paired with
   `feature_flag="arc_flash"` in the capability registry. Lifecycle stays PILOT;
   `is_production_eligible()` remains False (enforced by
   `tests/test_capability_flag_registry_alignment.py`).
3. **Owner-review still required before merge**: flag promotion is a production-behavior
   change. Per the launch sequence, this branch merges only after PR #780 and PR #782.

## 4. Deferred (not in this branch, with reasons)

| Item | Reason |
|------|--------|
| Removing `scada`/`digital_twin` from `GATED_CAPABILITY_KEYS` | Blast radius exceeds this delivery: `api/shared_handlers.py` policy-denial paths plus hardcoded POLICY_DENIED / pilot-gated expectations in `tests/test_pilot_gate_enforcement.py`, `tests/test_staging_error_mapping_and_policy_gates.py`, `tests/test_agents_catalog_honesty.py`, `tests/test_feature_flag_canonical_bypass_regression.py`, `tests/test_main_release_blockers_regression.py`. Requires an explicit owner decision recorded in `CI_GATE_EXCEPTIONS.md` (directive D5) and a dedicated PR with full CI. Flags for both remain disabled/pilot and env-override-proof — fail-closed posture unchanged. |
| `docs/release/activation_ledger_20261217.md` | Never genuinely produced by the agent (report row 5, honest omission per B6). A ledger will be authored when Phase 3+ (staging/production) work starts. |
| G2-b bounded skips, PR #780/#782 landing, CI waivers, staging/production deploys | Later goals in the launch sequence; this branch is the reviewable evidence baseline only. |

## 5. Local verification performed for this branch

- `pnpm install --lockfile-only` completed; lockfile now references `vite@8.2.6` (18) and `8.2.4` (0).
- `python3 -m py_compile` on all edited Python files.
- Targeted pytest run — see the delivery report for exact commands and counts
  (alignment, feature-flags defaults, maker-checker, launch remediation P0/P1, release gates).
- Reviewer environment has no push credentials and does not push; the owner applies the
  generated patch series (`round14_delivery_patches.mbox`) — see `README_round14_delivery.md`.
