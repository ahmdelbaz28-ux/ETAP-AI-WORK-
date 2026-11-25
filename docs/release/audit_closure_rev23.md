# التقرير التنفيذي المعتمد — الجولة 17: تصحيح النسب وتجهيز مرحلة المالك (`rev23`)

**التاريخ:** 2026-11-25
**المرجع الأساسي (`main` مجمد):** `75eab0a12152f3aea69d4ef0272b49eccce14e70`

---

## 1. تصحيح الإسناد والنسب (يغلق F-16.3 وخطأ `rev22`)

1. **`NoRedirectHandler` في `api/email_webhooks.py`:** وظيفة سابقة الوجود منذ `main @ 75eab0a12` ولم تُنفَّذ في الجولة 16؛ ما أُضيف في الجولة 16 هو اختبار التحقق الخاص بحجب التحويل إلى `169.254.169.254` (`test_webhook_redirect_to_metadata_is_blocked`) وتثبيت `follow_redirects=False` في `etap_integration/etap_rest.py`.
2. **تصحيح حالة `F-16.1` (`IdempotencyStore` في `api/agent_executor.py`):**
   - **قبل التصحيح (الجولة 16):** كان `_PLAN_IDEMPOTENCY_STORE` معرَّفاً على مستوى الوحدة دون استدعاء `get_or_record` داخل `submit_plan`.
   - **بعد التصحيح (الجولة 17 / T-A1):** تم ربط `_PLAN_IDEMPOTENCY_STORE.get_or_record(...)` فعلياً داخل `submit_plan` مع إرجاع `deduplicated=True` عند تكرار نفس المفتاح والـ payload، و`HTTP 409` عند تعارض الـ payload، مع اختبارات تحقق خضراء.
3. **تصحيح حالة `F-16.2` (`TruthMaintenanceTracker` في `cad_bim/revit/bim_sync_service.py`):**
   - **قبل التصحيح (الجولة 16):** كان `tracker` متغيراً محلياً فقط دون استدعاء `check_mutation`.
   - **بعد التصحيح (الجولة 17 / T-A2):** تم إنشاء `_TRUTH_TRACKERS: dict[str, TruthMaintenanceTracker]` على مستوى الوحدة واستدعاء `check_mutation(study_data)` عند إعادة بناء نفس `study_run_id`، مع خفض الختم إلى `STAMP_INCOMPLETE` وإضافة `REQUIRES_RECOMPUTATION` إلى `data_gaps`.
4. **تحصين بوابة الموافقة (`F-16.4.1` و`F-16.4.2` / T-A3):**
   - إضافة `consumed_at` إلى `ApprovalRecord` (استهلاك لمرة واحدة بعد نجاح الـ dispatch داخل قفل، ورفض التكرار بـ `APPROVAL_ALREADY_USED`).
   - اشتقاق `source_kind` خادمياً في `/desktop/dispatch-command` وتجاهل تزوير العميل.
   - توثيق حد `_DESKTOP_APPROVALS` (in-memory أحادي العملية — يتطلب مخزناً مشتركاً في التشغيل متعدد الـ workers).
5. **تنظيف مخلفات التدقيق:** تم حذف `%TEMP%\etap-audit-snap` وملفات السجلات المؤقتة (`Test-Path` = `False`).

---

## 2. سطر الحكم المحدّث

```text
ROUND 17 (REV23) — [main FROZEN @ 75eab0a12; F-16.1/F-16.2/F-16.3/F-16.4 CLOSED; N2-UNBLOCKED-PENDING-OWNER (fake-success eliminated, contract enforced, truth wired, consume-once approval); N1-CLEANED; N4-GREEN; O-10/O-2/O-11/O-12 OWNER-BLOCKED; Windows QA TC-01..TC-06 unverified until Windows QA].
```
