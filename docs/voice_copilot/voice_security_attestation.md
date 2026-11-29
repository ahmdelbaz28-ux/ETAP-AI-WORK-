# Voice Copilot Security Attestation & QA Specification (Gate G.8)

**Status:** `Sealed Locally (Stages 1–4 Automated, Playwright & 9-Probe Verified; Physical Windows Hardware Mic Indicator TC-V1 & Remote Post-Deploy HTTPS Probes Await Owner Staging/Prod Rollout)` *(updated from `Scaffolded, unverified until QA` under Executive Directive Stage 1 `V-08` & Stage 4 `F-03`)*  
**Branch:** `main` (consolidated from `feature/voice-copilot` at `v2.4.1`)  
**Audit Authority:** Round 12 Executive Directive (`ETAP_Round12_Review_CAD_Phase3_VoiceCopilot.md`) & Executive Execution Directive v2.4.1 (`Stage 1: V-01..V-08`)

---

## 1. Audio Privacy & Zero-Egress Guarantee (F10 / Gate G.2)

- **Primary Recognition Path:** Uses browser-native Web Speech API (`SpeechRecognition` / `webkitSpeechRecognition`) bound to active locale (`ar-EG` / `en-US`). Only client-recognized transcript strings enter React input state.
- **MediaRecorder Fallback Lifecycle:**
  - `startRecording()` opens local `navigator.mediaDevices.getUserMedia({ audio: true })`.
  - `stopRecording()` (and `recorder.onstop`) immediately stops every track (`mediaStreamRef.current.getTracks().forEach(t => t.stop())`), clears `audioChunksRef.current = []`, clears `audioBlob` (`setAudioBlob(null)`), and returns `null`.
  - **Zero Network Egress:** Zero `fetch`, `XMLHttpRequest`, or `WebSocket` calls transmit recorded audio bytes or audio Blobs anywhere. Verified automatically by Vitest network-spy assertions in `ui/src/hooks/__tests__/useVoiceControl.test.tsx`.

---

## 2. Dual Sanitization & Server Endpoint Security (F11 / Gate G.3)

### Client-Side Sanitization (`sanitizeVoiceInput` in `ui/src/hooks/useVoiceControl.ts`)
- Strips control characters (`\u0000-\u001F`, `\u007F-\u009F`) using space boundaries.
- Neutralizes backticks, template interpolation `${}`, braces, and backslashes before setting draft input.

### Server-Side Sanitization (`POST /api/v1/audio/sanitize` in `api/audio_routes.py`)
1. **Authentication & RBAC:** Enforces `Depends(require_role(*_ALLOWED_AUDIO_ROLES))` with minimum permitted role `viewer`. Anonymous callers receive `HTTP 401`; non-permitted roles (e.g., `guest`) receive `HTTP 403`.
2. **Rate Limiting:** Guarded by `@limiter.limit("30/minute", key_func=get_authenticated_or_ip_key)` via platform `UnifiedLimiter`. Burst attempts receive `HTTP 429`.
3. **Fail-Closed Behavior:** Exceptions inside `sanitize_audio_transcript` return `HTTP 500` (`AUDIO_SANITIZE_FAILED`) and **never** echo raw unsanitized text.
4. **Control-Char & Prompt-Injection Defanging:** Strips control characters using space boundaries and replaces jailbreak/system-prompt markers (`ignore previous instructions`, `system prompt`, `developer mode`, `jailbreak`, etc.) with `[FILTERED]`.

---

## 3. Bilingual Voice Command Mapping (Arabic / English)

| Intent Type | Arabic Triggers | English Triggers | Platform Command |
|---|---|---|---|
| `LOAD_FLOW` | `سريان الحمل`, `تدفق الحمل`, `احسب سريان`, `تحليل سريان` | `load flow` | `/flow` |
| `SHORT_CIRCUIT` | `تيار القصر`, `قصر الدائرة`, `احسب القصر`, `حساب القصر`, `عطل` | `short circuit`, `fault` | `/fault` |
| `ARC_FLASH` | `وميض القوس`, `قوس كهربائي`, `حساب وميض` | `arc flash`, `arc-flash` | `/arc-flash` |
| `PROTECTION_COORDINATION` | `تنسيق الوقاية`, `أجهزة الوقاية`, `منحنى التنسيق`, `ريليه` | `coordination`, `protection`, `relay` | `/coordination` |
| `MOTOR_STARTING` | `بدء المحرك`, `إقلاع المحرك`, `محرك` | `motor start`, `motor-start` | `/motor-start` |
| `EXPORT` | `تصدير التقرير`, `تقرير بي دي اف` | `export report`, `export pdf` | `/export pdf` |
| `DRAW_SLD` | `مخطط أحادي`, `رسم شبكة`, `لوحة أوتوكاد` | `draw sld`, `single line` | `/export dxf` |
| `EMERGENCY_STOP` | `إيقاف الطوارئ`, `طوارئ`, `وقف فوري` | `emergency stop`, `stop all`, `halt` | `EMERGENCY_STOP` → `activateEmergencyStop()` |

---

## 4. Emergency Stop & RBAC Unification (F12 / F13)

- **Unified Kill-Switch Path:** Both `MessageInput.tsx` and `AIAssistant.tsx` route `EMERGENCY_STOP` directly to `useChatStore.getState().activateEmergencyStop("Voice emergency stop")` — the exact same store action invoked by `EmergencyStopButton.tsx`.
- **RBAC Dispatch Guard (Gate 1b Interlock):** Voice input only populates sanitized text into the standard chat dispatch path; it introduces zero bypasses around `agent-exec/plan` or Approval Gateway. *(Note: Full Voice × CAD `403 INSUFFICIENT_PRIVILEGES` integration on `cad_bim_export` executes after Gate I.1 merges `feature/cad-bim-engine` and Gate I.2 rebases `feature/voice-copilot` onto `main`.)*

---

## 5. Physical Windows QA Test Case (`TC-V1` — Gate G.7 / Gate I.3 Handoff)

> Note: Placed here for Gate I.3 consolidation into `docs/cad_bim/windows_physical_qa_checklist.md` upon merge ordering, preserving strict branch isolation (`feature/voice-copilot` remains free of `cad_bim` paths per Gate H).

- **TC-V1:** *بعد فتح/استخدام الميكروفون ثم مغادرة الصفحة، يتأكد QA أن مؤشر الميكروفون في نظام التشغيل (Windows: شريط المهام) انطفأ تماماً على Chrome وEdge.*
  - Sign-off: `[ ]` Date: `______` Initials: `___`

---

## 6. WAF/RASP Interaction & i18n Key Reconciliation (Gate K.2 & K.3)

### K.2 — RASP Body Exemption for `/api/v1/audio/sanitize`
- `RASPMiddleware` (`security/wiring.py`) enforces platform-wide SQLi/XSS/CMDi inspection. Because natural electrical engineering speech (`"select bus 1 from feeder 2"`) matches `sqli_basic` (`\bselect\s+...\s+from\b`), `/api/v1/audio/sanitize` is placed in `RASPMiddleware._body_exempt_paths`.
- **Fail-Closed Guarantees Preserved:** `/api/v1/audio/sanitize` remains protected by JWT RBAC (`require_role` min `viewer`), SlowAPI rate-limiting (`30/minute`), Pydantic `max_length=10000` validation (`422`), `sanitize_transcribed_text` defanging + `500 AUDIO_SANITIZE_FAILED`, AND full RASP inspection on `query`/`path`/`headers`. RASP body inspection remains 100% active on all other API endpoints.

### K.3 — i18n Key Count Methodology Reconciliation
| Branch | Total Nodes (Dict + Leaf) | Leaf Translation Keys | Delta vs `origin/main` |
|---|---|---|---|
| `origin/main` (`75eab0a12`) | `440` | `400` | baseline |
| `origin/feature/voice-copilot` | `442` | `402` | `+2` leaf keys (`voiceInput.commandRecognized`, `voiceInput.networkError`) |
| `origin/feature/cad-bim-engine` (`840d9ff41`) | `486` | `444` | `+44` leaf keys + `+2` dict nodes (`chat.quickActions.cad`, `cadStudio`) |

The `486` baseline reported in earlier CAD/BIM reviews counted **total JSON nodes (444 leaves + 42 intermediate dictionary objects)** on `feature/cad-bim-engine`, whereas `feature/voice-copilot` branches directly from `origin/main` (`440` nodes / `400` leaves) and adds `2` leaf keys (`442` nodes / `402` leaves). Zero keys were removed.

---

## 7. Stage 1 Automated Verification & Directive Closure Record (`V-01` .. `V-08`)

- **V-01 (`Permissions-Policy`):** Updated `api/security_headers.py` (with `PERMISSIONS_POLICY_OVERRIDE`), `vercel.json`, `ui/vercel.json`, `nginx.conf`, `ui/nginx.conf`, `cloudflare/worker*.js`, `deploy/k8s/ingress.yaml`, and Akamai EdgeWorker to `microphone=(self)` while keeping `camera=()` and `geolocation=()` locked. Verified via `tests/test_security_headers.py` (7 passed) and Playwright Chromium fake-media E2E `ui/tests/voice-permissions-policy.spec.ts` (1 passed).
- **V-02 / V-03 / V-04 (CUA Kill-Switch RBAC, Session Scope, & Durable Persistence):** Added `GET /api/v1/admin/cua/kill-switch/status` (JWT RBAC `admin`+`operator`), session-scoped isolation via `api/session_ownership.py` + `agents/life_safety.py`, Alembic migration `026_add_kill_switch_state` + `api/kill_switch_store.py` startup rehydration in `core/bootstrap.py` (fail-closed on DB boot failure). Verified via `tests/test_cua_kill_switch_v02_v03_v04.py` (10 passed), `tests/test_life_safety.py`, `tests/test_life_safety_killswitch.py`, and Vitest `emergency-stop.test.tsx` + `chatStore.test.ts`.
- **V-05 / V-06 / V-07 (Declarative Bilingual Parser, i18n, Fallback & Sanitization):** Extracted `ELECTRICAL_VOICE_COMMANDS` + `normalizeArabicVoiceText` + non-guessing `"ambiguous"` resolution in `ui/src/hooks/useVoiceControl.ts`; wired `useTranslation()` `voiceInput.*` keys in `MessageInput.tsx` and `AIAssistant.tsx`; mapped `POST /api/v1/audio/sanitize` in `security/abac.py`; added localized MediaRecorder fallback banner + JSON-only server transcript sanitization while strictly enforcing Gate G.2 (zero raw audio blob egress).
- **Remaining Owner / Live Sign-off Items (Stage 4 Handoff):**
  - **Local Stage 4 Probes Passed:** Ephemeral `TestClient(api.routes:app)` 9-probe harness verified `Permissions-Policy: geolocation=(), microphone=(self), camera=()`, `POST /api/v1/audio/sanitize` (`401` anon / `200` authenticated + `[FILTERED]` prompt-injection defanging + RASP exemption), session-scoped Kill-Switch isolation, and rebuilt `ui-dist/` (`UI_BUILD_FINGERPRINT = 0d198670314b...`). Playwright Chromium (`--workers=1`) passed `voice-permissions-policy.spec.ts` and `voice-v07-fallback.spec.ts` (`2 passed in 11.2s`).
  - **Remote Post-Deploy Probes (Owner Execution After Staging/Prod Deploy):** Verify `Permissions-Policy: microphone=(self)` on live HTTPS Staging/Production headers (`F-02`).
  - **Physical Hardware QA (`TC-V1`):** Owner physical Windows Chrome/Edge mic-indicator sign-off above (`[ ]` checkbox).

---

*Sealed under Executive Directive Stage 4 (`F-03`) on 2026-11-29.*


---

## 8. Directive v2.0 Reconciliation (`V-08`, `DEP-5`, `VG-01`..`VG-05`, `V-05-2`, `V-07`)

- **Web Speech API Vendor Egress Disclosure (`V-08`):** Browser-native `SpeechRecognition` / `webkitSpeechRecognition` delegates audio recognition to the browser vendor's cloud speech engine (Chrome/Edge). Operators handling strictly air-gapped or sovereign audio MUST NOT rely on browser cloud `SpeechRecognition` and should instead either enter text directly or enable an internal self-hosted ASR node (`ASR_PROVIDER=selfhosted`, `ASR_SELFHOSTED_URL=...`).
- **Fail-Closed Server ASR Contract (`DEP-5` / `VG-03`):**
  - `POST /api/v1/audio/transcribe` and `GET /api/v1/audio/transcribe/status` remain **disabled by default (`AUDIO_TRANSCRIBE_ENABLED=false`)** — returning `HTTP 503 AUDIO_TRANSCRIBE_DISABLED` without touching disk or network (`Owner Decision A1`, `Rule G7`).
  - When explicitly opted in by the platform owner (`AUDIO_TRANSCRIBE_ENABLED=true`), audio payloads are processed **purely in memory** (`<= 10 MB`, `HTTP 413` on overflow, `HTTP 415` on invalid MIME), gated by JWT RBAC (`require_role(*_ALLOWED_AUDIO_ROLES)`), ABAC action `audio_transcribe`, SlowAPI rate-limiting (`30/minute`), and downstream `sanitize_transcribed_text` + `normalize_arabic` + `parse_chat_study_intent`. Binary multipart uploads to `/api/v1/audio/transcribe` exempt only body regex scanning in `RASPMiddleware` while preserving query/header/path inspection.
- **Gulf Arabic & 11-Dialect Support (`VG-01`, `VG-02`, `VG-04`, `VG-05`):**
  - Shared normalization parity enforced between `engine/arabic_text.py` and `ui/src/lib/arabicText.ts`.
  - Shared single-source lexicon (`config/voice_intents_lexicon.json` -> `scripts/generate_voice_lexicon.py` -> `ui/src/lib/voiceLexicon.ts`) eliminates `ar-EG` hardcoding via `etap_voice_dialect` selector (`auto | ar-SA | ar-AE | ar-KW | ar-BH | ar-QA | ar-OM | ar-EG | en-US`) and fallback chain (`selected -> ar-SA -> ar-EG -> ar`).
  - Negated phrases and everyday distractors (e.g. `"وقف التحميل"`) are filtered explicitly before command matching, keeping `EMERGENCY_STOP` at lowest lexicon priority and gating first-time voice activation behind `VoiceEmergencyConfirmDialog` unless repeated `2x` within `<= 10s` (`V-05-2`).
- **Remaining Owner Live Sign-Off:** `TC-V1` physical hardware mic indicator check and remote Staging/Production `Permissions-Policy` header verification (`F-02`).
