# AhmedETAP Chat-First UX/UI Remediation (UI-R1) — Gate G3 Final Verification Report

- **Date:** 2026-12-01
- **Campaign:** `UI-R1` (`UX-01` .. `UX-24`) + Cross-Environment Staging/Production Wiring & Customer Journey Hardening
- **Base Baseline Reference:** [`chat-first-baseline.md`](chat-first-baseline.md)
- **Verdict:** **PASS — Gate G3 Approved**

---

## 1. Executive Summary

All planned UI-R1 remediation waves (`Wave 1` P0 fixes, `Wave 2` P1 fixes, `Wave 3` P2 polish & a11y), cross-environment Vercel/HF Space/API routing fixes, and `customer-journey.spec.ts` Staging acceptance gates are verified passing after final edits:

- **Vitest (`pnpm --prefix ui test`):** **55/55 test files passed (358/358 tests passed, 0 failed, 0 skipped)** in `124.84s`, including all 15 suites in `ui/src/__tests__/chat-first-ux/`, expanded `ui/src/lib/__tests__/api-base-url.test.ts` (9 tests), and `ui/src/hooks/__tests__/useAuth.test.tsx` (12 tests).
- **Playwright UI-R1 Matrix (`tests/chat-first-rtl.spec.ts --workers=1`):** **13/13 passed** in `2.3m` covering `UX-01` through `UX-24` in RTL (`ar`) and LTR (`en`) across `1920x1080`, `1600x900`, `1440x900`, `1366x768`, `1280x800`, and `390x844`.
- **Playwright Staging Customer Journey (`tests/customer-journey.spec.ts --workers=1`):**
  - Against live Staging HF Space (`https://bazahmedux-ahmedetap.hf.space`): **1/1 passed** (`59.7s`).
  - Against live Staging Vercel (`https://etap-ai-work-staging.vercel.app`): **1/1 passed** (`1.2m`).
  - Locally with `:8000` stopped: deterministic fast-fail in `9.9s` pointing to `127.0.0.1:8000` HTTP 502 instead of timing out with `"Invalid credentials (HTTP 502)"`.
- **TypeScript / DepCruiser / Bundle Budget / Build Sync / Lint:**
  - `pnpm --prefix ui run build` (`tsc -b && vite build`): **PASS** (`3.34s`, `0` errors).
  - `pnpm run lint` (`tsc --noEmit`) & `pnpm --prefix ui run typecheck` (`tsc -b`): **PASS** (`0` errors).
  - `pnpm run lint:boundaries` (`depcruise`): **PASS** (`no dependency violations found (108 modules, 310 dependencies cruised)`).
  - `pnpm run bundlesize`: **PASS** (`70` JS/CSS files, `2.77 MB` raw, `0.77 MB` gzip `<= 5 MB`; Entry JS `94.72 KB` gzip `<= 512 KB`; Global CSS `27 KB` gzip `<= 153.6 KB`).
  - `py -3.12 scripts/check_ui_build_sync.py --require-dist`: **PASS** (`in_sync: True`, `UI_BUILD_FINGERPRINT = 552426addc52314a40cbd94d57de16b92ad509f6cb9b3419f7bfa058972ca7fd`, `fingerprint_matches: True`, `source_dist_matches: True`).
  - `pnpm --prefix ui exec eslint . --max-warnings=0`: **0 new errors, 0 warnings** (`1` pre-existing error at `src/hooks/__tests__/useVoiceControl.test.tsx:572:13` vs baseline `87`).
  - `pnpm --prefix ui exec biome lint --diagnostic-level=error .`: **0 new errors** (`6` pre-existing errors exclusively in `src/pages/CadStudio.tsx`, down from `9` at Wave 0 baseline; `ChatWorkspace.tsx` and `ApprovalCard.tsx` now clean at `0` errors).
- **Backend Verification (`py -3.12 -m pytest`):** **48/48 passed** across `test_vercel_and_journey_hardening.py` (2), `test_security_headers.py` (7), `test_cors_strict_allowlist.py` (6), `test_stage4_u01_u02_u03.py` (3), and `test_staging_db_guards.py` (30). `ci_anti_greenwash_guard.py` reported `0 greenwashing violations detected`.

---

## 2. Wave 0 Baseline vs. Post-Fix Empirical Comparison (`chat-first-rtl.spec.ts`)

### 2.1 RTL (`lang=ar`, `dir=rtl`) Viewport Matrix

| Viewport | Wave 0 Composer (`390x844`) | Post-Fix Composer | Wave 0 Header Overflow | Post-Fix Header Overflow | Wave 0 Buttons `<44x44` | Post-Fix Buttons `<44x44` | Wave 0 `scrollables` | Post-Fix `scrollables` | Post-Fix `scrollWidth / vw` | Post-Fix `h1` |
|---|---|---|---|---|---|---|---|---|---|---|
| `1920x1080` | `998..1080` | `998..1080` | `0` | **`0`** | `22 / 32` | **`0 / 36`** | `0` | `0` (fits desktop) | `1920 / 1920` | `"مساحة المحادثة الهندسية"` |
| `1600x900` | `818..900` | `818..900` | `12` | **`0`** | `22 / 32` | **`0 / 36`** | `0` | **`1`** | `1600 / 1600` | `"مساحة المحادثة الهندسية"` |
| `1440x900` | `818..900` | `818..900` | `16` | **`0`** | `24 / 34` | **`0 / 33`** | `0` | **`1`** | `1440 / 1440` | `"مساحة المحادثة الهندسية"` |
| `1366x768` | `686..768` | `686..768` | `24` | **`0`** | `24 / 34` | **`0 / 33`** | `0` | **`1`** | `1366 / 1366` | `"مساحة المحادثة الهندسية"` |
| `1280x800` | `718..800` | `718..800` | `28` | **`0`** | `24 / 34` | **`0 / 33`** | `0` | **`1`** | `1280 / 1280` | `"مساحة المحادثة الهندسية"` |
| `390x844` | `884..966` (**off-screen**) | **`766..844` (on-screen)** | `31` | **`0`** | `23 / 30` | **`0 / 28`** | `0` | **`1`** | `390 / 390` | `"مساحة المحادثة الهندسية"` |

Note: Main `ChatWorkspace` renders `0` text nodes `<12px` and `0` interactive buttons `<44x44` in dedicated assertion test #8 (`UX-10 & UX-08`). In Test #1's full mocked-drawer matrix fixture, `<12px` count dropped from `26..35` to `1..4` (only internal `critical` priority pills / error status badge in the mocked preview fixture).

### 2.2 LTR (`lang=en`, `dir=ltr`) Matrix

| Viewport | Wave 0 Composer | Post-Fix Composer | Wave 0 Header Overflow | Post-Fix Header Overflow | Wave 0 Buttons `<44x44` | Post-Fix Buttons `<44x44` | Post-Fix `h1` |
|---|---|---|---|---|---|---|---|
| `1440x900` | `818..900` | `818..900` | `16` | **`0`** | `24 / 34` | **`0 / 33`** | `"Engineering Chat Workspace"` |
| `390x844` | `884..966` (off-screen) | **`766..844` (on-screen)** | `31` | **`0`** | `23 / 30` | **`0 / 28`** | `"Engineering Chat Workspace"` |

---

## 3. UI-R1 Requirement Coverage (`UX-01` .. `UX-24`)

| Area | Ticket IDs | Verification Evidence |
|---|---|---|
| Mobile composer reachability & single scroll column (`390x844`) | `UX-01` | `tests/chat-first-rtl.spec.ts` #3 + `mobile-composer.test.tsx` |
| Two-tier responsive header, logical CSS, localized `h1`, >=44x44 controls | `UX-02`, `UX-24` | `tests/chat-first-rtl.spec.ts` #5, #8, #13 + `drawers-charts-a11y.test.tsx` |
| Inline pending approvals discoverability `<1536px` & idempotent resolve | `UX-03` | `tests/chat-first-rtl.spec.ts` #7 + `approval-discoverability.test.tsx` |
| Portal-rendered accessible modals (`Modal`, `SlideOverDrawer`, `useDialogA11y`) | `UX-04`, `UX-22` | `tests/chat-first-rtl.spec.ts` #4, #13 + `modal-portal.test.tsx` + `drawers-charts-a11y.test.tsx` |
| Non-intrusive inline `ResultCard` (no auto-opening modal; auto-expanded mini charts) | `UX-05`, `UX-23` | `tests/chat-first-rtl.spec.ts` #6, #13 + `result-no-auto-open.test.tsx` + `drawers-charts-a11y.test.tsx` |
| Localized unambiguous copy, honest status indicators, 30s TTL staleness | `UX-06`, `UX-07`, `UX-17` | `auto-approve-copy.test.tsx` + `status-truthfulness.test.tsx` + `inline-timeline-and-grid.test.tsx` |
| RTL charts in `dir="ltr"` container with Arabic legend & unified standard labels | `UX-08`, `UX-09` | `tests/chat-first-rtl.spec.ts` #9 + `charts-legend.test.tsx` + `standard-consistency.test.tsx` |
| Typography `>=12px`, touch targets `>=44x44`, inline `AgentTimeline` | `UX-10`, `UX-11`, `UX-12` | `tests/chat-first-rtl.spec.ts` #8, #12 + `inline-timeline-and-grid.test.tsx` |
| System shortcuts (`Ctrl+K` without breaking `/`), cold-load `/` routing guard | `UX-13`, `UX-14` | `tests/chat-first-rtl.spec.ts` #10, #12 + `system-tools.test.tsx` |
| `AutoViewPanel` responsive overlay `<1536px`, `ParametersDrawer` error/retry, `GridEditorViewer` | `UX-15`, `UX-16`, `UX-18` | `tests/chat-first-rtl.spec.ts` #11, #12 + `panels-and-routing.test.tsx` + `inline-timeline-and-grid.test.tsx` |
| Voice 45s timer/dialect/draft, live `TokenBudget`, non-occluding top-end toasts | `UX-19`, `UX-20`, `UX-21` | `tests/chat-first-rtl.spec.ts` #13 + `voice-draft-and-timer.test.tsx` + `token-budget-live.test.tsx` + `toast-non-occlusion.test.tsx` |
| Biome/ESLint cleanup in `ChatWorkspace.tsx` & `ApprovalCard.tsx` | Hygiene | `ChatWorkspace.tsx` native backdrop button (`L135-153`); `ApprovalCard.tsx` module-level `getRemainingSeconds` helper |

---

## 4. Cross-Environment Wiring & Customer Journey Remediation Summary

- **Vercel Project Link (`.vercel/project.json`):** Restored Production link `prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I` (isolated from Staging `prj_XHvIpATc0SF11QBeCNPatRe5t8Af`).
- **Root Production `vercel.json`:** Added `/api/(.*)`, `/health`, `/healthz`, `/readyz` rewrites to `https://ahmdelbaz28-ahmedetap-platform.hf.space`, added `wss://*.hf.space` to CSP `connect-src`, and removed `'unsafe-eval'`.
- **UI Staging `ui/vercel.json`:** Aligned build/install/dev scripts with `pnpm` and removed `'unsafe-eval'`.
- **Staging Workflow (`.github/workflows/cd-staging.yml`):** Separated `staging-hf-ui-dist` (empty `VITE_API_URL`, same-origin) from `staging-ui-dist` (Vercel Staging Worker), removed `'unsafe-eval'` and `*.trycloudflare.com` / `*.workers.dev` wildcards from Vercel Staging CSP.
- **Runtime API URL Guard (`ui/src/lib/api-base-url.ts`):** Enforced same-origin (`""`) on `*.hf.space` regardless of baked `VITE_API_URL`, recognized `bazahmedux-ahmedetap.hf.space` and `ahmedetap-staging-proxy.ahmedetap.workers.dev` as Staging, fail-closed on Vercel `-git-` preview hosts without `VITE_API_URL`, and stripped trailing slashes.
- **HF Space CSP (`hf-space/app.py`):** Enabled `connect-src 'self' ws: wss:` for same-origin WebSocket sessions and notifications.
- **Auth Error Honesty (`ui/src/hooks/useAuth.tsx`):** Surface `"Backend service unavailable (HTTP <status>)"` for HTTP `>= 500` instead of misleading `"Invalid credentials (HTTP 502)"`.
- **Playwright Customer Journey (`ui/tests/customer-journey.spec.ts`):** Added `<5s` fast-fail health precheck when running against local Vite without backend `:8000`, switched chat SSE test prompt to non-study engineering question so Staging streams incremental tokens (`text/event-stream`), derived direct API origin cleanly for `.hf.space` vs Vercel Staging Worker, and aligned Arc Flash assertions faithfully with `M1-A` (`PILOT` `403 PILOT_FEATURE_FLAG_DISABLED` or `200` with `NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL` banner/result card).
