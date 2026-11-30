# سجل تنفيذ إتمام الإصدار (`docs/release`) — `release/v2.4.1-rc1`

- **الدور:** وكيل إتمام الإصدار (وضع صارم: بلا لمس الكود — `docs-only`)
- **تاريخ التدقيق التشغيلي:** 2026-11-30
- **الفرع:** `release/v2.4.1-rc1` (مرجع الكود المجمّد المحقق: `273231d1d07f249d43352b3165083421de4d7e37`)
- **PRs المفتوحة (غير مدمجة):**
  - PR #774 (`release/v2.4.1-rc1` → `main`)
  - PR #775 (`fix/hf-space-stage5-parity` → `main` @ `57a57456b`)
- **الحالة الكلية:** **محجوب (`BLOCKED` عند `G1`→`G6`) — لا يُعلن `12/12`**

---

## 1. عقد البيئة (Section ج) المرصود في الجلسة

| المتغير | الحالة المرصودة | الأثر |
|---|---|---|
| `GH_TOKEN_NEW`, `HF_TOKEN_PROD_NEW`, `HF_TOKEN_STAGING_NEW`, `VERCEL_TOKEN_NEW` | `UNSET` (`proc=False`, `HKCU=False`, `HKLM=False`) | تعذر التحقق `200` لتوكنات بعد التدوير |
| `HF_OLD_REVOKED`, `GH_OLD_TOKEN`, `VERCEL_OLD` | `UNSET` (`proc=False`, `HKCU=False`, `HKLM=False`) | تعذر اختبار رفض التوكنات القديمة (`401`) عبرها (اختُبر `$GH_TOKEN` القائم فأعاد `HTTP 200`) |
| `OWNER_APPROVE_HISTORY_REWRITE` | `UNSET` | محظور فتح نافذة تطهير التاريخ `G2` |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | `UNSET` | محظور تشغيل `--golden-journey` الموثّق على الستيجم (`G4`) |
| `OWNER_PREAPPROVED_M4B` | `UNSET` | محظور تنفيذ الملحق `(ب)` إن تعثر `M4-B` حيًا |

---

## 2. جدول بوابات الإطلاق (`G0` → `G7`) والأدلة المؤرخة

| البوابة | الحالة | الدليل المؤرخ (2026-11-30) | السبب والحاجز |
|---|---|---|---|
| `G0` البصمة الأساسية (قراءة فقط على `273231d1d` + رأس `docs-only`) | `PASS` ✅ | حزم DoD السبع (`pytest -q`): **`95 passed in 360.12s (0:06:00)`**؛ `uv.exe lock --check`: `Resolved 298 packages in 4ms` (`exit 0`)؛ `ruff check . --config ruff.toml`: `All checks passed!` (`exit 0`)؛ `scripts/ci_anti_greenwash_guard.py`: `0 greenwashing violations detected` (`exit 0`)؛ بوابة `git grep`: `exit 1`؛ حراس [`scripts/run_local_substitute_checks.py`](../../scripts/run_local_substitute_checks.py) على أرشيف `HEAD`: `ALL_SUBSTITUTE_GUARDS_OK` | الكود والاختبارات والوثائق مطابقة دون أي انحراف |
| `G1` استعادة CI (`EXC-015`) | `BLOCKED` ❌ | `gh run list --workflow anti-greenwash.yml`: التشغيل المسبب `46266589370` (`main@3fafdc019`) والتشغيلات `46384673747` و`46385491766` و`46392766333` (`release/v2.4.1-rc1@241da0693`) كلها `conclusion=failure` (`runner_id=0, steps_count=0`)؛ `gh api .../actions/runners`: `wsl-runner-01` (`id=21`) و`wsl-runner-02` (`id=22`) كلاهما `status=offline` | استعادة حصة GitHub Actions أو تشغيل أحد الـself-hosted runners بيد المالك |
| `G2` التدوير وتطهير التاريخ (`P0.2`/`P0-B`) | `BLOCKED` ❌ | استعلام `https://api.github.com/user` باستخدام `$GH_TOKEN` في البيئة ما زال يعيد **`HTTP 200`** (غير مبطل)؛ متغيرات `HF_OLD_REVOKED`/`GH_OLD_TOKEN`/`VERCEL_OLD`/`GH_TOKEN_NEW`/`HF_TOKEN_PROD_NEW`/`HF_TOKEN_STAGING_NEW`/`VERCEL_TOKEN_NEW`/`OWNER_APPROVE_HISTORY_REWRITE` كلها `UNSET`؛ فحص `git log --all` يظهر `66` التزامًا مطابقة لأنماط أسرار تاريخية (دون طباعة أي قيمة)؛ `git-filter-repo` غير مثبتة (`False`) | يتطلب تدوير المالك في اللوحات وضبط المتغيرات وإذن `OWNER_APPROVE_HISTORY_REWRITE=yes` لتنفيذ التطهير وإنتاج خريطة `old→new hashes` |
| `G3` دمج PR #774 ثم PR #775 | `BLOCKED` ❌ | `gh pr view 774` (18 التزامًا) و`775` (التزام واحد): كلاهما `OPEN` و`MERGEABLE` | ممنوع الدمج التزامًا بالقاعدة 3 وبترتيب `G1 -> G2 -> G3` |
| `G4` نشر الستيجم والرحلة الذهبية | `BLOCKED` ❌ | بروب حي 2026-11-30 على `bazahmedux/AHMEDETAP`: `DEPLOY_SHA = 3fafdc0197eb5a115fe61eae01f7f7ad2c9a9d81` (قاعدة RC1)، `/health = 2.4.1` (`agents=25`)، `/readyz = 026_add_kill_switch_state`، `/api/v1/agents = 25` (`arcflash-agent` بحالة `beta`)، وفي الكود المنشور `fault_analysis/arc_flash_labels.py` (`200`) مقابل `agents/arc_flash_labels.py` (`404`) و`engine/capability_registry.py` L435 عند `LifecycleStatus.PRODUCTION` (`production_supported=True`)، وREADME المنشور يحمل `24`؛ و`$ADMIN_EMAIL`/`$ADMIN_PASSWORD` بحالة `UNSET` | إصلاحات `rc1` (بما فيها `M4-B` و`M3-B` و`PILOT`) لم تُنشر على الستيجم لأنها تنتظر `G3`؛ وتشغيل `--golden-journey` بانتظار النشر بعد الدمج وبيانات دخول المالك |
| `G5` ترقية الإنتاج | `BLOCKED` ❌ | بروب حي 2026-11-30 على `ahmdelbaz28/AhmedETAP-Platform`: `DEPLOY_SHA = 90dbae137877a58af5d629f40fa26a2568834d59`، `/health = 2.3.6.2` (`agents=25`)، `/readyz = 025_add_cad_bim_artifacts`، وREADME المنشور يحمل الرقم القديم `24` | القاعدة 5 تحظر الترقية قبل نجاح `G4` كاملة |
| `G6` حماية `main` (`قرار-5` / `EXC-014`) | `BLOCKED` ❌ | `gh api .../branches/main/protection` و`gh api .../rulesets` كلاهما أعاد **`HTTP 403`**: `"Upgrade to GitHub Pro or make this repository public to enable this feature."` | اختيار المالك: الترقية إلى Pro، أو التحويل إلى `public` بعد إتمام `G2` وتطهير التاريخ، أو اعتماد Ruleset/Protection عبر لوحة GitHub |
| `G7` إشارة `12/12` وخطة المراقبة | `HOLD` ⏸️ | السجل الأولي متاح في [`docs/directives/rc1_execution_ledger.md`](../directives/rc1_execution_ledger.md) وهذا السجل في `docs/release/` | القاعدة 4 تحظر الإعلان قبل اخضرار `G1`→`G6` بالكامل |
