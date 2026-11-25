# الخطة المرجعية المعتمدة — نقل طبقة التكامل المكتبي (`BAZspark_review` → `AhmedETAP`)

**المصدر المرجعي:** `C:\Users\EWS-01\Desktop\BAZspark_review`  
**الهدف في AhmedETAP:** `cad_bim/`, `cad_bim/transport/`, `cad_bim/autocad/`, `cad_bim/revit/`, `desktop_bridges/`  
**حالة التنفيذ الحالية:** `STAGE_3_COMPLETED` → التالي: **المرحلة 4 (`Revit Named Pipe Bridge + ExternalEventHandler`)**

---

## 1. القرارات المعمارية المعتمدة (Owner Sign-Off)

1. **A1 — سجل الأوامر (`cad_bim/contracts/command_registry.json`):** تطابق ثنائي الاتجاه 100% مع جسور C# (`test_command_registry_contract.py`)؛ لا يُعلن عن أي أمر `implemented: true` إلا بعد وجود تنفيذه الفعلي في Python وC#.
2. **A2 — حوكمة أعلام الميزات (`api/feature_flags.py`):** تسجيل الأعلام الأربعة (`cad_desktop_bridge`, `autocad_drawing`, `revit_bim`, `revit_sync`) في `DEFAULT_FEATURE_FLAGS` بحالة Fail-Closed (`enabled: false`, `status: "pilot"`, `rollout_percentage: 0`).
3. **A3 — معمارية النقل (`cad_bim/transport/`):** الإبقاء على طبقة `WssGateway` و`pairing_manager` دون كسر `DesktopWssClient.cs` مع طبقة Named Pipe المحلية المحمية بالـ Win32 DACL و`ImpersonateNamedPipeClient` + `validate_pipe_acl`.

---

## 2. متتبع المراحل الإحدى عشرة (Master Tracker — 0..11)

> **قاعدة صارمة:** لا يُنتقل من أي مرحلة إلى المرحلة التي تليها إلا بعد اجتياز 100% من جدول التحقق الخاص بها + عدم كسر حزمة Gate N2/N1/N3 القائمة.

| المرحلة | النطاق | الحالة |
|---|---|---|
| **المرحلة 0** | البنية التحتية والتحضير (`named_pipe_protocol.py`, `security.py`, `base_bridge.py`, `feature_flags.py`, `tests/cad_bim/test_transport_protocol.py`) | ✅ **مكتملة 100% (Verified @ `d846a473b`)** |
| **المرحلة 1** | AutoCAD Named Pipe Bridge (`autocad_named_pipe_server.py`, `autocad_bridge.py`, `acad_api.py`, `command_dispatcher.py`, `screen_capture.py`) | ✅ **مكتملة 100% (Verified @ `07a1586d3`, 7/7 incl. `--run-integration`)** |
| **المرحلة 2** | AutoCAD Drawing Commands — Priority 1 (`draw_line..get_entity_info`, SLD integration, Layer standards, Reconciliation, `INSUFFICIENT_DATA`) | ✅ **مكتملة 100% (Verified @ `c5ff84f09`, 13/13 incl. live `--run-integration`)** |
| **المرحلة 3** | AutoCAD Advanced Commands — Priority 2 (`ellipse/hatch/dimension/leader/blocks/modify/delete/plot_pdf/document/send_command`) | ✅ **مكتملة 100% (Verified 8/8 incl. live `AutoCAD 2021` `plot_pdf` + `full_sld_workflow`)** |
| **المرحلة 4** | Revit Named Pipe Bridge + Minimal `IExternalEventHandler` | ⏭️ **قيد البدء الآن** |
| **المرحلة 5** | Revit BIM Commands — Priority 1 (`get_info..create_grid`, `create_conduit_run`) | ⬜ لم تبدأ |
| **المرحلة 6** | Revit Advanced Commands — Priority 2 (`wall/floor/column/beam/sheet/exports/undo_group/parameters`) | ⬜ لم تبدأ |
| **المرحلة 7** | Revit → ETAP Category Mapper (69 فئة) & Sync Service | ⬜ لم تبدأ |
| **المرحلة 8** | Unified Chat Integration (`cad_drafting_agent.py`, `src/mastra/agents/`, `request_canonical_execution`) | ⬜ لم تبدأ |
| **المرحلة 9** | Screen Capture & Visual Verification (`cad_bim/transport/screen_capture.py`) | ⬜ لم تبدأ |
| **المرحلة 10** | E2E Integration Testing (8 سيناريوهات) & Documentation (5 مستندات + `ADR-020`) | ⬜ لم تبدأ |
| **المرحلة 11** | Production Hardening & Release (`GA Flags 100%`, C# Release Addins + Installers, `v2.4.0-cad-bim-ga`) | ⬜ لم تبدأ |

---

## 3. سجل التحقق التراكمي (Stages 0–3)

| المرحلة | الفحوصات المنجزة | النتيجة الفعلية |
|---|---|---|
| **المرحلة 0** | `test_transport_protocol.py` (6/6), flags `[False, False, False, False]`, `ci_anti_greenwash_guard.py` (0 violations), `check_docker_drift.py` | **PASSED 100%** |
| **المرحلة 1** | `pytest tests/cad_bim/test_autocad_bridge.py -xvs --run-integration` (7/7 مع `AutoCAD.Application` 2021 الحقيقي), `test_command_registry_contract.py` + `test_transport_protocol.py` (24/24), `ruff check`, `dotnet build -c Release` (`0 Error(s)`) | **PASSED 100%** |
| **المرحلة 2** | `pytest tests/cad_bim/test_autocad_commands.py -xvs --run-integration` (13/13 مع `AutoCAD.Application` 2021 الحقيقي), `Gate N2 + Stage 0/1`, `ruff check`, `dotnet build -c Release` (`0 Error(s)`), `ci_anti_greenwash_guard.py` | **PASSED 100%** |
| **المرحلة 3** | `pytest tests/cad_bim/test_autocad_advanced.py -xvs --run-integration` (8/8 شاملةً `plot_pdf` على `%PDF-1.7` الحقيقي و`full_sld_workflow` على `AutoCAD 2021`), `Gate N2 + Stage 0/1/2` (42 passed), `ruff check`, `dotnet build -c Release` (`0 Error(s)`), `ci_anti_greenwash_guard.py`, `check_docker_drift.py` | **PASSED 100%** |
