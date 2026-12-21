# SonarCloud Triage - Round 15 (2026-12-21)

Scope: open findings on project `ahmdelbaz28-ux_ETAP-AI-WORK-` as of the 2026-12-03
analysis (1018 issues: 841 CODE_SMELL, 153 BUG, 24 VULNERABILITY, 0 hotspots;
severities: 4 BLOCKER, 231 CRITICAL, 454 MAJOR, 290 MINOR, 39 INFO).

This pass fixes all BLOCKERs, all CRITICAL vulnerabilities, all MINOR log-injection
vulnerabilities, and the highest-value BUG families that can be fixed safely. Large
refactor families are documented below as follow-ups with a proposed strategy.

## Fixed in this branch

| Rule | Severity/Type | Files | Fix |
|---|---|---|---|
| python:S930 | BUG / BLOCKER (4) | agents/etap_gui_agent.py | `execute_loop()` on both CUA paths passed 4 kwargs (tenant_id/allowed_tools/bounds/allow_unverified) not present in either `CUAExecutor.execute_loop` or `BrowserCUAExecutor.execute_loop` signature -> TypeError on first desktop/browser run. Removed the unexpected kwargs; M5.1(d) enforcement stays upstream at the pilot gate until execute_loop grows native support. |
| python:S5443 | VULNERABILITY / CRITICAL (2) | api/database.py | `/tmp/data` SQLite dir is now used only when owned by the effective uid and not group/world-writable (`_tmp_data_dir_is_safe()`), otherwise falls back to `./data`. |
| pythonsecurity:S5145 | VULNERABILITY / MINOR (11) | api/feature_flags.py, api/cad_bim_routes.py | User-derived log arguments (flag key, action/tenant/issuer, study_run_id, websocket software/reject_reason/exception) are neutralized via CR/LF + C0 control-char stripping (`_log_safe`, inline `safe_key`). |
| typescript:S2245 | VULNERABILITY / MAJOR (1) | src/mastra/agents/index.ts | Idempotency key entropy switched from `Math.random()` to `crypto.randomUUID()` (CSPRNG). |
| tssecurity:S8475 | VULNERABILITY / MINOR (1) | ui/src/lib/tokenStorage.ts | Control characters stripped from the CSRF token before sessionStorage write. |
| python:S1244 | BUG / MAJOR (7) | engine/benchmarks/ieee_cases.py | Benchmark verdicts now use `math.isclose` (rel_tol=1e-9 for computed ampacity/I2t, 1e-12 for nominal-tap detection) instead of float equality. |
| python:S1244 | BUG / MAJOR (6) | scada_protocols/tests/test_iec61850_no_fabrication.py | Telemetry value assertions switched to `pytest.approx`. |
| python:S1244 | BUG / MAJOR (1) | fault_analysis/harmonic_analysis.py | Suppressed with justification: exact-zero is an intentional fail-closed sentinel (solver mismatch detector); tolerance would change semantics. |
| python:S5779 | BUG / CRITICAL (4) | tests/test_m6_integration_acceptance.py, tests/test_study_reachability_gate.py | Assertions moved out of try blocks whose `except Exception` could swallow AssertionError (self-defeating test pattern). |
| python:S2068 | VULNERABILITY / MAJOR (2) | api/database.py | Suppressed with justification: the flagged "password"/"pwd" literals are credential-redaction regexes in the startup-failure log path; they remove secrets, they do not store them. |

## Verified false positives / intentional uses (suppressed in code)

| Rule | Count | Why |
|---|---|---|
| python:S5332 (8) | gis_validation_electrical/cim_writer.py | `http://iec.ch/TC57/...`, `http://www.w3.org/1999/02/22-rdf-syntax-ns#`, `http://entsoe.eu/...` are standard CIM/CGMES/RDF XML namespace identifiers. They are never dereferenced as network endpoints, and rewriting them to https would produce standards-invalid CIM documents. |
| python:S5332 (1) | etap_integration/scada_client.py | `f"http://{host}:{port}"` is a scheme identifier handed to `security.ssrf_guard.validate_outbound_url` for a private IEC 61850 MMS channel (MMS has no TLS); the host is admin-allowlisted and validated. |
| python:S5443 (2) | api/kill_switch_store.py | Flagged line only compares stored paths against the literal "/tmp" for test isolation; it does not create, write, or resolve anything in a publicly writable directory. |

## Follow-up families (documented, intentionally not in this pass)

| Rule | Count | Type | Proposed strategy |
|---|---|---|---|
| python:S3776 | 154 (+23 TS variant) | CODE_SMELL/CRITICAL | Cognitive complexity refactor: one module per sprint, starting with services with production traffic; mechanical extraction of guard clauses first. |
| typescript:S9383 (+javascript) | 131 | BUG/MAJOR | Unawaited promises: introduce a lint gate (`no-floating-promises`) and fix module-by-module with `await` or explicit `void`; bulk-fixing without flow analysis risks changing execution order. |
| python:S9073 | 60 | CODE_SMELL | Composite pytest assertions -> split per assertion (mechanical, low risk, good first PR). |
| python:S117 / S116 / S1192 | 97 | CODE_SMELL | Naming conventions + literal duplication constants: mechanical codemod candidates. |
| python:S8415, S8572, S9454, S3358, S6551... | ~200 | CODE_SMELL | Per-rule cleanup PRs after the lint gate lands. |

## Verification performed before pushing

- `python3 -m py_compile` on every touched Python file.
- Full-file syntax validation for the two TypeScript edits (stdlib-only changes:
  `node:crypto` import + one regex line).
- Secret scan on the branch diff (no credentials introduced).
- No dependency files touched (no lockfile drift).

## Why some rules were not "fixed"

Marking issues False Positive / Won't Fix through the SonarCloud API was deliberately
NOT used for the suppressed findings above; the code carries `NOSONAR` justification
comments instead, so the suppression lives with the code and survives issue-key churn.
The SonarCloud issue states will update automatically on the next analysis of this PR.

## Dependency security gate finding (2026-12-21, PR CI)

The `Security Audit` blocking gate failed on **4 new OSV findings for orjson 3.13.0**
(PYSEC-2026-4403/4404/4405/4406) - a dependency-tree issue pre-dating this PR (this PR
touches zero dependency files; the tree was frozen 2026-12-03).

- OSV evidence: every affected range ends at `last_affected=3.13.0`, and 3.13.0 is the
  **latest published release** on PyPI, so neither upgrade nor downgrade yields a fixed
  version today.
- Resolution: the four IDs are added to `.pip-audit-baseline.json` with the same
  governance pattern as the existing nine accepted findings (reason + expiry
  2026-12-31), and the upgrade is queued for the next upstream orjson release.

## Regulatory attestation (Regulatory Data Guard)

This PR touches paths watched by the guard (`fault_analysis/**`). Attestation basis:
**NON-ENGINEERING** - no standard constants, tables, or acceptance thresholds were
altered anywhere in the branch:

- `fault_analysis/harmonic_analysis.py`: NOSONAR justification comment only (zero code change).
- `scada_protocols/tests/test_iec61850_no_fabrication.py`: `pytest.approx` wrappers around
  the identical expected values (13.85 / 412.3) - assertion robustness, not new tolerance policy.
- `engine/benchmarks/ieee_cases.py`: `math.isclose` float-representation robustness; every
  catalog constant (143.0 A, 114.0 A, 216.0 A, 173.0 A, 4.9e8 I2t, tap data) and the 0.1%
  error acceptance bands are byte-identical to main.

No PE attestation is claimed because no licensed-engineer review occurred for this branch;
none is needed since the regulatory data itself is untouched.

## CI-driven additions to this branch

- `tests/test_engineering_service.py`: two expectations aligned with GA Phase 2 -
  `earth_grid` / `battery_storage` are now GA-enabled (rollout=100), so requests without
  a system reject with 422 SYSTEM_MODEL_REQUIRED (identical to the documented
  `cable_sizing` case in the same test). `scada` remains policy-gated at 403. This is the
  same latent main breakage class the delivery already fixed in test_feature_flags;
  main CI had not yet exercised this file since the GA promotion.
- `ui/src/lib/tokenStorage.ts`: control-character stripping reimplemented via code-point
  filtering to satisfy the `no-control-regex` security lint rule (max-warnings=0).

## Docker startup root cause (found by this PR's CI)

`Docker Build & Validation` failed with `No module named 'scripts.maintenance'` at
container boot: `core/bootstrap.py` (M1.6 fail-fast agent-registry verification,
introduced with the launch-readiness fixes) imports `scripts.maintenance.verify_agents`,
while `.dockerignore` deliberately excludes `scripts/maintenance/` from production
images ("dev/debug/maintenance scripts must never ship"). Main CI had not exercised
this image build since the round-14 delivery landed, so the contradiction was latent.

Resolution preserves both intents: the verifier moved to `core/verify_agents.py`
(ships with the app), `scripts/maintenance/verify_agents.py` remains as a CLI shim for
the documented agent-contract workflow invocation, and the maintenance folder stays
excluded from images.
