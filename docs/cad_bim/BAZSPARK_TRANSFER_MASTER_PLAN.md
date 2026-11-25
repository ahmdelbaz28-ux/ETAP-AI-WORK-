# الخطة المرجعية المعتمدة — نقل طبقة التكامل المكتبي (`BAZspark_review` → `AhmedETAP`)

**المصدر المرجعي:** `C:\Users\EWS-01\Desktop\BAZspark_review`  
**الهدف في AhmedETAP:** `cad_bim/`, `cad_bim/transport/`, `cad_bim/autocad/`, `cad_bim/revit/`, `desktop_bridges/`  
**حالة التنفيذ الحالية:** `STAGE_0_COMPLETED` → التالي: **المرحلة 1 (`AutoCAD Named Pipe Bridge`)**

---

## 1. القرارات المعمارية المعتمدة (Owner Sign-Off)

1. **A1 — سجل الأوامر (`cad_bim/contracts/command_registry.json`):** الإبقاء على الأوامر الخمسة المنفذة فعلياً (`add_title_block`, `draw_network`, `draw_sld`, `route_conduits`, `sync_bim`) بحالة `implemented: true` في المرحلة 0، وعدم تفعيل أوامر المرحلتين 2 و5 إلا عند اكتمال معالجات Python وC# فعلياً للحفاظ على تطابق `test_command_registry_contract.py` بنسبة 100%.
2. **A2 — حوكمة أعلام الميزات (`api/feature_flags.py`):** تسجيل الأعلام الأربعة (`cad_desktop_bridge`, `autocad_drawing`, `revit_bim`, `revit_sync`) في `DEFAULT_FEATURE_FLAGS` بحالة Fail-Closed (`enabled: false`, `status: "pilot"`, `rollout_percentage: 0`) حتى الإطلاق العام في المرحلة 11.
3. **A3 — معمارية النقل (`cad_bim/transport/`):** الإبقاء على طبقة `WssGateway` و`pairing_manager` للاتصال السحابي دون تعديل `DesktopWssClient.cs`، وبناء طبقة Named Pipe المحلية المحمية بالـ ACL كمسار محلي متكامل داخل `cad_bim/transport/`.

---

## 2. متتبع المراحل الإحدى عشرة (Master Tracker — 0..11)

> **قاعدة صارمة:** لا يُنتقل من أي مرحلة إلى المرحلة التي تليها إلا بعد اجتياز 100% من جدول التحقق الخاص بها + عدم كسر حزمة Gate N2/N1/N3 القائمة.

| المرحلة | النطاق | الحالة |
|---|---|---|
| **المرحلة 0** | البنية التحتية والتحضير (`named_pipe_protocol.py`, `security.py`, `base_bridge.py`, `feature_flags.py`, `tests/cad_bim/test_transport_protocol.py`) | ✅ **مكتملة 100% (Verified)** |
| **المرحلة 1** | AutoCAD Named Pipe Bridge (`autocad_named_pipe_server.py`, `autocad_bridge.py`, `acad_api.py`, `command_dispatcher.py`, `screen_capture.py`) | ⏭️ **المرحلة التالية** |
| **المرحلة 2** | AutoCAD Drawing Commands — Priority 1 (`draw_line..get_entity_info`, SLD integration) | ⬜ لم تبدأ |
| **المرحلة 3** | AutoCAD Advanced Commands — Priority 2 (`ellipse/hatch/dimension/leader/blocks/modify/delete/plot_pdf/document/send_command`) | ⬜ لم تبدأ |
| **المرحلة 4** | Revit Named Pipe Bridge + Minimal `IExternalEventHandler` | ⬜ لم تبدأ |
| **المرحلة 5** | Revit BIM Commands — Priority 1 (`get_info..create_grid`, `create_conduit_run`) | ⬜ لم تبدأ |
| **المرحلة 6** | Revit Advanced Commands — Priority 2 (`wall/floor/column/beam/sheet/exports/undo_group/parameters`) | ⬜ لم تبدأ |
| **المرحلة 7** | Revit → ETAP Category Mapper (69 فئة) & Sync Service | ⬜ لم تبدأ |
| **المرحلة 8** | Unified Chat Integration (`cad_drafting_agent.py`, `src/mastra/agents/`, `request_canonical_execution`) | ⬜ لم تبدأ |
| **المرحلة 9** | Screen Capture & Visual Verification (`cad_bim/transport/screen_capture.py`) | ⬜ لم تبدأ |
| **المرحلة 10** | E2E Integration Testing (8 سيناريوهات) & Documentation (5 مستندات + `ADR-020`) | ⬜ لم تبدأ |
| **المرحلة 11** | Production Hardening & Release (`GA Flags 100%`, C# Release Addins + Installers, `v2.4.0-cad-bim-ga`) | ⬜ لم تبدأ |

---

## 3. سجل التحقق للمرحلة 0 (100% Passed)

| الفحص | الأمر المرجعي | النتيجة الفعلية |
|---|---|---|
| **Schemas & Framing** | `pytest tests/cad_bim/test_transport_protocol.py::test_schemas -xvs` | `1 passed` |
| **Pipe ACL Enforcement** | `pytest tests/cad_bim/test_transport_protocol.py::test_pipe_acl -xvs` | `1 passed` |
| **Feature Flags Governance** | `is_strict_feature_enabled` للأعلام الـ 4 | `[False, False, False, False]` |
| **Command Registry Contract** | الأوامر المعلنة `implemented: true` | `['draw_sld', 'draw_network', 'add_title_block', 'sync_bim', 'route_conduits']` |
| **Stage 0 Unit Suite** | `pytest tests/cad_bim/test_transport_protocol.py -xvs` | `6 passed` |
| **Gate N2 Regression Suite** | `pytest tests/test_command_registry_contract.py tests/test_cad_bim_honesty_and_sld.py tests/test_cad_bim_transport.py -xvs` | `32 passed` |
| **Meta-Guard Anti-Greenwash** | `python scripts/ci_anti_greenwash_guard.py` | `0 greenwashing violations detected` |
