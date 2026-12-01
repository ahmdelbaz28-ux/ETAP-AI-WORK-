# AhmedETAP Chat-First UI — Wave 0 Empirical Baseline (`chat-first-baseline.md`)

- **Date:** 2026-11-30
- **Branch / Base Head:** `main` (pre-remediation Wave 0 measurement)
- **Measurement Harness:** `ui/tests/chat-first-rtl.spec.ts` (Playwright Chromium + mocked REST/SSE) + `pnpm --prefix ui test` + `pnpm --prefix ui typecheck` + `pnpm --prefix ui lint`

---

## 1. Automated Verification Baseline (`W0-2`)

| Check Command | Baseline Result | Notes |
|---|---|---|
| `pnpm --prefix ui typecheck` (`tsc -b`) | **PASS** (0 errors) | Clean TypeScript baseline |
| `pnpm --prefix ui lint` (`biome lint .`) | **9 pre-existing errors** (286 files checked) | Pre-existing in `ApprovalCard.tsx:283`, `useVoiceControl.ts:142` (×2), `CadStudio.tsx` (×6). Target: **0 new lint errors**. |
| `pnpm --prefix ui test` (Vitest) | **40 test files passed, 320 tests passed** (83.99s) | Full characterization suite green before edits |
| Characterization subset (`src/__tests__/p6/`, `chat-first-ui.test.ts`) | **7 test files passed, 36 tests passed** (6.05s) | Covers `chatStore.test.ts`, `emergency-stop*.test.*`, `gateN3AndArcFlash.test.tsx`, `resultId-contract.test.ts`, `feature-flag.test.ts`, `chat-first-ui.test.ts` |
| `pnpm --prefix ui test:e2e -- tests/chat-first-rtl.spec.ts` | **2 passed** (27.3s) | Regression net active in RTL (`ar`) and LTR (`en`) |

---

## 2. Live Empirical Viewport Matrix (`W0-1` — Pre-Fix Measurements)

Note: Navigating directly to `/` on cold load reproduced **UX-14** (`/` → `/dashboard` → `/advanced/dashboard` race before `useChatFirstUi()` resolved, landing on the Legacy UI instead of `ChatWorkspace`). Wave 0 baseline measurements below were captured on `/assistant` so `ChatWorkspace` mounts deterministically across all viewports.

### 2.1 RTL (`lang=ar`, `dir=rtl`) Matrix

| Viewport | `composerRect` (top..bottom / vh) | `scrollables` | `docScrollH / clientH` | Header Height | Header Overflow Nodes (count) | Sample Clipped `data-testid`s | Nodes `<12px` | Buttons `<44×44` / Total | Title (`h1`) |
|---|---|---|---|---|---|---|---|---|---|
| `1920×1080` | `998..1080` / 1080 | `0` | 1080 / 1080 | 56px | **0** | — | 35 | 22 / 32 | `"Chat Workspace"` |
| `1600×900` | `818..900` / 900 | `0` | 900 / 900 | 56px | **12** | `user-profile-badge`, `chat-logout-btn` (`left: -123`) | 35 | 22 / 32 | `"Chat Workspace"` |
| `1440×900` | `818..900` / 900 | `0` | 900 / 900 | 56px | **16** | `beta-capacity-badge`, `support-channel-link`, `user-profile-badge`, `chat-logout-btn` (`left: -359`) | 34 | 24 / 34 | `"Chat Workspace"` |
| `1366×768` | `686..768` / 768 | `0` | 768 / 768 | 56px | **24** | `toggle-feed-drawer`, `toggle-activity-drawer`, `beta-capacity-badge`, `user-profile-badge`, `chat-logout-btn` | 34 | 24 / 34 | `"Chat Workspace"` |
| `1280×800` | `718..800` / 800 | `0` | 800 / 800 | 56px | **28** | `emergency-stop` (`left: -83`), `toggle-feed-drawer`, `toggle-activity-drawer`, `user-profile-badge`, `chat-logout-btn` | 34 | 24 / 34 | `"Chat Workspace"` |
| `390×844` | **`884..966` / 844 (OFF-SCREEN)** | **`0`** | 844 / 844 | 56px | **31** | `ai-settings-trigger`, `auto-approve-toggle`, `emergency-stop`, `toggle-feed-drawer`, `chat-logout-btn` | 26 | 23 / 30 | `"Chat Workspace"` |

### 2.2 LTR (`lang=en`, `dir=ltr`) Matrix

| Viewport | `composerRect` | `scrollables` | Header Overflow Nodes | Nodes `<12px` | Buttons `<44×44` / Total | Title (`h1`) |
|---|---|---|---|---|---|---|
| `1440×900` | `818..900` / 900 | `0` | **16** (`beta-capacity-badge`, `support-channel-link`, `user-profile-badge`, `chat-logout-btn` past `right: 1799`) | 34 | 24 / 34 | `"Chat Workspace"` |
| `390×844` | **`884..966` / 844 (OFF-SCREEN)** | `0` | **31** (`ai-settings-trigger`..`chat-logout-btn` past `right: 791`) | 26 | 23 / 30 | `"Chat Workspace"` |

---

## 3. Confirmed Defect Inventory (Linked to Waves 1–3)

1. **UX-01 (P0):** On `390×844`, root `ChatWorkspace` uses `h-screen overflow-hidden` (`L162`), header + title strip + `chat-empty-state` + `QuickActionsBar` exceed `844px`, pushing `form[data-testid=message-input-form]` to `y=884..966` (unmounted/clipped off-screen) with `scrollablesCount=0`.
2. **UX-02 (P0):** Single-row `<header>` overflows at `≤1600px` (`12/16/24/28/31` overflowing DOM nodes in RTL, `16/31` in LTR); uses physical `ml-auto` (`L201`) and `pl-2 border-l` (`L300`), lacks `chat.*` keys in `ar.json`/`en.json` so `<h1>` renders `"Chat Workspace"` in Arabic, and clips `EmergencyStopButton` at `1280×800` & `390×844`.
3. **UX-03 (P0):** `<aside className="hidden 2xl:flex ..."><SessionFeed /></aside>` (`L454`) hides `ApprovalCard` under `1536px` (`display:none`). Only non-clickable `<span>Pending Approvals: 1 action(s) awaiting review</span>` (`MessageInput.tsx:453`) exists outside the hidden drawer.
4. **UX-04 (P0):** `Modal.tsx` renders inline (no `createPortal`) inside `ChatWorkspace.tsx` drawers using `animate-in` transforms (`L467/471/493/497`), breaking `position: fixed` containment.
5. **UX-05 (P0):** `chatStore.ts:391` (`handleResultReadyEvent`) sets `selectedResultId: get().selectedResultId ?? resultId`, auto-opening `ResultViewer` modal upon the first `result_ready` event instead of showing results inline inside chat.
6. **UX-14 (P1 — Observed in W0):** Cold navigation to `/` triggers React Router redirect `/dashboard` → `/advanced/dashboard` before `fetchFeatureFlags()` resolves, causing `useChatFirstUi()` to see `pathname.startsWith("/advanced")` and force legacy UI.
