# AhmedETAP Directive v2.0 — Delta Architecture & Execution Spec

> **Date:** 2026-11-29  
> **Source Baseline:** `c:\Users\EWS-01\Desktop\etap` (`VERSION = 2.4.1`, `HEAD = b012f2c2bd81dbef06e2afaecebd0510b53440aa` + completed v1 working tree deltas)  
> **Owner Decisions Approved:** `A1` (DEP-5 fail-closed ASR), `A2` (Delta-only scope), `A3` (Staged push/deploy + stop before Production for Maker-Checker approval)

---

## 1. Scope & Non-Duplication Policy

Previous v1 execution (`docs/directives/EXECUTION_REPORT.md`, Gate G4 local) already implemented and verified `V-01`, `V-02` *(status endpoint only)*, `V-03`, `V-04`, `V-06`, `A-01`–`A-08`, `C-01`, `C-02` *(10/12 functions)*, and `C-03`. Directive v2.0 executes **strictly the unimplemented deltas and corrections**, preserving all prior work and enforcing Rule G3 (zero unrequested deletions).

### Summary of Approved Deltas

1. **V-02 Residual Fix (`ui/src/store/chatStore.ts:1300`)**
   - `activateEmergencyStop` still requests `"/admin/cua/kill-switch/activate"` instead of `"/api/v1/admin/cua/kill-switch/activate"`. Audit and prefix any unprefixed `/admin/cua/kill-switch*` calls in `ui/src/`.

2. **Arabic/Gulf Voice Intelligence (`VG-01` .. `VG-05`) & Safety/ASR (`V-05`, `V-07`, `V-08`)**
   - **`VG-01` Shared Deterministic Normalization:** Pair `engine/arabic_text.py` (Python) and `ui/src/lib/arabicText.ts` (TypeScript) implementing NFKC normalization, diacritic/tatweel removal, alef/taa-marbuta/alef-maksura unification, Arabic-Indic digit folding (`٠-٩` → `0-9`), and standalone word-boundary phrase matching (`contains_phrase` / `containsPhrase`). Parity tested on `>= 15` edge cases.
   - **`VG-02` Single-Source Voice Lexicon:** Canonical `config/voice_intents_lexicon.json` plus `scripts/generate_voice_lexicon.py` generating `ui/src/lib/voiceLexicon.ts`. Preserves 100% of existing `_STUDY_INTENT_RULES` and `ELECTRICAL_VOICE_COMMANDS` entries (`G3`), adds Gulf/MSA/English synonyms across 11 dialect tags plus explicit distractors, ranks by longest-match then lower ambiguity/priority (`EMERGENCY_STOP` lowest priority), and wires `engine/unified_chat_core.py:parse_chat_study_intent`.
   - **`VG-03` Server-Side ASR Contract (`DEP-5` Fail-Closed Default):** Add `POST /api/v1/audio/transcribe` in `api/audio_routes.py` with `AUDIO_TRANSCRIBE_ENABLED=false` by default (returns HTTP `503` when disabled, `Rule G7` + `Decision A1`). When explicitly enabled by owner config, supports `openai_compatible` (`OPENAI_API_KEY` / BYOK) and `selfhosted` (`ASR_SELFHOSTED_URL`) backends in memory (zero disk persistence, `<= 10 MB`, RBAC + `30/min` rate limit, `language="ar"` + domain `initial_prompt`, plus `normalize_arabic` + `parse_chat_study_intent` post-processing).
   - **`VG-04` Dynamic Dialect Selector & Fallback:** Replace hardcoded `ar-EG` in `ui/src/hooks/useVoiceControl.ts:resolveSpeechLocale` with `localStorage` (`etap_voice_dialect`, default `"auto"`) selector in `ui/src/pages/Settings.tsx`, ordered fallback chain (`selected -> ar-SA -> ar-EG -> ar`), active dialect badge in the listening indicator, and full `ar.json`/`en.json` i18n keys.
   - **`VG-05` Offline Voice Gold Set Gate:** `tests/fixtures/voice_gold_set.json` (`>= 90` utterances across all intents & 11 dialects + `>= 15` negative distractors) enforced in both pytest and Vitest (`>= 95%` overall accuracy, `>= 90%` per dialect, `0` false `EMERGENCY_STOP` triggers, `<= 2%` silent misroutes).
   - **`V-05` Confirmation & Disambiguation:** Wire `VG-01`/`VG-02` into `useVoiceControl.ts`; require explicit confirmation dialog before `activateEmergencyStop` on voice `EMERGENCY_STOP` unless the emergency phrase repeats `2x` within `<= 10s`; display non-blocking toast when speech finishes without a match.
   - **`V-07` UI MediaRecorder Upload Integration:** Upgrade `startRecording`/`stopRecording` to upload audio to `POST /api/v1/audio/transcribe` when ASR is enabled and surface an honest disabled state/tooltip when backend returns `503` (`AUDIO_TRANSCRIBE_ENABLED=false`), preserving track cleanup and zero unauthenticated egress.
   - **`V-08` Security Attestation Reconciliation:** Document `DEP-5` (default-off ASR), Web Speech API vendor egress transparency note, and `VG-04` dialect controls in `docs/voice_copilot/voice_security_attestation.md`.

3. **Stage 2/3 Verification & Tracing Deltas (`C-02`, `C-04`, `C-05`)**
   - **`C-02` Tracing Closure:** Wrap `services/study_executor.py:execute_native` dispatch with `core/tracing.py` (`create_span`, `record_canonical_execution_attributes`), update `docs/DEAD_CODE_REGISTER.md` (`10 -> 12` `CONNECTED`), and expand `tests/test_c02_dead_code_wiring.py`.
   - **`C-04` Documentation Mirror Table:** Add `"Deploy Snapshot vs Source Repository"` section and `UI_BUILD_FINGERPRINT` verification note to `README.md` + `scripts/verify_readme_paths.py`.
   - **`C-05` 6-Area Guard Audit:** Verify/augment regression tests inside `tests/` covering kill-switch isolation, voice permissions/constraints, chat retry/failover, semantic cache, SSE heartbeat, and zero-guessing.

4. **Stage 4 UX & Visualization (`U-01` .. `U-03`)**
   - **`U-01` Live Per-Node Progress:** Emit node start and completion via `_emit_session_progress` inside `agents/workflow.py:_parallel_batches`, and render a compact live workspace progress strip in `ui/src/app/ChatWorkspace.tsx` showing percentage, active step message, and active `agent_key`.
   - **`U-02` UI Build Parity Diagnostics:** Add `GET /api/v1/diagnostics/ui-build` (`viewer+` RBAC/ABAC) returning `backend_version`, `deploy_sha`, `ui_dist_entry_hash`, and `ui_dist_fingerprint`; display comparison panel in `ui/src/pages/Diagnostics.tsx` and enforce via `scripts/check_ui_build_sync.py`.
   - **`U-03` Engineering Visualization (`recharts`):** Extend `ResultViewer.tsx` / create `ui/src/components/viewer/ResultsCharts.tsx` with Reference Voltage Bounds (`±5%`/`±10%`), logarithmic **TCC Relay Curve (`LineChart`)** for protection coordination, and **Arc Flash 495mm / PPE visual summary cards** backed by additive `data["chart_payload"]` in `services/study_executor.py`.

5. **Stage 5 CI, Staging Rollout & Production Maker-Checker Stop (`F-01` .. `F-04`)**
   - Rebuild `ui/`, sync `ui-dist/` + `UI_BUILD_FINGERPRINT`, regenerate `docs/api/ENDPOINT_MATRIX.md`, run all local CI gates (`ruff`, `tsc`, `vitest`, `bundlesize`, `depcruise`, Playwright), push to `origin/main` + deploy to Staging (`bazahmedux/AHMEDETAP`) via isolated ephemeral auth env (zero secret echoing), execute Staging probes, and **halt cleanly before Production deploy for explicit Owner Maker-Checker sign-off (`Decision A3`)**.
