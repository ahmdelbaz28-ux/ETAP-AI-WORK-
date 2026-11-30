# تقرير تنفيذ rc1 — 2026-11-30 — `release/v2.4.1-rc1`

> تقرير حالة الصدق والإصلاح لفرع `release/v2.4.1-rc1` المتفرع من `3fafdc019` (`v2.4.1`). تفاصيل الإثبات لكل خطوة موثقة في [`rc1_execution_ledger.md`](rc1_execution_ledger.md).

| ID | الحالة | الملفات المعدلة | أوامر الإثبات | النتيجة | سبب الرفض/التأجيل إن وجد |
|---|---|---|---|---|---|
| `M0-A` | `DONE` | `scripts/run_local_substitute_checks.py` | `ast.parse` + اختبار sandbox لـ`vcp_` عبر `verify_no_active_secrets` | ✅ | — |
| `M1-A` | `DONE` | `engine/capability_registry.py` | `rg` لـ`arc_flash` + `pytest -q tests/test_regression_fixes.py` (30/30) + `tests/test_arc_flash_honesty_gate.py` (3/3) | ✅ | — (غير موجود نموذج `sales_status` في `CapabilityDefinition`؛ أُعلن الأثر على `PILOT` و`test_capability_flag_registry_alignment.py` في الدفتر) |
| `M1-B` | `DONE` | `api/studies.py`, `api/services/export_generator.py`, `tests/test_release_package_gates.py` | فحص `rg` لعبارة الدقة القديمة (0 نتائج) + `pytest -q tests/test_release_package_gates.py` (6/6) | ✅ | — |
| `M1-C` | `REJECTED` | *(لا يوجد)* | فحص وجود `agents/arc_flash_labels.py` (مفقود) + `rg` للاستدعاءات (0 في مسارات API/التقارير) | ❌ (مرفوض وفق البروتوكول) | المسار المحدد غير موجود؛ الملف الفعلي `fault_analysis/arc_flash_labels.py` خارج قائمة المسارات المسموحة |
| `M1-D` | `DONE` | `tests/test_arc_flash_honesty_gate.py` | `pytest -q tests/test_arc_flash_honesty_gate.py` (3/3) + تصفية `arc or flash` عبر 3 ملفات (5/5) | ✅ | — |
| `M2-A` | `DONE` | `docs/validation/load_flow_validation.md`, `docs/validation/short_circuit_validation.md`, `docs/validation/arc_flash_validation.md` | فحص ادعاء الاعتماد في `docs/validation/` (0) + التحقق من بقاء الأرقام المقاسة | ✅ | — (تُركت الملفات التاريخية خارج القائمة المسموحة التزامًا بالقاعدتين 3 و8) |
| `M2-B` | `DONE` | `docs/VALIDATION_REPORT.md` | التحقق النصي من استبدال السطر وإثبات `3 numerical` (مرة واحدة) | ✅ | — |
| `M2-C` | `DONE` | `.github/workflows/anti-greenwash.yml` | `yaml.safe_load` + `scripts/ci_anti_greenwash_guard.py` (0 مخالفات) + فحص `git grep` (exit 1 / 0 خارج الاستثناء التاريخي) | ✅ | — |
| `M3-A` | `REJECTED` | *(لا يوجد)* | `rg` أثبت وجود نفس الرقم في 4 سطور بـ`README.md` وأكثر من 10 ملفات في `docs/` + `AGENTS.md` | ❌ (مرفوض وفق البروتوكول) | يتعارض مع شرط عدم لمس جمل أخرى، ويتطلب لمس `docs/` و`README.hf.md` خارج القائمة المسموحة بينما `CANONICAL_AGENT_KEYS` في السجل عددها 27 فعليًا |
| `M3-B` | `DONE` | `hf-space/README.md` | التحقق من زوال 24 وتطابق 25 مع `AGENT_COUNT == 25` | ✅ | — |
| `M3-C` | `DEFERRED` | *(لم يُنشأ)* | — | ⏸️ | يعتمد على حسم `M3-A`؛ إنشاؤه حاليًا بصياغة صارمة سيفشل على `README.md` ولا يجوز تخفيف الـassertion |
| `M4-A` | `DONE` | `tests/test_abac.py` | `pytest -q tests/test_abac.py` (35/35 متضمنًا `test_viewer_cannot_execute_study`) | ✅ | — |
| `M4-B` | `DEFERRED` | `scripts/verify_first_user_ga.py` | `--help` + `py_compile` + `ruff` ✅؛ تشغيل محلي حي على خادم `uvicorn` نجح `12.1`–`12.6` وفشل بـ403 عند `12.7` | ⏸️ | خطوة `POST /api/v1/export/{project_id}/pdf` أعادت `HTTP 403 Missing required permission: export:create` للمهندس المدعو بسبب غياب ربط `UserRole`/`role_permissions` في `api/rbac.py` و`api/auth.py` (خارج المسارات المسموحة) |
| `M5-A` | `DONE` | `uv.lock` | `uv lock` + `git diff --stat uv.lock` (`1 insertion, 1 deletion`) | ✅ | — |
| `M5-B` | `DONE` | `scripts/run_local_substitute_checks.py` | `py_compile` + `ruff check` + فحص `verify_no_placeholder_sha_in_docs` على `docs/` + sandbox | ✅ | — |

---

## المخاطر المكتشفة أثناء التنفيذ
1. **تعطل مسار تصدير PDF للمهندس المدعو (`M4-B` خطوة 12.7):** الحسابات المسجلة عبر دعوة `engineer` تملك `User.role = "engineer"` لكنها لا تحصل على صفوف `UserRole`/`role_permissions` لمنح `export:create`، مما يسبب رفض `POST /api/v1/export/{project_id}/pdf` بـ`HTTP 403` في بيئة نظيفة ما لم يمنحها المسؤول يدويًا عبر نقاط RBAC.
2. **تعارض اختبار `tests/test_capability_flag_registry_alignment.py` بعد `M1-A`:** اختبار `test_production_eligible_stable_for_core_caps` ما زال يُدرج `arc_flash` ضمن قدرات `core` المفترض أنها `is_production_eligible() == True` (إلى جانب فشل `test_flag_gated_caps_are_disabled_by_default` القائم مسبقًا على `motor_starting` ذات `enabled=True`)، كما أن `services/execution_orchestrator.py:1954-1996` يفرض تصريح `PilotEntitlementStore` وأدوارًا محددة (`admin`/`lead_engineer`/`pilot_tester`) على قدرات `PILOT`.
3. **مرجع الوكلاء القديم (24) المتبقي خارج النطاق:** ما زال الرقم القديم موجودًا في `README.hf.md:206` ووثيقة المراجعة التاريخية `docs/directives/EXECUTION_REPORT.md` (أولاهما خارج المسارات المسموحة لـ`M3-B`).
4. **أعطال GitHub Actions للـrunner في `anti-greenwash.yml`:** التشغيل رقم `46266589370` على `3fafdc019` فشل في 4 ثوانٍ بـ`steps: []` قبل بدء تنفيذ الخطوات، رغم أن `scripts/ci_anti_greenwash_guard.py` ينجح محليًا (`0` مخالفات) — ما يشير لمشكلة بنية runner/دقائق GitHub Actions لا بد من فحصها في إعدادات المستودع.
5. **تعديل متزامن سابق لـHF Space محفوظ في Stash (خارج `release/v2.4.1-rc1`):** عمل محلي سابق على فرع `main` يعالج غياب مسارات الصوت والتشخيص ومفتاح إيقاف CUA في `hf-space/app.py` و`Dockerfile` و`api/health.py` (تم اختباره بـ`3 passed` في `tests/test_hf_space_stage5_parity.py`) محفوظ بأمان في `git stash` (`pre-rc1-hf-space-parity-verified`) ولم يُدمج هنا التزامًا بحصر `release/v2.4.1-rc1` في قائمة المسارات المسموحة فقط.

---

## ما يحتاج قرار المالك
1. **تدوير جميع التوكنات والمفاتيح المكشوفة فورًا** (توكنات Hugging Face للإنتاج والستيجم، GitHub PAT، توكن Vercel ببادئة `vcp_`، وأي مفاتيح خدمات خارجية أو بيئة تشترك في السياق) ومراجعة سجلات الاستخدام وتنظيف تاريخ Git إن وُجد أي أثر وفق خطة `P0-A` (القسم 6).
2. **البند المؤجل `M3-A` / `M3-C`:** اعتماد قرار توحيد التوثيق — هل يظل `README.md` يفرق بين `25` وكيلًا بالكتالوج العام و`27` مفتاحًا معياريًا في `agents/registry.py` (مع توثيق هذا الفارق في اختبار `M3-C`)، أم يُسمح بتعديل جميع مراجع `27` في `README.md` و`README.hf.md` و`docs/`؟
3. **البند المؤجل `M4-B` (ربط RBAC عند الدعوة/التسجيل):** السماح بفتح `api/rbac.py` / `api/auth.py` لربط `export:create` أو تهيئة أدوار `engineer` الافتراضية ثم إعادة تشغيل `verify_first_user_ga.py --golden-journey`.
4. **متابعة `M1-A`:** تحديث `tests/test_capability_flag_registry_alignment.py` وإقرار سياسة وصول `PilotEntitlementStore` لـ`arc_flash`، وتقييم `fault_analysis/arc_flash_labels.py` إذا رُغب بتقييد وحدة الملصقات بـfeature flag.
5. **إعدادات GitHub & مراجعة الـPR:** مراجعة ودمج `release/v2.4.1-rc1` عبر PR نحو `main` وتفعيل Branch Protection، ثم فتح PR منفصل لعمل تزامن `hf-space/app.py` المحفوظ في `git stash` ونشره على Staging/Production.
