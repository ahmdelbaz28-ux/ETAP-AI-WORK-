# حزمة الانتقال لقاعدة بيانات الإنتاج والجاهزية التشغيلية (Production Database Cutover Package)

- **وثيقة المشروع:** منصة AhmedETAP للذكاء الهندسي وتحليل شبكات القوى الكهربائية
- **البيئة المستهدفة للإنتاج (Production Target):** Supabase PostgreSQL (`kuqwgxzkscqqftcrcuqe`)
- **بيئة الاختبار المعزولة (Staging Target):** Supabase PostgreSQL (`guunodspzhcxpmdwwyjv`)
- **حالة التنفيذ الحالية (Execution Authorization Status):** **REHEARSAL & PREFLIGHT ONLY — MIGRATION TO PRODUCTION IS STRICTLY UNAUTHORIZED WITHOUT EXPLICIT OWNER SIGN-OFF**
- **آخر مراجعة معتمدة (Target Schema Head):** `016_snapshot_components` (Alembic Chain 001 → 016)

---

## 1. الحدود الأمنية ومبدأ الفصل التام (Non-Negotiable Isolation Boundary)

1. **حظر التنفيذ التلقائي على الإنتاج:** يمنع منعاً باتاً تنفيذ أي هجرة برمجية (Migration) أو كتابة أي بيانات على مشروع الإنتاج `kuqwgxzkscqqftcrcuqe` خلال هذه المرحلة.
2. **العزل التام عن بيئة Staging:** يمنع استخدام بيانات الاعتماد أو مفاتيح Staging في بيئة الإنتاج، ويمنع خلط المراجع البرمجية بين البيئتين.
3. **حظر SQLite التام في الإنتاج:** تفشل المنصة وتتوقف فوراً (`Fail-Closed`) إذا تم ضبط خيار SQLite أو تم تفعيل `ALLOW_SQLITE_IN_PROD`.
4. **فاحص ما قبل التنفيذ (Preflight Guard):** تم تضمين سكريبت الحماية `scripts/production_cutover_preflight.py` والذي يرفض قطعياً تشغيل أوامر الإنتاج إذا كان الهدف هو بيئة Staging أو قاعدة بيانات غير معروفة الهوية.

---

## 2. سلسلة هجرات قاعدة البيانات وتسلسل الاعتماديات (Alembic Migration Chain 001 → 016)

تم فحص ومطابقة سلسلة الهجرات الـ 16 بالكامل والتأكد من ترتيب الاعتماديات الهندسية:

| # | اسم الملف (File Stem) | معرف المراجعة (Revision ID) | المراجعة السابقة (Down Revision) | الوظيفة الهندسية وجداول الأمان |
|---|---|---|---|---|
| 1 | `001_initial_schema.py` | `001` | `None` | الجداول الأساسية: المستخدمين، الدراسات، المشاريع، ونتائج التحليل |
| 2 | `002_add_indexes_and_constraints.py` | `002` | `001` | فهارس الأداء على مفاتيح المشاريع ومحددات وقت التشغيل |
| 3 | `003_add_mfa_credentials.py` | `003` | `002` | بيانات التوثيق الثنائي (MFA/TOTP) وتأمين الجلسات الحساسة |
| 4 | `004_add_study_results_composite_index.py` | `004` | `003` | فهرس مركب للاستعلام السريع عن نتائج الدراسات حسب المشروع والمستخدم |
| 5 | `005_add_study_jobs.py` | `005` | `004` | جدول مهام التشغيل غير المتزامن (Async Jobs) وسجلات الحالة |
| 6 | `006_add_scada_gis_email.py` | `006_scada_gis_email` | `005` | تكاملات نظم التحكم SCADA، الطبقات الجغرافية GIS، وإشعارات البريد |
| 7 | `007_fix_study_results_and_orm_tables.py` | `007_fix_study_results_orm` | `006_scada_gis_email` | ضبط تكامل ORM وحقول التخزين لنتائج الدراسات الهندسية |
| 8 | `008_add_tenant_id_and_rls.py` | `008_add_tenant_id_and_rls` | `007_fix_study_results_orm` | عزل المستأجرين (Tenant Isolation) وسياسات أمان مستوى الصف (RLS) |
| 9 | `009_add_pending_actions_and_idempotency_keys.py` | `009_pending_actions_idem` | `008_add_tenant_id_and_rls` | الحركات المعلقة (Maker-Checker Dual Control) ومفاتيح منع التكرار (Idempotency) |
| 10 | `010_add_results_store.py` | `010_add_results_store` | `009_pending_actions_idem` | مستودع النتائج طويل الأمد المشفر للتقارير والبيانات الهندسية |
| 11 | `011_add_hardening_tables.py` | `011_add_hardening_tables` | `010_add_results_store` | جداول تحصين الأمان، حظر العناوين IP، وسجلات التدقيق المالي والهندسي |
| 12 | `012_add_study_version_unique_constraint.py` | `012_study_version_unique` | `011_add_hardening_tables` | قيود التفرد لإصدارات الدراسات لمنع التعديل المتوازي غير المتسق |
| 13 | `013_add_totp_secret_to_users.py` | `013_add_totp_secret_to_users` | `012_study_version_unique` | تشفير وتخزين أسرار TOTP لمهندسي النظام |
| 14 | `014_fix_notifications_schema.py` | `014_fix_notifications_schema` | `013_add_totp_secret_to_users` | ضبط بنية نظام الإشعارات والتنبيهات التشغيلية الحية |
| 15 | `015_add_hashes_to_study_versions.py` | `e8b91a2c3d4e` | `014_fix_notifications_schema` | بصمات الإدخال والإخراج (input_hash & output_hash) لضمان عدم التلاعب |
| 16 | `016_add_validation_snapshot_and_components.py` | `016_snapshot_components` | `e8b91a2c3d4e` | لقطة التحقق الهندسي (validation_snapshot) وجدول مكونات الشبكة |

---

## 3. حارس ما قبل التنفيذ (Preflight Guard & Rehearsal Evidence)

تم تطوير واختبار `scripts/production_cutover_preflight.py` والذي يوفر الحماية التالية:

1. **التحقق من الرابط المستهدف:** يرفض أي رابط يشير لـ `guunodspzhcxpmdwwyjv` (Staging) أو SQLite أو خوادم غير معروفة.
2. **التحقق من عدم تلوث البيئة:** يرفض العمل في حال وجود أي متغيرات بيئية تحتوي على بريد أو مراجع بيئة Staging.
3. **فحص سلسلة الهجرات:** يتأكد من سلامة ملفات الهجرة الـ 16 وتسلسل الاعتماديات.
4. **حظر التنفيذ الفعلي:** تم برمجته ليفشل فوراً بكود `UNAUTHORIZED_PRODUCTION_CHANGE` (exit code 1) في حال استدعاء `--execute` دون تصريح رسمي، مما يمنع الحوادث العرضية.

### نتيجة تجربة التحقق (Rehearsal Output):
```text
================================================================================
🛡️  AHMEDETAP PRODUCTION DATABASE CUTOVER PREFLIGHT GUARD
================================================================================
Status: PASS
Verdict: PRODUCTION_CUTOVER_PREFLIGHT_VERIFIED
Target Host: pooler.supabase.com, Ref: kuqw...cuqe, Staging-Isolated: True
Verified Migrations: 16 files (001 -> 016)

✅ PREFLIGHT REHEARSAL SUCCESSFUL.
Production schema dependency chain (001_initial_schema -> 016_snapshot_components) is validated.
Production Supabase target is strictly isolated from Staging (guunodspzhcxpmdwwyjv).
```

---

## 4. خطة النسخ الاحتياطي والاستعادة والرجوع (Backup, Restore & Rollback Criteria)

### 1. النسخ الاحتياطي قبل البدء (Pre-Cutover Backup)
- إنشاء نقطة استعادة يدوية في Supabase Dashboard لمشروع الإنتاج `kuqwgxzkscqqftcrcuqe`.
- تفعيل خاصية Point-In-Time Recovery (PITR) والتحقق من صلاحية سجلات WAL.

### 2. معايير فشل الانتقال والرجوع الفوري (Rollback Triggers)
يتم التراجع فوراً في الحالات التالية:
1. فشل أي هجرة من هجرات Alembic (Non-zero exit code).
2. عدم تطابق بصمات التحقق في نقطة `/readyz` بعد الترقية (`schema_version != 016_snapshot_components`).
3. ارتفاع نسبة أخطاء HTTP 5xx عن 0.5% في الدقائق العشر الأولى بعد الهجرة.
4. انهيار سياسات RLS أو خرق عزل المستأجرين.

### 3. إجراءات الرجوع الفوري (Rollback Steps)
- في حال كان الخطأ في جدول جديد: التراجع عبر `alembic downgrade -1` إلى المراجعة المستقرة السابقة.
- في حال تلف بنية البيانات: تفعيل الاستعادة عبر Supabase PITR إلى الدقيقة التي تسبق بدء الصيانة.

---

## 5. خطوات التنفيذ المعتمدة عند صدور أمر الانتقال (Authorized Execution Protocol)

عند صدور إشعار رسمي معتمد من Platform Core Team / المهندس أحمد الباز، يتم تطبيق البروتوكول التالي نصاً:

```bash
# 1. إعلان نافذة صيانة بيئة الإنتاج وإيقاف استقبال الطلبات الخارجية
# 2. أخذ نسخة احتياطية فورية من قاعدة الإنتاج kuqwgxzkscqqftcrcuqe
# 3. تشغيل الفحص التأهيلي النهائي
python scripts/production_cutover_preflight.py --db-url "$PROD_DATABASE_URL" --rehearse

# 4. تطبيق الهجرات بالترتيب المعتمد
DATABASE_URL="$PROD_DATABASE_URL" alembic upgrade head

# 5. التحقق من سلامة البنية وجاهزية الخدمات
curl -sS https://<production-domain>/readyz | jq .checks.schema_version
# الناتج المتوقع: "016_snapshot_components"

# 6. فتح الحركة تدريجياً لمهندسي التحقق ثم للمستخدمين
```
