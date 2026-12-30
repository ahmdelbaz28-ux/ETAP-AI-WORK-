---
title: "AhmedETAP Changelog"
version: "2.1.0"
last_updated: "2026-10-19"
maintainer: "Eng. Ahmed Elbaz / Platform Core Team"
---

# Changelog

## [Unreleased]

### H6 — ETAP User Guide corpus deployed (private channel)
- **guide corpus**: the official `ETAP USER GUIDE.PDF` (ETAP 21, 7,632 pages) is now a sharded, cited corpus (`etap_user_guide/build_guide_corpus.py`, format v2: 61 documents / ~4,050 chunks, every chunk tagged with PDF page, printed page label, chapter and numbered section). The legacy extractor recorded the guide as "failed" because pdfplumber cannot open its AES-256 encryption; the builder uses poppler + pypdf.
- **retrieval**: `ETAPGuideRAG` loads the shards from the package directory (CWD-independent), still accepts legacy inline manifests, and ranks with a BM25-style lexical index whose hits carry the `chapter`/`page`/`content` keys the expert agent and chat retrieval read — previously a deployed corpus would have produced citation shells without chapter, page or text.
- **deployment (owner decision, proprietary text never public)**: `index/` is git-ignored; the corpus lives in a private HF dataset and is fetched into the image at build time through the `HF_CORPUS_TOKEN` build secret with per-shard SHA-256 verification (`etap_user_guide/fetch_corpus.py`). The Dockerfiles now copy `etap_user_guide/` (the production root cause: the package was never in the image), both CD workflows stage it, set the build secret before the push, and fail closed when `/health.etap_guide_chunks_loaded` is 0 — checked only after `/version` confirms the deployed SHA (the staging CD run 52734788878 failed against the previous image while the Space was still rebuilding). The corpus build installs `pypdf[crypto]` because the guide is AES-256 encrypted. New reproducible publish pipeline: `.github/workflows/guide-corpus-build.yml`.
- **health**: `etap_guide_chunks_loaded` is counted from the shard files actually present on disk (a partial fetch reports fewer, never a copied manifest number).
- **guide source is secret-sourced (leak fix)**: the Google Drive file id of the guide no longer has a hardcoded default in `guide-corpus-build.yml` and is no longer a workflow input — it is read only from the `GUIDE_DRIVE_FILE_ID` GitHub secret (auto-masked in logs). Both prior runs (52728898365, 52729525265) printed the id unmasked (step env header + gdown URL lines) on a public repo; rotation of the Drive share remains an owner decision (git history still contains the old value — no history rewrite without owner approval).
- **cd(P1-I) production smoke 503 fixed without weakening the check**: CD run 1848 failed at the post-deploy smoke because the shared `ENGINEERING_SERVICE_API_KEY` had no tenant binding (`/api/v1/studies/run` → 503). Both CD workflows now fail fast when `SERVICE_KEY_TENANT_ID` is missing and deploy the binding to the Space secret before the push. `LEGACY_SHARED_KEY_MODE` stays OFF.

## [2.4.2] — Launch Remediation Release (2026-12-28)

Independent remediation round (CALB-2 + owner-approved remediation directive).
Full evidence: `docs/audits/launch_remediation_evidence.md`.

### Engineering correctness
- **fault(P0-B)**: IEC 60909 §3.8 motor contribution (MotorSpec, X_M = base/(S·I_LR/I_rM); pos/neg seq only — no Z0 path); result payload cites the standard.
- **fault(P0-C)**: real zero-sequence network from DECLARED topology — transformer vector groups (delta blocks / grounded-star ZT0 path / ungrounded none), explicit line r0/x0 with documented conservative default 3·Z1 + warning, fail-closed rejection of zero-impedance branches (previously silent open circuits).
- **arcflash(P0-D)**: honest relabel `SIMPLIFIED_EDUCATIONAL_NOT_STANDARD` (the simplified model is physically inverted vs Ibf — reproduced; the true 2018 model is BLOCKED pending licensed coefficients) + mandatory monotonicity property test (strict xfail tripwire).
- **breaker_duty(P1-E)**: refuse duty computation without explicit X/R (fabricated R/X=0.1 default removed).

### AI chat safety
- **chat(P1-F)**: engineering assertions run STRICT; critical failures mark the answer UNVALIDATED and strip numeric parameters; empty parameters no longer pass.

### Security
- **db(P1-H)**: NEW migration 030 — FORCE ROW LEVEL SECURITY on all tenant-scoped tables, fail-loud, code-only (operator applies; never touches a live DB).
- **legal(P1-L)**: license classifier + README frontmatter aligned to the proprietary LICENSE; trademark notice added (product-name change is FROZEN pending owner instruction).

### Verification
- P0-A K_G "inversion" claim REJECTED with triple independent evidence (pandapower 3.5.6 verbatim + E-consistency derivation + published worked-example shape) — repo formula (U_n/U_rG)·c/(1+x_d·sin_phi) matches IEC 60909.
- Short-circuit regression set 47/47; arc-flash set 115+1xfail(tripwire); chat 14/14; breaker 11/11; broad battery 280/280 — zero regressions.

All notable changes to AhmedETAP will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## Table of Contents

- [[Unreleased]](#unreleased)
- [[2.4.1] — 2026-11-26: CAD/BIM GA, Generative Design, Zenon/SCADA & Unified Chat](#241---2026-11-26)
- [[2.2.0] — 2026-10-14: Live ETAP Auto-Draw, SCADA Integration, Supabase Cutover & Automated E2E Verification](#220---2026-10-14)
- [[2.1.0] — 2026-09-16: Production Hardening & Enterprise Deployment](#210---2026-09-16)
- [[2.0.0] — 2026-08-01: Major Architecture Evolution](#200---2026-08-01)
- [[1.0.0] — 2026-06-15: Initial Enterprise Launch](#100---2026-06-15)

---

## [Unreleased]

### Stabilization, Governance & Parity Remediation (W-01 .. W-18 — 2026-12-01)
- **Unified `/docs` Policy (`W-06`)**: Added `resolve_docs_url_policy()` in `api/environment.py` across both `api/routes.py` and `hf-space/app.py` (always `404` in strict production; Staging defaults enabled via `ENABLE_API_DOCS_STAGING`).
- **Flag Store Consolidation (`W-07`)**: Eliminated `_load_flags()` bypasses in `api/etap_draw.py` and `integrations/zenon_network_export/live_values.py` in favor of `is_strict_feature_enabled(..., allow_env_override=...)`.
- **PostgreSQL Export & Study Persistence Unification (`W-03`)**: Locked parent `Project` row on PostgreSQL in `get_next_revision_number()` (avoiding `FOR UPDATE` on `MAX()`), added `ResultStore` fallback in `_get_project_studies()`, bridged `StudyResult` persistence on study execution, mapped `voltage_magnitude`/`voltage_angle` in `_normalize_buses()`, added Section 2.1/4, and set `pageCompression=0`.
- **Durable Data Import Previews (`W-16`)**: Persisted `/api/v1/import/preview` payloads into `ResultRecord` with TTL expiry so previews survive worker restarts/switching.
- **Public Catalog & Capability Truth Matrix (`W-08`, `W-10`)**: Derived public `AGENTS` statuses dynamically via `get_agents_catalog()` (marking gated capabilities as `pilot-gated`) and generated `docs/CAPABILITY_TRUTH_MATRIX.md` with CI check `tests/test_capability_matrix_sync.py`.
- **Runtime Dependencies, Prompt & Reliability (`W-17`, `W-18`)**: Added `pint>=0.24.4` and `model2vec==0.9.0` to `pyproject.toml`, `uv.lock`, and `hf-space/requirements.hf.txt`; promoted `breaker_duty` to `PILOT`; added `mark_redis_unavailable` fast-fail cooldown (`REDIS_COOLDOWN_SECONDS`); fixed `LoadFlowSolver` warm-start method (`store_solution`); updated `prompts/etap_engineer_agent_v2.yaml` for chat-first tool scoping.
- **Security & CI Gates (`W-01`, `W-12`, `W-13`, `W-14`)**: Patched JS security overrides (`cross-spawn`, `react-router`, `@ai-sdk/provider-utils`), resolved UI ESLint + root/UI Vitest compatibility, documented `ENV`/`APP_ENV` & missing env vars, removed hardcoded script passwords, and added `scripts/weekly_direct_push_report.py` with compensating controls in `SECURITY_DECISIONS.md`.

### Security
- **aiohttp (Dependabot Alerts #531, #532, #533)**: Upgraded transitive `aiohttp` dependency from `3.14.3` to `3.14.5` in `uv.lock` and manifest constraints in `requirements.hf.txt`, `hf-space/requirements.hf.txt`, and `requirements-optional.txt`, mitigating GHSA-2g87-pp6c-29x5, CVE-2026-111063, and CVE-2026-111064.
- **Pillow 12.3.0 -> 13.0.0 (PR #728)**: Upgraded `Pillow` across 5 manifests and `uv.lock`, resolving 9 CVEs (CVE-2026-112395, 112397, 112400, 112403, 112404, 112895, 112896, 112897, 112899) and clearing the blocking `pip-audit` CI gate.
- **Vite & npm Supply-Chain Remediation (Dependabot Alerts #534–#542 & npm audit)**: Upgraded direct devDependency `vite` to `8.2.4` in `ui/package.json` to resolve 9 open Dependabot alerts (#534–#542 across `ui/package.json`, `pnpm-lock.yaml`, and redundant `ui/pnpm-lock.yaml`) for GHSA-587h-7wmj-h5pm (CVE-2026-112942, High), GHSA-698v-4r3x-3vcv (CVE-2026-112943, Moderate), and GHSA-r825-w8mm-5pxw (CVE-2026-112944, Moderate). Added transitive overrides for `follow-redirects` (`^1.16.1`) and `markdown-it` (`^14.3.3`) in root `package.json -> pnpm.overrides`, synchronized npm `overrides` in `ui/package.json`, and consolidated pnpm workspace lockfile management by deleting the redundant `ui/pnpm-lock.yaml` and aligning `.github/dependabot.yml` to a single root scan. Resolves blocking npm audit advisories GHSA-q3jh-wrc6-jgq8, GHSA-8r9p-f939-6h3c, and GHSA-gfr2-rv44-r23c.

---

## [2.4.1] - 2026-11-26

### CAD/BIM GA, Generative Design, Zenon/SCADA & Unified Chat

#### Added & Changed
- **CAD/BIM Desktop Layer (GA)**: AutoCAD 2021 bridge, Revit bridge modules (`cad_bim/`), unified transport & category mapper, and `.gitignore` exclusions for C# build outputs (`cad_bim/addin/revit/bin/`, `cad_bim/addin/revit/obj/`).
- **Generative Design Agent (GA)**: Production-ready `DesignAgent` cross-validation, Mastra `design-agent.ts` + coordinator wiring, capability registry promotion, and Unified Chat routing (`api/chat_stream.py`).
- **Zenon/SCADA & Unified Chat Integration**: Validated Zenon network export contract (`zenon_import`), pilot flags (`zenon_live_values`, `etap_rest_draw`, `etap_draw_full_network`), and frontend QuickActions + Playwright tests.
- **Version Synchronization**: Updated canonical version to `2.4.1` across manifests via `scripts/sync_version.py`.

---

## [2.2.0] - 2026-10-14 (Target Milestone — Unreleased Tag)

### Live ETAP Auto-Draw, SCADA Integration, Supabase Cutover & Automated E2E Verification

#### Added
- **Live ETAP Auto-Draw & SCADA Integration (v3.1)**:
  - Strict Pydantic contracts and parser for ABB/COPA-DATA zenon SCADA topology exports (`integrations/zenon_network_export/`).
  - ETAP REST Draw expansion across 13 electrical element kinds (`etap_integration/etap_rest.py`).
  - Atomic Draw Plan Builder with pre-flight connectivity checking and automatic rollback on failure (`etap_integration/draw_plan_builder.py`).
  - Dual-control Maker-Checker protected endpoint `POST /api/v1/etap/draw/from-project`.
  - Operational post-draw verifier dispatching automated load-flow verification against baseline limits.
- **Supabase PostgreSQL Session Pooler Migration**:
  - Cut over primary production database to Supabase PostgreSQL on port 5432 (`aws-1-eu-central-1.pooler.supabase.com`) with HA connection pooler.
  - Applied and verified schema migrations through `014_fix_notifications_schema`.
- **E2E Testing & Postman MCP Automation**:
  - Playwright browser E2E test suite running against production (`https://etap-ai-work.vercel.app`) with zero console errors, validating authentication, bi-directional Arabic (RTL) mirroring, and registration flows.
  - Postman API collection (`ETAP-AI-WORK- API Tests`) executed via MCP server against production HF Space, verifying 35 endpoints and passing 102/105 tests (97.1%).
- **Dependabot 23 PR Consolidation**:
  - Unified and merged 23 security and feature dependency updates across GitHub Actions (SHA-pinned), Python packages (uvicorn, asyncpg, prophet, langchain-openai, langsmith, etc.), and UI packages (biome, happy-dom, jsdom, electron, etc.).
- **SonarCloud Clean Code Remediation**:
  - Remediated all reported bugs, code smells, duplicate fields, and unhandled exception paths, achieving a 100% Quality Gate Pass with Grade A maintainability and security.

#### Fixed & Remediated
- **Light Mode Dynamic Tokens**: Remediated 17 hardcoded dark hex constants in UI components (`LoginBackground.tsx`, `ResultViewer.tsx`, `AutoViewPanel.tsx`, `BrandLogo.tsx`) with adaptive CSS variables, achieving 100% theme parity.
- **Flaky SCADA Test Stabilization**: Hardened async queries and timeouts in `ScadaIntegration.test.tsx`, achieving **208/208 tests passed across 26 test files** in Vitest (`ui/`).
- **IEC 60909 Documentation & Formulations**: Scoped method documentation accurately to standard clauses (`Clause 3.7`) without unsubstantiated Method B/C claims.
- **Documentation Metadata Enforcement**: Enforced standardized YAML frontmatter, word count, and table of contents checks across all 30 major documentation files via `scripts/check_metadata.py`.

## [2.1.0] - 2026-09-16

### Production Hardening & Enterprise Deployment

#### Added
- **Database Persistence**: `ProjectSolverParameters` SQLAlchemy ORM model and async service layer in `api/services/solver_parameter_service.py`; eliminated all in-memory parameter dictionaries.
- **Real Edit & Re-run Execution**: End-to-end calculation re-run pipeline via `POST /api/v1/studies/re-run` (`api/services/study_execution_service.py`), creating immutable study snapshots and incrementing revisions.
- **Revision Concurrency Safety**: PostgreSQL `FOR UPDATE` row locking to prevent race conditions during version numbering.
- **Re-run Idempotency**: Support for `Idempotency-Key` request header in study execution endpoints with automatic replay of cached responses.
- **Modular Export Service**: Decoupled report generation in `api/services/export_generator.py` supporting PDF (ReportLab), Excel (OpenPyXL), CSV (RFC 4180 with formula injection sanitization), and JSON.
- **Python 3.8 Compatibility**: Added MD5 hashlib compatibility shim in PDF generator resolving OpenSSL `usedforsecurity` keyword issues on legacy runtimes.
- **Production Dockerfiles**: Multi-stage `Dockerfile.api` (Python 3.13-slim + tini) and `Dockerfile.ui` (Node 20 build + Nginx Alpine runtime) with non-root security boundaries.
- **Nginx SPA Configuration**: `ui/nginx.conf` with security headers (CSP, HSTS, X-Frame-Options), gzip compression, and `/healthz` endpoint.
- **Database Migration 011**: Alembic migration `011_add_hardening_tables.py` adding `project_solver_parameters`, `study_versions`, and `export_history` tables.
- **Prometheus Alerting**: Rules in `monitoring/alerts/production_hardening_alerts.yml` for SCADA bridge outages, study re-run latency (>30s), export failure rates (>5%), and revision deadlocks.
- **Disaster Recovery**: Comprehensive rollback guide in `DEPLOYMENT_ROLLBACK.md` and signed `PRODUCTION_RELEASE_CHECKLIST.md`.
- **Automated Smoke Test**: End-to-end verification script `scripts/smoke_test.py` supporting both remote `PRODUCTION_URL` and local ASGI transports.

#### Changed
- **Elimination of Mock Baselines**: Removed hardcoded baseline projects (`proj_cairo_west_132kv`, `proj_helwan_industrial`), fake version histories, and synthetic export records.
- **Fail-Closed SCADA Bridge**: `GET /api/v1/scada/live` verifies live connection with a 2.0s timeout and fails closed with HTTP 503 instead of falling back to synthetic data.
- **Frontend Error Handling**: `ui/src/lib/api.ts` throws structured `ApiError`; `ResultViewer.tsx` handles re-run rejections gracefully with toast alerts and drawer reset.
- **UI Dynamic Revisions**: Replaced static revision indicators with dynamic `Rev N` displays in `ChatWorkspace.tsx` and `ResultViewer.tsx`.


### Safe Stabilization Batch-1 (Docs & UI Placeholders)

#### Added
- Honest technical debt tracking table in `docs/STATUS.md` referencing open ROADMAP items (TD-001, TD-004, TD-009, TD-012).
- Explanatory footnote in `ROADMAP.md` clarifying variance between canonical 24 agents and earlier 19-agent snapshots.

#### Changed
- `ROADMAP.md`: Unified AI agent count to 24 specialized agents and removed duplicated stale v1.0.0 roadmap appendix.
- `ui/src/components/mfa/MFASetup.tsx`: Replaced styled text placeholder with production `QRCodeSVG` component from `qrcode.react`.
- `ui/src/components/layout/TopBar.tsx`: Cleaned placeholder comments in top navigation bar.
- `ui/src/components/DemoModeBanner.tsx`: Updated stale comment referencing deleted demo agents/studies.

### UI/Backend coverage — pass-2 (branch `fix/ui-backend-coverage-pass-2`)

This pass closes 4 of the 4 tasks left undone by pass-1 (TASK-8, 9, 11, 13, 14)
and adds backend infrastructure for two of them.

- **TASK-8 — AI/ML Playground page** (`ui/src/pages/AIPlayground.tsx`, route
  `/admin/ai-playground`). Tabs for all 5 endpoints in `api/ai_ml.py`:
  `predict/load`, `predict/fault`, `predict/anomaly`, `gnn/predict`, `rag/query`.
  JSON editor with required-key validation, result viewer, rate-limit indicator,
  recent-runs history. Playwright smoke tests in `ui/tests/ai-playground.spec.ts`.
- **TASK-9 — Feature Flags router + admin panel**. `api/feature_flags.py`
  converted from pure module to FastAPI router at `/api/v1/feature-flags` with
  `GET /`, `GET /{key}`, `PATCH /{key}` (admin-only). Toggles persist to
  `.feature-flags.json` so they survive restarts. New "Feature Flags" section
  in `Administration.tsx` with per-flag toggle, dev-override banner, loading
  and error states. Backend tests: `tests/test_feature_flags.py` (16 tests,
  all passing).
- **TASK-11 — Settings.tsx config-drift fix**. Removed the hardcoded
  `MCP_SERVERS` constant; the `MCPSettingsPanel` now fetches from a new
  `GET /api/v1/agents/mcp-servers` endpoint (added in `api/agents.py`) that
  reads `.mcp.json` and redacts all env values server-side. The constant is
  retained as `MCP_SERVERS_FALLBACK` and only shown when the backend is
  unreachable or `.mcp.json` is absent, with a visible banner explaining the
  fallback. Loading / error / degraded states all handled.
- **TASK-12 — Tests**. Added `tests/test_feature_flags.py` (16 backend tests)
  and `ui/tests/ai-playground.spec.ts` (5 Playwright smoke tests). All new
  tests pass.
- **TASK-13 — Security scan**. Ran `bandit -r api/ -ll` (0 HIGH, 0 CRITICAL,
  2 MEDIUM, 41 LOW — no new HIGH/CRITICAL introduced by pass-2) and
  `pnpm audit --audit-level=high` (3 HIGH in `undici`, all pre-existing and
  transitive via `@langwatch/scenario`). Report saved to
  `download/security-scan-2026-08-04.txt`.
- **TASK-14 — Documentation**. Added §12 "Pass-2 Update" to
  `UI_COVERAGE_REPORT.md` with re-counted endpoint inventory (150 HTTP + 4 WS =
  154 total, across 30 router files) and updated coverage score (77.9%, up
  from 68.3%).

#### Deviations from pass-1 (accepted, not reverted)

- **TASK-5** was implemented as a new `AgentsControlPanel.tsx` page rather
  than extending `CuaMonitor.tsx`. Accepted because the page already ships
  with tests and covers all 14 `agents.py` endpoints.
- **TASK-7** was implemented as a separate `Mfa.tsx` page rather than a tab
  in `Settings.tsx`. Accepted for the same reason.
- **TASK-10** was implemented as a separate `MagicLinks.tsx` page rather
  than a tab in `Login.tsx`. Accepted for the same reason.
- **`EmailOtp.tsx`** was added in pass-1 but is not in the original task
  list. Retained because it has tests and may be useful; documented as a
  pass-1 addition.

#### Residual gaps (follow-up pass-3 needed)

- `api/pe_stamp.py`, `api/dual_control.py`, `api/risk_scoring.py`,
  `api/error_debugger.py` still have zero UI consumers.
- `cua_confirmation_ws` WebSocket still has no UI consumer.
- `pnpm audit` 3 HIGH in `undici` need an override bump to `>=6.27.0`.

### Security — Python dependencies (pip)
- **LangChain 0.3.x → 1.x major upgrade** to resolve Dependabot alerts on
  `langchain-core`, `langchain-openai`, and `langsmith`. The 0.3.x line is
  end-of-life and ships vulnerable transitive dependencies (httpx, pydantic,
  requests). All langchain packages are now pinned to the maintained 1.x line:
  - `langchain-core>=1.0.0,<2` (resolves to 1.5.3 in uv.lock)
  - `langchain-openai>=1.0.0,<2` (resolves to 1.4.1)
  - `langchain-qdrant>=1.0.0,<2` (resolves to 1.1.0)
  - `langchain-community>=0.4.0,<0.5` (resolves to 0.4.2)
  - `langchain-experimental>=0.4.0,<0.5` (resolves to 0.4.2)
  - `langchain-neo4j>=0.10.0,<0.11` (resolves to 0.10.0)
  - `langsmith>=0.10.0,<0.11` (resolves to 0.10.15)
- **cryptography bumped 48.0.1 → 49.0.0+** (resolves to 50.0.0 in uv.lock) —
  fixes CVE-2026-26007 (subgroup attack on SECT curves) and the vulnerable
  bundled OpenSSL CVEs. (Dependabot suggested 46.0.5 but no such release
  exists on PyPI; we go straight to the latest stable line.)
- **PyJWT bumped 2.9.0 → 2.13.0** — fixes CVE-2026-32597 (accepts unknown
  `crit` header extensions) and CVE-2026-48526 (public-key JWK accepted as
  HMAC secret enables forged HS256 tokens).
- **starlette bumped 0.40.x → 1.3.1** + **fastapi bumped 0.115.4 → 0.135.0**
  (fastapi 0.133+ is the first release that drops the `starlette<1.0.0`
  upper bound). Fixes 6 CVEs that affect the 0.40.x starlette line:
  - Range header O(n²) DoS in FileResponse              (HIGH)
  - SSRF + NTLM credential theft via UNC paths on Win   (HIGH)
  - request.form() limit bypass DoS                      (HIGH)
  - Multipart large-file parsing DoS                     (MED)
  - Host header poisoning bypasses path security         (MED)
  - Arbitrary HTTP method dispatch via getattr           (MED)
- **nltk bumped 3.9.4 → 3.10.0** — fixes URL-Encoded Path Traversal in
  `nltk.data.load()` and 4 other CVEs (ReDoS, SSRF, path traversal).
- **Pygments bumped 2.18.0 → 2.20.0** — fixes ReDoS via GUID-matching regex.
- **setuptools bumped ≥68 → ≥83.0.0** (in `pyproject.toml` build-system) —
  fixes MANIFEST.in exclusion bypass via Unicode NFC/NFD normalization.
- **chromadb**: documented that the critical pre-auth code injection CVE
  (affects ≤1.5.9) has no upstream fix yet; mitigation is to never expose
  port 8000 to the public internet.

### Security — Node dependencies (npm)
- **pnpm-workspace.yaml**: added `overrides` block (pnpm 11+ reads overrides
  from `pnpm-workspace.yaml`, NOT from `package.json` `pnpm.overrides` field).
  This drops npm-side Dependabot alerts from 72 → 2 (the remaining 2 have
  no upstream fix available — see notes below).
- **protobufjs bumped 8.0.1 → ^8.6.6** — fixes the CRITICAL Arbitrary Code
  Execution CVE plus 24 high/medium alerts. The previous `overrides` block
  in `package.json` was pinning protobufjs to **exactly the vulnerable
  version** (8.0.1); this was the single most impactful fix in this release.
- **langsmith (npm) bumped 0.3.87 → ^0.8.0** — pulled in transitively by
  `langwatch`. Fixes 8 alerts (SSRF, prototype pollution, redaction bypass).
- **axios bumped → ^1.18.0** — fixes 10 alerts (prototype pollution,
  proxy inheritance, body limit bypass, maxBodyLength bypass).
- **brace-expansion bumped → ^5.0.8** — fixes 8 DoS alerts.
- **hono bumped → ^4.12.27** — fixes 8 alerts (CORS reflection, XSS,
  path traversal, body limit bypass).
- **js-yaml bumped → ^4.3.0** — fixes 3 quadratic CPU consumption alerts.
- **fast-uri bumped → ^3.1.4** — fixes 2 host-confusion alerts.
- **linkify-it bumped → ^5.0.2**, **liquidjs → ^10.27.1**,
  **postcss → ^8.5.18**, **shell-quote → ^1.9.0**, **tar → ^7.5.21**,
  **uuid → ^11.1.1**, **body-parser → ^2.3.0** — fix 1 alert each.
- **@opentelemetry/{exporter-prometheus, sdk-node, propagator-jaeger,
  core}** bumped — fix 8 OpenTelemetry alerts combined.
- **@hono/node-server bumped → ^2.0.5** — fixes 2 path-traversal alerts.
- **Remaining unfixable (documented in pnpm-workspace.yaml):**
  - `react-router` (HIGH, GHSA-qwww-vcr4-c8h2) — patched version 8.3.0 has
    not been published to npm. Mitigation: this app does not use RSC mode,
    so the vulnerable code path is unreachable.
  - `@ai-sdk/provider-utils` (LOW, GHSA-866g-f22w-33x8) — `@mastra/core`
    uses package aliases (`@ai-sdk/provider-utils-v5`/`-v6`) that resolve
    to old 3.x/4.x versions which pnpm overrides do not rewrite. Mitigation:
    DoS only via streaming LLM responses; track @mastra/core upstream.

### Changed
- `services/memory_service.py`: migrated from the deprecated LangChain 0.x
  API surface to the 1.x API:
  - `BaseChatModel.predict(text)` → `BaseChatModel.invoke(text).content`
  - `Chain.run(query)` → `Chain.invoke({"query": query})["result"]`
  - The internal `DummyLLM` fallback now exposes both `.invoke()` (1.x)
    and `.predict()` (legacy) for backward compatibility.
- `uv.lock`: regenerated against the new constraints (langchain 1.5.3,
  langsmith 0.10.15, cryptography 50.0.0, fastapi 0.141.1, starlette 1.3.1,
  nltk 3.10.1, pygments 2.20.0, pyjwt 2.13.0, setuptools 83.0.0).
- `pnpm-lock.yaml`: regenerated against the new overrides (protobufjs 8.6.6,
  langsmith 0.8.x, axios 1.18+, hono 4.12.27+, etc.).
- `package.json`: removed the legacy `"pnpm": { "overrides": {...} }` block
  (pnpm 11+ ignores it; overrides moved to `pnpm-workspace.yaml`). Kept the
  top-level `"overrides": {...}` block (read by npm).

### Verification
- `pip install --dry-run` against the new constraints resolves cleanly to
  the intended 1.x / 49.x / 1.3.x / 0.135.x / 3.10.x / 2.20.x / 83.x versions.
- `pnpm audit` reports 2 remaining vulnerabilities (down from 72), both
  with documented upstream-blocker reasons and mitigations.
- `uv lock --upgrade-package …` succeeded against the new constraints.
- AST scan confirms no remaining `.predict()` / `.run()` callsites on
  LLM/chain objects in `services/memory_service.py`.

## [1.1.0] - 2026-06-17

### Added
- PostGIS spatial provider for geospatial data (GIS integration layer)
- GIS ↔ Digital Twin bidirectional synchronization bridge
- ETAP ↔ AhmedETAP synchronization engine (import/export pipeline)
- GIS map visualization (6 layer types: load flow, voltage, fault, arc flash, protection, network)
- Property-based tests (Hypothesis): 22 tests covering skill validation, retry behavior
- Pydantic skill validation models (SkillMetadata, SkillDescription, ExecutionResult, SkillDefinition, SkillResponse[T])
- Tenacity retry decorators (network, skill, bounded, exponential backoff with jitter)
- Pre-commit CI pipeline (6 stages: quality, typecheck, tests, schema validation, security)
- Ruff linting configuration (extended rules: N, UP, C4, isort, line-length=100)
- Prometheus metrics instrumentation (counters, histograms, gauges, decorators)
- OpenTelemetry tracing (TracerProvider, spans, context propagation)
- Factory Boy test fixtures (SkillMetadata, ExecutionResult, ErrorResponse, SkillDescription)
- Analytical Jacobian for Newton-Raphson load flow (replaces finite-difference)
- Sparse LU factorization for fault analysis (replaces dense Zbus inversion)
- `__slots__` optimization on core model classes (Bus, Line, Load, Generator, Transformer, System)
- 31 integration tests for new modules (prometheus, tracing, factories)

### Changed
- Rebranded to "AhmedETAP" by Eng. Ahmed Elbaz

## [1.0.0] - 2026-06-16

### Added
- Load Flow analysis (Newton-Raphson, Fast Decoupled, DC-OPF)
- Short Circuit analysis (IEC 60909)
- Arc Flash analysis (IEEE 1584-2018)
- Harmonic Analysis (IEEE 519-2022)
- Protection Coordination (IEC 60255)
- Optimal Power Flow (AC/DC)
- Motor Starting analysis
- 25 AI agents with task planning and RAG context
- ETAP COM automation integration
- GIS integration (ArcGIS, QGIS)
- SCADA data model (IEC 61850)
- Digital Twin synchronization
- JWT authentication with RBAC (5 roles)
- Python sandboxing with AST validation
- Secrets management (HashiCorp Vault + Fernet)
- MFA support (TOTP + WebAuthn)
- RASP (Runtime Application Self-Protection)
- Smart Help system with context-aware assistance
- Command palette (Ctrl+K)
- Onboarding tour for new users
- Engineering workspace with resizable panels
- Context panel with item details and warnings
- Error recovery assistant
- React 19 frontend with Tailwind CSS 4
- Electron desktop app (Windows, Linux, macOS)
- 548 automated tests
- 13 CI/CD workflows
- Docker deployment support
- Kubernetes Helm charts
- Hugging Face Spaces deployment
- Dark and Light theme support
- Arabic and English internationalization (RTL)
- Comprehensive API documentation (Swagger/OpenAPI)

## [0.9.0] - 2026-05-01

### Added
- Transient stability analysis
- Cable sizing verification
- Earth grid calculation
- Renewable energy integration
- Battery storage analysis
- SCADA agent
- Digital twin agent
- Predictive analytics (LSTM, Random Forest)
- Anomaly detection (Isolation Forest)
- RAG knowledge base

## [0.8.0] - 2026-03-01

### Added
- Initial release of AhmedETAP
- Core computation engine
- FastAPI engineering service
- React frontend
- Docker deployment
