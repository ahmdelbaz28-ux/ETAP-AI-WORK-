# تقرير إتمام الإصدار (`rc1.2` Operator Report) — 2026-11-30 — `273231d1d`

- **الوضع التشغيلي:** وكيل إتمام الإصدار (بلا لمس الكود — `docs-only`)
- **الناتج الرسمي (القاعدة 4 والقسم و/3):** **قائمة الحواجز المتبقية** (`G0` أخضر بالكامل؛ `G1`→`G6` محجوبة خارجيًا — لا يُعلن `12/12`).
- **المرجع التفصيلي للأدلة المؤرخة:** [`docs/release/rc1_execution_ledger.md`](rc1_execution_ledger.md).

---

## ملخص البوابات (G0 → G7)

| البوابة | الحالة | الخلاصة المثبتة بالأمر |
|---|---|---|
| `G0` التحقق الأساسي على `273231d1d` | ✅ `PASS` | `95 passed in 360.12s (0:06:00)` + `ruff` (`All checks passed!`) + `uv lock --check` (`exit 0`) + `git grep` (`exit 1`) + حراس `run_local_substitute_checks.py` (`ALL_SUBSTITUTE_GUARDS_OK`) |
| `G1` بوابة CI / `Meta-Guard` (`EXC-015`) | ❌ `BLOCKED` | `46385491766` و`46384673747` فاشلة بـ`runner_id=0, steps=[]`؛ `wsl-runner-01`/`02` `offline` |
| `G2` تدوير التوكنات وتطهير التاريخ (`P0.2`) | ❌ `BLOCKED` | `$GH_TOKEN` ما زال يعيد `HTTP 200`؛ متغيرات التدوير والاعتماد و`OWNER_APPROVE_HISTORY_REWRITE` بحالة `UNSET`؛ `git-filter-repo` غير مثبتة |
| `G3` دمج PR #774 وPR #775 | ❌ `BLOCKED` | محظور بالقاعدة 3 وترتيب `G1 -> G2 -> G3` |
| `G4` نشر الستيجم + `--golden-journey` | ❌ `BLOCKED` | `DEPLOY_SHA` على الستيجم عند `3fafdc019` (ما قبل RC1) وREADME المنشور عند `24` و`$ADMIN_EMAIL`/`$ADMIN_PASSWORD` `UNSET` |
| `G5` ترقية الإنتاج | ❌ `BLOCKED` | الإنتاج عند `DEPLOY_SHA = 90dbae137...` (`/health = 2.3.6.2`، `/readyz = 025_add_cad_bim_artifacts`، README المنشور `24`) ومقيد بنجاح `G4` |
| `G6` حماية `main` (`EXC-014`) | ❌ `BLOCKED` | API الحماية والـrulesets تعيد `HTTP 403` لكون المستودع خاصًا |
| `G7` إشارة `12/12` وخطة المراقبة | ⏸️ `HOLD` | مؤجلة لحين اخضرار `G1`→`G6` |

---

## قائمة الحواجز المتبقية (وفق بروتوكول التصعيد في القسم ز)

- **`[BOUNDER]` G1 — `Meta-Guard` / `EXC-015` (استعادة CI)** | **`[EVIDENCE]`** `gh run list --workflow anti-greenwash.yml` (runs `46385491766`, `46384673747`, `46351615098`, `46351606085` كلها `conclusion=failure`) و`gh api .../actions/runners` (`wsl-runner-01` و`wsl-runner-02` بحالة `offline`) | **`[DIAGNOSIS]`** فشل تخصيص GitHub-hosted runners (`runner_id=0, steps=[]`) لاستنفاد الحصة/الاعتماد، وتعطل الـself-hosted runners المحلية خارج نطاق الوكيل | **`[OPTIONS]`** (1) شحن/تفعيل حصة GitHub Actions على الحساب، أو (2) تشغيل `wsl-runner-01`/`02` على المضيف مع مواءمة الـworkflow لاحقًا إذا لزم | **`[IMPACT]`** يمنع مرور `Meta-Guard` على `release/v2.4.1-rc1` ويوقف `G3` (الدمج) و`G4` و`G5` بالكامل | **`[NEXT]`** تفعيل الحصة أو الـrunners من لوحة GitHub/المضيف ثم إعادة تشغيل `anti-greenwash.yml` على `release/v2.4.1-rc1`.
- **`[BOUNDER]` G2 — `P0.2` / `P0-B` (تدوير التوكنات وتطهير التاريخ)** | **`[EVIDENCE]`** متغيرات `GH_TOKEN_NEW`, `HF_TOKEN_PROD_NEW`, `HF_TOKEN_STAGING_NEW`, `VERCEL_TOKEN_NEW`, `HF_OLD_REVOKED`, `GH_OLD_TOKEN`, `VERCEL_OLD`, `OWNER_APPROVE_HISTORY_REWRITE` كلها `UNSET`؛ فحص `https://api.github.com/user` بالتوكن الحالي يعيد `HTTP 200`؛ `git-filter-repo` غير مثبتة | **`[DIAGNOSIS]`** التوكنات المكشوفة لم تُدوّر بعد في لوحات المزودين (بدليل `HTTP 200` للـPAT الحالي)، ولم يضبط المالك متغيرات الاختبار ولا إذن تطهير التاريخ | **`[OPTIONS]`** (1) تدوير كل التوكنات الأربعة من لوحات HF/GitHub/Vercel وضبط المتغيرات محليًا مع `OWNER_APPROVE_HISTORY_REWRITE=yes` وتثبيت `git-filter-repo` (أو تفويض تثبيتها)، أو (2) توثيق استثناء مخاطرة صريح من المالك قبل أي دمج أو فتح مستودع | **`[IMPACT]`** يمنع التحقق `401`/`200` وتطهير تاريخ `git`، ويمنع دمج PR #774/#775 أو تحويل المستودع إلى `public` بأمان | **`[NEXT]`** دوّر التوكنات الأربعة واضبط متغيرات عقد البيئة (القسم ج) مع `OWNER_APPROVE_HISTORY_REWRITE=yes`.
- **`[BOUNDER]` G4 / G3 — نشر الستيجم والرحلة الذهبية** | **`[EVIDENCE]`** بروب الستيجم الحية `DEPLOY_SHA = 3fafdc0197eb5a115fe61eae01f7f7ad2c9a9d81` (قاعدة RC1)، `/readyz = 026_add_kill_switch_state`، README المنشور يحمل `24`، و`$ADMIN_EMAIL`/`$ADMIN_PASSWORD` `UNSET` | **`[DIAGNOSIS]`** إصلاحات `rc1` و`rc1.2` (بما فيها `M4-B` و`M3-B`) ما زالت في PR #774 ولم تصل إلى `main` ولا إلى نشر الستيجم؛ كما تفتقد البيئة بيانات دخول المالك للرحلة الذهبية | **`[OPTIONS]`** (1) إتمام `G1` و`G2` ثم دمج PR #774 و#775 وإعادة بناء/نشر الستيجم من `main` وضبط `$ADMIN_EMAIL`/`$ADMIN_PASSWORD`، أو (2) في حال تعذر `export:create` بعد النشر وتوفر `OWNER_PREAPPROVED_M4B=yes` تنفيذ الملحق `(ب)` المعزول | **`[IMPACT]`** يحجب التحقق الحي للرحلة الذهبية `12/12` ويمنع ترقية الإنتاج `G5` | **`[NEXT]`** بعد `G1`+`G2` ودمج PR #774/#775، انشر الستيجم من `main` وزوّد `$ADMIN_EMAIL` و`$ADMIN_PASSWORD`.
- **`[BOUNDER]` G5 — ترقية الإنتاج** | **`[EVIDENCE]`** بروب الإنتاج `DEPLOY_SHA = 90dbae137877a58af5d629f40fa26a2568834d59`، `/health = 2.3.6.2`، `/readyz = 025_add_cad_bim_artifacts`، README المنشور يحمل `24` | **`[DIAGNOSIS]`** الإنتاج على نسخة أقدم من `main@3fafdc019` ويسبق ترحيل قاعدة البيانات `026` ومقيد بالقاعدة 5 حتى ينجح `G4` كاملًا | **`[OPTIONS]`** (1) تنفيذ مايجريشن `026` ثم نشر الإنتاج من `main` فقط بعد اجتياز `G4`، أو (2) الإبقاء على `2.3.6.2` (نقطة الرجوع الموثقة) لحين جهوزية `G4` | **`[IMPACT]`** يمنع إطلاق `v2.4.1` والمزايا الأمنية الجديدة للمستخدمين | **`[NEXT]`** إتمام `G1`→`G4` أولًا ثم تطبيق المايجريشن `026` ونشر الإنتاج من `main`.
- **`[BOUNDER]` G6 — حماية فرع `main` (`EXC-014`)** | **`[EVIDENCE]`** `gh api .../branches/main/protection` و`gh api .../rulesets` أعادا `HTTP 403` (`Upgrade to GitHub Pro or make this repository public`) | **`[DIAGNOSIS]`** المستودع خاص على خطة مجانية تمنع تفعيل Branch Protection وRulesets تقنيًا | **`[OPTIONS]`** (1) ترقية المستودع إلى GitHub Pro، أو (2) تحويله إلى `public` **فقط بعد** إتمام `G2` (تدوير + تطهير التاريخ)، أو (3) توثيق الالتزام بـ`CI-discipline` + مراجعة PR بشرط إجباري عبر خطاطيف محلية | **`[IMPACT]`** يترك فرع `main` بدون قفل API على GitHub ما لم يُختر أحد البدائل | **`[NEXT]`** حسم الخيار المعتمد من المالك وتطبيقه بعد `G1`+`G2`.
