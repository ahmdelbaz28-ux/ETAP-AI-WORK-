# Voice Copilot Security Attestation & QA Specification (Gate G.8)

**Status:** `Scaffolded, unverified until QA` *(not advertised in production UI until merge gate authorization)*  
**Branch:** `feature/voice-copilot`  
**Audit Authority:** Round 12 Executive Directive (`ETAP_Round12_Review_CAD_Phase3_VoiceCopilot.md`)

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
