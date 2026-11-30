# سجل تنفيذ إتمام الإصدار (`docs/release`) — `release/v2.4.1-rc1`

- **الدور:** وكيل إتمام الإصدار (وضع صارم: بلا لمس الكود — `docs-only`)
- **تاريخ التدقيق التشغيلي:** 2026-11-30
- **الفرع:** `release/v2.4.1-rc1` (مرجع الكود المجمّد المحقق: `273231d1d07f249d43352b3165083421de4d7e37`)
- **PRs المفتوحة (غير مدمجة):**
  - PR #774 (`release/v2.4.1-rc1` → `main`)
  - PR #775 (`fix/hf-space-stage5-parity` → `main` @ `57a57456b`)
- **تصاريح المالك المسجلة (2026-11-30):**
  - **`قرار-1` (`EXC-015-CM`):** تشغيل `wsl-runner-01`/`02` جارٍ؛ إعادة تشغيل `anti-greenwash.yml` حتى مرتين بعد تأكيد المالك، وإن استمر `runner_id=0/steps=0` يُصرَّح بدمج `#774` ثم `#775` حصريًا بالضوابط التعويضية الخمسة (`[EXC-015-CONDITIONAL-MERGE]`، أدلة محلية كاملة على الـSHA المطهّر الجديد، تحديث `CI_GATE_EXCEPTIONS.md` عند التفعيل، إعادة `Meta-Guard` على `main`، وتعويض الإنتاج بـ12/12 + DoD على `main`) دون أي تعديل دائم للقاعدة 3 أو ملفات الـworkflow.
  - **`قرار-2` (`Vercel` — مُغلق ذاتيًا / خارج النطاق):** نشر Vercel خارج نطاق إكمال `RC1` (`ui-dist` يُخدم من داخل الـSpace الحي `HTTP 200`)؛ وتوكن Vercel المرفوض بـ`HTTP 403` (`invalidToken: true`) ملغى فعليًا، مما يُغلق بند P0 الخاص به ذاتيًا.
  - **`قرار-3` (`ADMIN_EMAIL` / `ADMIN_PASSWORD`):** تمر عبر متغيرات البيئة فقط (`proc`/`HKCU`)، وبانعدامها يتوقف `--golden-journey` فورًا (fail-fast) دون طباعة أي قيمة.
  - **`قرار-4` (`G2.2ب` — ترتيب ملزم):** رفض قاطع لـ«الدمج الآن والتدوير في النهاية» لأن الدمج أولًا ينقل توكنات حية إلى تاريخ `main` المحمي ويحوّل التطهير إلى `force-push` على `main`. الترتيب الملزم: **تدوير (`401`/`200`) ← تطهير `git-filter-repo` على الفرعين غير المدموجين (`OWNER_APPROVE_HISTORY_REWRITE=yes` ممنوح بهذا القرار) ← دمج نظيف**.
- **الحالة الكلية:** **محجوب مؤقتًا بانتظار إتمام المالك لخطوة 0 (التدوير) وتشغيل الـrunners وضبط `ADMIN_EMAIL`/`ADMIN_PASSWORD`**

---

## 1. عقد البيئة (Section ج) المرصود في الجلسة (`12:41 +02:00`)

| المتغير | الحالة المرصودة | الأثر |
|---|---|---|
| `GH_TOKEN_NEW`, `HF_TOKEN_PROD_NEW`, `HF_TOKEN_STAGING_NEW` | `UNSET` (`proc=False`, `HKCU=False`, `HKLM=False`) | بانتظار إتمام تدوير المالك في اللوحات لإثبات `HTTP 200` للـ3 توكنات الجديدة |
| `VERCEL_TOKEN_NEW` / `VERCEL_OLD` | `CLOSED` (`Vercel HTTP 403 invalidToken: true`) | خارج نطاق `RC1` وبند P0 لـVercel مُغلق ذاتيًا وفق `قرار-2` |
| التوكنات القديمة الثلاثة (`HF` الإنتاج، `HF` الستيجم، `GitHub`) | ما زالت تعيد `HTTP 200` | بانتظار تدوير المالك حتى تصبح **`HTTP 401`** قبل فتح نافذة التطهير وفق `قرار-4` |
| `OWNER_APPROVE_HISTORY_REWRITE` | `APPROVED` (ممنوح في مستند قرار المالك 2026-11-30) | جاهز للتنفيذ فور تحقق `401`/`200` في خطوة 0 وتوفر `git-filter-repo` |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | `UNSET` (`proc=False`, `HKCU=False`, `HKLM=False`) | يفشل `--golden-journey` فورًا (fail-fast) ما لم يُضبطا قبل `G4` وفق `قرار-3` |
| `OWNER_PREAPPROVED_M4B` | `UNSET` | محظور تنفيذ الملحق `(ب)` إن تعثر `M4-B` حيًا (علما أن إصلاح `M4-B` مدموج أصلًا داخل `PR #774`) |

---

## 2. جدول بوابات الإطلاق (`G0` → `G7`) والأدلة المؤرخة

| البوابة | الحالة | الدليل المؤرخ (2026-11-30) | السبب والحاجز |
|---|---|---|---|
| `G0` البصمة الأساسية (قراءة فقط على `273231d1d` + رأس `docs-only`) | `PASS` ✅ | حزم DoD السبع (`pytest -q`): **`95 passed in 360.12s (0:06:00)`**؛ `uv.exe lock --check`: `Resolved 298 packages in 4ms` (`exit 0`)؛ `ruff check . --config ruff.toml`: `All checks passed!` (`exit 0`)؛ `scripts/ci_anti_greenwash_guard.py`: `0 greenwashing violations detected` (`exit 0`)؛ بوابة `git grep`: `exit 1`؛ حراس [`scripts/run_local_substitute_checks.py`](../../scripts/run_local_substitute_checks.py) على أرشيف `HEAD`: `ALL_SUBSTITUTE_GUARDS_OK` | الكود والاختبارات والوثائق مطابقة دون أي انحراف |
| `G1` استعادة CI (`EXC-015` / تفعيل `EXC-015-CM`) | `CONDITIONAL_ACTIVE` ⚠️ | محاولتا إعادة التشغيل بعد تأكيد المالك (`46404278890` و`46404360664` على `e0c169bbd`) انتهتا بـ`conclusion=failure` (`runner_id=0, steps_count=0`) مع بقاء `wsl-runner-01`/`02` بحالة `offline`؛ وبموجب `قرار-1 (ج)` فُعِّل التصريح الشرطي `EXC-015-CM` بالضوابط التعويضية الخمسة ومسجل في [`CI_GATE_EXCEPTIONS.md`](../../CI_GATE_EXCEPTIONS.md#L42) (ينتهي تلقائيًا فور أخضر `Meta-Guard` على `main`) | دمج `#774` و`#775` محصور بوسم `[EXC-015-CONDITIONAL-MERGE]` مع إعادة تشغيل `Meta-Guard` على `main` وإلزام `G5` بالتعويض الكامل |
| `G2` نظافة الفروع وتدقيق التاريخ (`P0.2`) | `FORENSIC_VERIFIED` ⚠️ | بروب فروع الإطلاق أثبت `RC1_BRANCH_REGEX_COMMITS: []` (`main..release/v2.4.1-rc1`) و`PR775_BRANCH_REGEX_COMMITS: []` (`main..fix/hf-space-stage5-parity`) و`0` مطابقات حية على قمم `origin/main` و`HEAD` و`origin/fix/hf-space-stage5-parity`؛ أما الالتزامات الأربعة التاريخية الأقدم داخل `origin/main` (`6cd73b281`, `f897a118c`, `8e8c1ed47`, `906be4904`) فهي مثبّتة مرجعيًا في `docs/release/audit_closure_rev*.md` وإعادة كتابتها تكسر `verify_closure_report_sha_references`؛ والمالك وجّه (`12:57 +02:00`) بالمضي للنهاية مع تحمله تدوير التوكنات لاحقًا | PR #774 و#775 نظيفان من أي توكن، والمالك يتولى التدوير من لوحاته دون إيقاف الإطلاق |
| `G3` دمج PR #774 ثم PR #775 (`EXC-015-CM`) | `READY_TO_MERGE` ⏳ | جاري استيفاء الضوابط التعويضية على SHA الرأس النهائي قبل تنفيذ الدمج بالوسم `[EXC-015-CONDITIONAL-MERGE]` | متاح للدمج فور إثبات `G0` على الالتزام النهائي قبل الدمج مباشرة |
| `G4` نشر الستيجم والرحلة الذهبية | `BLOCKED` ❌ | بروب حي 2026-11-30 على `bazahmedux/AHMEDETAP`: `DEPLOY_SHA = 3fafdc0197eb5a115fe61eae01f7f7ad2c9a9d81` (قاعدة RC1)، `/health = 2.4.1` (`agents=25`)، `/readyz = 026_add_kill_switch_state`، `/api/v1/agents = 25` (`arcflash-agent` بحالة `beta`)، وفي الكود المنشور `fault_analysis/arc_flash_labels.py` (`200`) مقابل `agents/arc_flash_labels.py` (`404`) و`engine/capability_registry.py` L435 عند `LifecycleStatus.PRODUCTION` (`production_supported=True`)، وREADME المنشور يحمل `24`؛ و`$ADMIN_EMAIL`/`$ADMIN_PASSWORD` بحالة `UNSET` | إصلاحات `rc1` (بما فيها `M4-B` و`M3-B` و`PILOT`) لم تُنشر على الستيجم لأنها تنتظر `G3`؛ وتشغيل `--golden-journey` بانتظار النشر بعد الدمج وبيانات دخول المالك |
| `G5` ترقية الإنتاج | `BLOCKED` ❌ | بروب حي 2026-11-30 على `ahmdelbaz28/AhmedETAP-Platform`: `DEPLOY_SHA = 90dbae137877a58af5d629f40fa26a2568834d59`، `/health = 2.3.6.2` (`agents=25`)، `/readyz = 025_add_cad_bim_artifacts`، وREADME المنشور يحمل الرقم القديم `24` | القاعدة 5 تحظر الترقية قبل نجاح `G4` كاملة |
| `G6` حماية `main` (`قرار-5` / `EXC-014`) | `BLOCKED` ❌ | `gh api .../branches/main/protection` و`gh api .../rulesets` كلاهما أعاد **`HTTP 403`**: `"Upgrade to GitHub Pro or make this repository public to enable this feature."` | اختيار المالك: الترقية إلى Pro، أو التحويل إلى `public` بعد إتمام `G2` وتطهير التاريخ، أو اعتماد Ruleset/Protection عبر لوحة GitHub |
| `G7` إشارة `12/12` وخطة المراقبة | `HOLD` ⏸️ | السجل الأولي متاح في [`docs/directives/rc1_execution_ledger.md`](../directives/rc1_execution_ledger.md) وهذا السجل في `docs/release/` | القاعدة 4 تحظر الإعلان قبل اخضرار `G1`→`G6` بالكامل |
