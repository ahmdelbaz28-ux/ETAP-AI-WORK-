# الخطة المرجعية المعتمدة — نقل طبقة التكامل المكتبي (`BAZspark_review` → `AhmedETAP`)

**المصدر المرجعي:** `C:\Users\EWS-01\Desktop\BAZspark_review`  
**الهدف في AhmedETAP:** `cad_bim/`, `cad_bim/transport/`, `cad_bim/autocad/`, `cad_bim/revit/`, `cad_bim/addin/`, `cad_bim/agents/`, `api/`, `src/mastra/agents/`, `desktop_bridges/`  
**حالة التنفيذ الحالية:** `STAGE_11_COMPLETED` (`v2.4.0` GA Release) ✅

| المرحلة | النطاق | الحالة |
|---|---|---|
| **المرحلة 0** | البنية التحتية والتحضير | ✅ **مكتملة 100% (`d846a473b`)** |
| **المرحلة 1** | AutoCAD Named Pipe Bridge | ✅ **مكتملة 100% (`07a1586d3` — 7/7 مع AutoCAD 2021)** |
| **المرحلة 2** | AutoCAD Drawing Commands — Priority 1 | ✅ **مكتملة 100% (`c5ff84f09` — 13/13 مع AutoCAD 2021)** |
| **المرحلة 3** | AutoCAD Advanced Commands — Priority 2 | ✅ **مكتملة 100% (`9c99746fa` — 8/8 مع AutoCAD 2021 PDF/SLD)** |
| **المرحلة 4** | Revit Named Pipe Bridge + Minimal `IExternalEventHandler` | ✅ **مكتملة (`33681ba48` — 7/7 + C# `0 Error(s)`)** |
| **المرحلة 5** | Revit BIM Commands — Priority 1 | ✅ **مكتملة (`1050e1bda` — 9/9 + C# `0 Error(s)`)** |
| **المرحلة 6** | Revit Advanced Commands — Priority 2 | ✅ **مكتملة (`5c8b2c3d2` — 6/6 + C# `0 Error(s)`)** |
| **المرحلة 7** | Revit → ETAP Category Mapper (69 فئة) & Sync Service (`category_mapper.py`, `dto.py`, `sync_service.py`, `electrical_extractor.py`) | ✅ **مكتملة 100% (9/9 + 76/76 regression)** |
| **المرحلة 8** | Unified Chat Integration (`cad_drafting_agent.py`, `src/mastra/agents/`, `request_canonical_execution`, Zero-Leak pipe names) | ✅ **مكتملة 100% (`37 passed` + `AutoCAD 2021` + `Gate C-1` + `Ruff` 0 errors)** |
| **المرحلة 9** | Screen Capture & Visual Verification (`cad_bim/transport/screen_capture.py`, `tests/cad_bim/test_screen_capture.py`) | ✅ **مكتملة 100% (`7/7` متضمنة نافذة `AutoCAD 2021` الحيّة `< 500ms` + `Ruff` + `Gate C-1`)** |
| **المرحلة 10** | E2E Integration Testing & Documentation (`ADR-020`, guides, security, concurrency & performance suites) | ✅ **مكتملة 100% (`21 passed` مع `AutoCAD 2021` + LoadFlow + 69-Cat Revit + Security + `Ruff` 0 errors؛ `live Revit` BLOCKED لعدم تثبيته)** |
| **المرحلة 11** | Production Hardening, C# Artifacts (`artifacts/cad_bim/`), Installer PS1, `VERSION` `2.4.0`, `ROADMAP.md` & `v2.4.0-cad-bim-ga` Tag | ✅ **مكتملة 100% (`0` أخطاء `dotnet Release`, `sync_version`, `anti-greenwash`, full `tests/cad_bim/`)** |
