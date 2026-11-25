# الخطة المرجعية المعتمدة — نقل طبقة التكامل المكتبي (`BAZspark_review` → `AhmedETAP`)

**المصدر المرجعي:** `C:\Users\EWS-01\Desktop\BAZspark_review`  
**الهدف في AhmedETAP:** `cad_bim/`, `cad_bim/transport/`, `cad_bim/autocad/`, `cad_bim/revit/`, `cad_bim/addin/`, `desktop_bridges/`  
**حالة التنفيذ الحالية:** `STAGE_4_VERIFIED_OFFLINE` (Revit Desktop غير مثبّت على الجهاز) → التالي: **المرحلة 5 (`Revit BIM Commands — Priority 1`)**

---

## 1. القرارات المعمارية المعتمدة (Owner Sign-Off)

1. **A1 — سجل الأوامر (`cad_bim/contracts/command_registry.json`):** تطابق ثنائي الاتجاه 100% مع جسور C# (`test_command_registry_contract.py`).
2. **A2 — حوكمة أعلام الميزات (`api/feature_flags.py`):** تسجيل الأعلام الأربعة (`cad_desktop_bridge`, `autocad_drawing`, `revit_bim`, `revit_sync`) في `DEFAULT_FEATURE_FLAGS` بحالة Fail-Closed (`enabled: false`, `status: "pilot"`, `rollout_percentage: 0`).
3. **A3 — معمارية النقل (`cad_bim/transport/`):** طبقة `WssGateway` محفوظة بالكامل، مع قاعدة Named Pipe مشتركة (`BaseNamedPipeServer` في `pipe_utils.py`) تخدم `AutoCADNamedPipeServer` و`RevitNamedPipeServer`.

---

## 2. متتبع المراحل الإحدى عشرة (Master Tracker — 0..11)

> **قاعدة صارمة:** لا يُنتقل من أي مرحلة إلا بعد اجتياز 100% من اختبارات الوحدة/الأنابيب/العقود المتاحة، مع التصريح الصريح بأي اختبار host يتطلب Revit غير المثبت محلياً (`BLOCKED_NO_REVIT_HOST`).

| المرحلة | النطاق | الحالة |
|---|---|---|
| **المرحلة 0** | البنية التحتية والتحضير | ✅ **مكتملة 100% (`d846a473b`)** |
| **المرحلة 1** | AutoCAD Named Pipe Bridge | ✅ **مكتملة 100% (`07a1586d3` — 7/7 مع AutoCAD 2021)** |
| **المرحلة 2** | AutoCAD Drawing Commands — Priority 1 | ✅ **مكتملة 100% (`c5ff84f09` — 13/13 مع AutoCAD 2021)** |
| **المرحلة 3** | AutoCAD Advanced Commands — Priority 2 | ✅ **مكتملة 100% (`9c99746fa` — 8/8 مع AutoCAD 2021 PDF/SLD)** |
| **المرحلة 4** | Revit Named Pipe Bridge + Minimal `IExternalEventHandler` (`BazSparkRevitBridge`, `RevitNamedPipeServer`, `RevitBridge`, `RevitExternalEventHandler`) | ✅ **مكتملة برمجياً 7/7 + Release C# `0 Error(s)`** (اختبار Revit GUI الحي مُسجل `BLOCKED: Revit.Application غير مثبّت محلياً`) |
| **المرحلة 5** | Revit BIM Commands — Priority 1 (`get_info..create_grid`, `create_conduit_run`) | ⏭️ **قيد البدء الآن** |
| **المرحلة 6** | Revit Advanced Commands — Priority 2 (`wall/floor/column/beam/sheet/exports/undo_group/parameters`) | ⬜ لم تبدأ |
| **المرحلة 7** | Revit → ETAP Category Mapper (69 فئة) & Sync Service | ⬜ لم تبدأ |
| **المرحلة 8** | Unified Chat Integration (`cad_drafting_agent.py`, `src/mastra/agents/`, `request_canonical_execution`) | ⬜ لم تبدأ |
| **المرحلة 9** | Screen Capture & Visual Verification (`cad_bim/transport/screen_capture.py`) | ⬜ لم تبدأ |
| **المرحلة 10** | E2E Integration Testing & Documentation (`ADR-020` + 5 مستندات) | ⬜ لم تبدأ |
| **المرحلة 11** | Production Hardening & Release (`GA Flags 100%`, `v2.4.0-cad-bim-ga`) | ⬜ لم تبدأ |
