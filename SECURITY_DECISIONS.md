# SECURITY_DECISIONS.md

## قرار: تأجيل ترقية Zod v4 (CVE-2023-54404)

**التاريخ**: 2026-11-26  
**الحالة**: مقبول مؤقتاً مع خطة مراجعة

### السياق
- الثغرة: `CVE-2023-54404` (High) في `zod < 4.6.6`
- الإصدار الحالي: `zod@3.25.76` عبر `@mastra/core` و `zod-to-json-schema@3.25.2`
- الترقية إلى `zod@^4.6.7` تتطلب breaking changes في:
  - `@mastra/core` (dependency upstream)
  - `zod-to-json-schema` (v4 يحتاج توافق)
  - كود المشروع الداخلي المعتمد على تعريفات Zod schemas الحالية

### تقييم المخاطر
- **الاستغلال**: لا يوجد مسار استغلال معروف في تدفق الإنتاج الحالي (التحقق الخادمي في الباكند يعتمد على Pydantic v2 strict validation، بينما يقتصر Zod على طبقة الواجهة والوكلاء).
- **التأثير**: متوسط — محصور في طبقة التحقق من المخططات في TypeScript/UI، مع وجود حواجز التحقق الصارمة في FastAPI/Pydantic v2 بالخلفية.
- **الترقية**: محجوبة حالياً بسبب قيد الاعتمادية في `@mastra/core`.

### القرار
**البقاء على `zod@3.25.76` مؤقتاً** مع الالتزام بالضوابط التالية:
1. مراقبة إصدارات `@mastra/core` و`zod-to-json-schema` الداعمة لـ Zod v4.
2. تنفيذ خطة الترقية فور توفر `@mastra/core` المتوافق رسمياً مع Zod v4.
3. إجراء اختبار شامل لجميع مخططات التحقق (Vitest + TypeScript typecheck + Playwright) عند تنفيذ الترقية.

### خطة المراجعة
- **مراجعة ربع سنوية**: يناير / أبريل / يوليو / أكتوبر 2027
- **معيار الإغلاق والترقية**: دعم `@mastra/core` الرسمي لـ Zod v4 واجتياز كافة اختبارات الواجهة والوكلاء بنسبة 100%
- **المسؤول**: Tech Lead / Security Owner

---

## قرار: الضوابط التعويضية لحماية الفرع الرئيسي (Branch Protection Compensation — W-12)

### السياق
- يعتمد المستودع حاليًا على خطة GitHub المجانية على فرع `main`، مما يعني عدم تفعيل قواعد فرض المراجعة الإلزامية (`required pull request reviews` / `enforce_admins`) عبر إعدادات GitHub Enterprise/Team المدفوعة بشكل مستمر.

### الضوابط التعويضية المعتمدة إلزاميًا
1. **بوابات التحقق المحلية والآلية (Meta-CI & Anti-Greenwash)**: تشغيل `scripts/check_workflows_meta.py` و`scripts/ci_anti_greenwash_guard.py` و`scripts/security_scan.py` و`scripts/check_env_docs.py` قبل الدفع.
2. **بوابة الإصدار الحاكمة (`Release Gate` — `.github/workflows/release-gate.yml`)**: منع أي ترقية أو نشر إنتاجي ما لم تجتز جميع مسارات CI الأساسية الستة (`CI` و`Secret Scan` و`npm Audit` و`Security Scans` و`Docker Build & Validation` و`UI Quality & Security`) نفس معرّف الالتزام (SHA) بالنجاح.
3. **جرد التدقيق الأسبوعي للدفع المباشر**: تشغيل `python scripts/weekly_direct_push_report.py --days 7` أسبوعيًا لتوثيق أي التزامات فردية غير مدمجة عبر Pull Request، ومراجعة سجلها في تقارير الإصدار.

### خطة المراجعة
- مراجعة أسبوعية لتقرير `weekly_direct_push_report.py` وتفعيل GitHub Branch Protection الكاملة فور الترقية أو الانتقال إلى مستودع مؤسسي داعم.
