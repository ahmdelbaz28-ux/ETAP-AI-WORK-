# Go Readiness Evidence Log (`docs/security/go-evidence-log.md`)

> **سياسة الأمان (Section 0 Rule 1):** يُحظر طباعة أو تخزين أي قيمة سر كاملة. تُعرَّف جميع المفاتيح بالتسمية وآخر 4 أحرف فقط (`…last4`) وفق مخرجات التحقق القرائي الحية في هذه الجلسة.

---

## 0. تحديث السياق الحي (Context Refresh — 2026-12-06T08:40–08:46Z / 10:40–10:46 EET)

- **أمر التحقق:** `git fetch origin --prune; git rev-parse origin/main; git rev-parse HEAD`
  - `origin/main` = `cfa7a64f96997d374fe7b091f316b843754dd24e`
  - `fix/launch-readiness-p0` (`HEAD` / [PR #780](https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/pull/780)) = `55cab10cb0865d08a2ae5097f3ce0380a2f08088` (`OPEN / MERGEABLE`)
- **فحوص PR #780 الحية (70 فحصاً مسجلاً عبر `gh pr view 780`):**
  - `SUCCESS`: **59** (بما فيها [`CI`](https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/actions/runs/47622868806) 10/10، [`Quality Gates`](https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/actions/runs/47622868906) 3/3، [`SonarCloud PR Analysis`](https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/actions/runs/47622868813) / `SonarCloud Code Analysis` = `SUCCESS`، `Docker Build & Validation` Summary = `SUCCESS`، `Docker Drift Check` = `SUCCESS`، `Meta CI` = `SUCCESS`، `Meta-Guard` = `SUCCESS`، `Custom Secret Patterns` = `SUCCESS`).
  - `FAILURE`: **8** (`Secret Scan / gitleaks` [`47622868809`](https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/actions/runs/47622868809)، و4 وظائف `Integration Tests` [`47622868768`](https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/actions/runs/47622868768)، و`E2E - Python Unit Tests`، و`Require PE sign-off or standard citation` [`47622868810`](https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/actions/runs/47622868810)، و`Daytona sandbox review` [`47622868769`](https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/actions/runs/47622868769)).
  - `SKIPPED`: **1** (`CodeRabbit`)؛ `None`: **2**.
- **متغيرات البيئة النشطة في بيئة العمل (`os.environ` names only):** `ANTHROPIC_AUTH_TOKEN`, `ANTIGRAVITY_CSRF_TOKEN`, `GEMINI_API_KEY`, `GH_TOKEN` (`…5WTU`), `GITHUB_TOKEN` (`…5WTU`), `HF_TOKEN` (`…gHBW`), `SONAR_TOKEN` (`…0d0a`). (`PROD_DATABASE_URL`, `VERCEL_TOKEN`, `UPTIMEROBOT_API_KEY`, `STAGING_HF_TOKEN` غير مضبوطة محلياً).
- **فحص النشر الحي عبر `GET`:**
  - Staging (`https://bazahmedux-ahmedetap.hf.space/version`): `HTTP 200` — `commit_sha=4c2b7962327b3cb3024f25efddbc77e487b505ed`, `environment=staging`, `version=2.4.1` (25 خلف `main`).
  - Production (`https://ahmdelbaz28-ahmedetap-platform.hf.space/version`): `HTTP 200` — `commit_sha=91b5480fdc417d2a4237e1749899732062077418`, `environment=production`, `version=2.4.1` (44 خلف `main` وبلا ترحيل `027`).

---

## S1) التحقق من موت الأسرار — النتيجة: **`FAILED — HALTED GATE`**

- **الأوامر المنفذة (قراءة-فقط في الذاكرة فقط دون أي تخزين أو طباعة للقيم):**
  - مجسات HTTP مجمعة على مفاتيح تاريخ Git و`docs/security/rotation-log.md` والمحادثات + مقارنة نقاط النهاية بمفاتيح اختبارية غير صالحة (`dummy`).
  - **الطوابع الزمنية الموثقة:** `2026-12-06T08:42:07Z` إلى `2026-12-06T08:45:30Z`.

### أ) مفاتيح قديمة/مكشوفة لا تزال حيّة (`LIVE` — خرق مباشر لمعيار نجاح S1)

| المفتاح / المصدر | آخر 4 | نقطة النهاية المختبرة | استجابة الدمي (`dummy`) | استجابة المفتاح | الحالة النهائية |
|---|---|---|---|---|---|
| **UptimeRobot Main Key** (`git:278a5a844:scripts/uptimerobot_check.py:9`) | `…e22a` | `POST https://api.uptimerobot.com/v2/getAccountDetails` | N/A | `200` (`stat=ok`) | **LIVE — BLOCKER (تاريخ Git عام)** |
| **Aliyun MaaS Qwen** (`git:72f836202:providers.json:8` & `78b3de110`) | `…lrTA` | `GET https://dashscope-intl.aliyuncs.com/compatible-mode/v1/models` / `POST ws-3u674uz3r7mph00n.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions` | `401` / `401` | `200` / `400` (عبر المصادقة) | **LIVE — BLOCKER (تاريخ Git عام)** |
| **GitHub PAT** (محادثة سابقة + `ENV:GH_TOKEN` / `GITHUB_TOKEN`) | `…5WTU` | `GET https://api.github.com/user` | `401` | `200` | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |
| **HuggingFace Prod** (محادثة سابقة + `ENV:HF_TOKEN`) | `…gHBW` | `GET https://huggingface.co/api/whoami-v2` | `401` | `200` | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |
| **HuggingFace Staging** (محادثة سابقة) | `…UERK` | `GET https://huggingface.co/api/whoami-v2` | `401` | `200` | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |
| **Vercel vck** (محادثة سابقة) | `…oStG` | `GET https://api.vercel.com/v2/user` | `403` | `200` | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |
| **Supabase PAT** (محادثة سابقة) | `…cc41` | `GET https://api.supabase.com/v1/projects` | `401` | `200` | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |
| **NVIDIA NIM #2** (محادثة سابقة) | `…nWHw` | `GET https://api.nvcf.nvidia.com/v2/nvcf/functions` & `POST https://integrate.api.nvidia.com/v1/chat/completions` (`nvidia/riva-translate-4b-instruct-v2`) | `403` / `403` | `200` / `200` | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |
| **Resend #2** (محادثة سابقة) | `…GUvY` | `GET https://api.resend.com/domains` | `400` | `200` | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |
| **Cloudflare Account/R2 Token** (محادثة سابقة) | `…48a2` | `GET https://api.cloudflare.com/client/v4/accounts/8ea12977423cb0079cf4d227a0195bb1/tokens/verify` | `401` | `200` (`success=True`) | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |
| **Langfuse** (محادثة سابقة) | `…8c62` | `GET https://cloud.langfuse.com/api/public/projects` | `401` | `200` | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |
| **Neo4j Aura** (محادثة سابقة) | `…GjOW` | `POST https://api.neo4j.io/oauth/token` | `401` | `200` | **LIVE — BLOCKER (مكشوف نصياً في المحادثة)** |

### ب) مفاتيح قديمة مُثبت موتها/إبطالها (`DEAD/REVOKED`) + مفتاح جديد عامل

| المفتاح / المصدر | آخر 4 | نقطة النهاية المختبرة | استجابة الدمي | استجابة المفتاح | الحالة |
|---|---|---|---|---|---|
| **GitHub PAT** (`git:f897a118c:scripts/capture_g1_outputs.py:36`) | `…8eSX` | `GET https://api.github.com/user` | `401` | `401` (`Bad credentials`) | **DEAD/REVOKED** |
| **Vercel vcp** (`git:7292f658f:scripts/deploy_staging_vercel.py`) | `…Z4TC` | `GET https://api.vercel.com/v2/user` | `403` | `403` (`invalidToken:true`) | **DEAD/REVOKED** |
| **SonarCloud Old** (`git:a6258e57c:.env.example:497`) | `…6d17` | `GET https://sonarcloud.io/api/authentication/validate` | — | `200` (`valid=False`) | **DEAD/REVOKED** |
| **NVIDIA NIM #1** (`git:0072d492d:agent.md`) | `…2G_F` | `GET https://api.nvcf.nvidia.com/v2/nvcf/functions` & `POST integrate.api.nvidia.com/v1/chat/completions` | `403` / `403` | `403` / `403` | **DEAD/REVOKED** |
| **Modal Research** (`git:72f836202:providers.json`) | `…bLOM` | `GET https://api.us-west-2.modal.direct/v1/models` & `POST .../chat/completions` | `404` / `404` | `404` / `404` | **404 (غير عامل على المسارين)** |
| **Smithery** (`git:78b3de110:DEPLOYMENT_GUIDE.md:65`) | `…df4a` | `GET https://api.smithery.ai/v1/servers`, `/v1/profile`, `/v1/connections` | `404` | `404` *(تنبيه: `registry.smithery.ai/servers` عام `200` حتى للدمي؛ يُنصح بتأكيد الإلغاء من لوحة Smithery)* | **404 على `/v1/*`** |
| **LangWatch** (`git:7f54e530c:.env.example:49`) | `…loTZ` | `GET https://app.langwatch.ai/api/projects` | `401` | `401` | **DEAD/REVOKED** |
| **HuggingFace Old #1** (محادثة سابقة) | `…gYWi` | `GET https://huggingface.co/api/whoami-v2` | `401` | `401` | **DEAD/REVOKED** |
| **Resend Old #1** (محادثة سابقة) | `…AXSB` | `GET https://api.resend.com/domains` | `400` | `400` (`API key is invalid`) | **DEAD/REVOKED** |
| **Cloudflare User Tokens** (محادثة سابقة) | `…02a3`, `…5dcc` | `GET https://api.cloudflare.com/client/v4/user/tokens/verify` | `401` | `401` (`Invalid API Token`) | **DEAD/REVOKED** |
| **SonarCloud New (`ENV:SONAR_TOKEN`)** | `…0d0a` | `GET https://sonarcloud.io/api/authentication/validate` | — | `200` (`valid=True`) | **NEW KEY WORKING** |

---

## S2–S10) الحالة: **`BLOCKED / HALTED BY S1 GATE`**

- عملاً بالقاعدة الإلزامية لبوابة S1 (*"أي استجابة 200/ok من قديم = أوقف كل شيء وأبلغ المالك بالبند دون قيمة، ولا تنفذ S2 إطلاقاً"*):
  - **S2 (`git filter-repo`):** لم يُنفَّذ (`replacements.txt` / `leaks.json` لم تُنشأ).
  - **S3–S10:** متوقفة بالكامل لحين إبطال المفاتيح الـ 12 الحية أعلاه (وخاصة `UptimeRobot …e22a` و`Aliyun …lrTA` الموجودين في تاريخ Git العام، والتوكنات الـ 10 المكشوفة في المحادثة)، وتزويد بيئة العمل بالمتغيرات المدورة (`GH_TOKEN`, `HF_TOKEN`, `STAGING_HF_TOKEN`, `VERCEL_TOKEN`, `PROD_DATABASE_URL`) دون كتابتها في المحادثة.

---

## إعادة التحقق الدوري لبوابة S1 (`2026-12-06T12:40:40Z` – `12:41:56Z` UTC / `14:40` – `14:41` EET)

- **السياق:** أُعيد تشغيل الفحص القرائي المعايَر بالكامل في الذاكرة بعد طلب المتابعة (`كمل من حيث توقفت تماما`) للتأكد من عدم بقاء أي مفتاح حي قبل فتح بوابة S2 (`19` مفتاحاً في المسبار الموحد + فحص NVIDIA النموذج الحي / Vercel / Cloudflare / Resend).
- **نتائج إعادة الفحص (لا يزال 10+ مفاتيح حيّة كما هي دون إبطال):**
  - **`UptimeRobot_hist` (`git:278a5a844:scripts/uptimerobot_check.py:9`, `…e22a`)**: `POST https://api.uptimerobot.com/v2/getAccountDetails` → **`HTTP 200 (stat=ok)`** (**لا يزال حيّاً**).
  - **`Aliyun_hist` (`git:72f836202:providers.json:8`, `…lrTA`)**: `POST https://ws-3u674uz3r7mph00n.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1/chat/completions` → **`HTTP 400 (dummy=401)`** (**لا يزال مقبول المصادقة**).
  - **`GitHub_PAT_chat` / `ENV:GH_TOKEN` (`…5WTU`)**: `GET https://api.github.com/user` → **`HTTP 200`** (**لا يزال حيّاً**).
  - **`HF_Token_chat` (`Prod …gHBW` / `ENV:HF_TOKEN` & `Staging …UERK`)**: `GET https://huggingface.co/api/whoami-v2` → **`HTTP 200`** (**كلاهما لا يزال حيّاً**).
  - **`Vercel_vck_chat` (`…oStG`)**: `GET https://api.vercel.com/v2/user` → **`HTTP 200`** (**لا يزال حيّاً**).
  - **`Supabase_chat` (`…cc41`)**: `GET https://api.supabase.com/v1/projects` → **`HTTP 200`** (**لا يزال حيّاً**).
  - **`NVIDIA_chat` (`…nWHw`)**: `POST integrate.api.nvidia.com/v1/chat/completions` (`nvidia/riva-translate-4b-instruct-v2`) → **`HTTP 200 (dummy=403)`** (**لا يزال حيّاً**؛ بينما **`NVIDIA_hist …2G_F`** أعطى **`HTTP 403`** مطابقاً للدمي = **DEAD/REVOKED**).
  - **`Langfuse_chat` (`…8c62`)**: `GET https://cloud.langfuse.com/api/public/projects` → **`HTTP 200`** (**لا يزال حيّاً**).
  - **`Cloudflare_cfat_chat` (`…48a2`)**: `GET .../accounts/.../tokens/verify` → **`HTTP 200 (success=True)`** (**لا يزال حيّاً**؛ بينما `cfut_…02a3` و`…5dcc` أعطت `401 success=False` = **DEAD/REVOKED**).
- **أدوات العمل:** أُنشئ `s1_probe_keys.py` خارج المستودع (بصفر أسرار مضمنة)، واستُخدم لإصدار المخرجات المعتَّمة، وحُذف نهائياً مع مخلفات `gitleaks-*.json` المؤقتة في `scratch/`.
- **القرار:** **يستمر الإيقاف الصارم عند بوابة S1 (عدم تنفيذ S2–S10)** عملاً بالقاعدة الإلزامية حتى يتم إبطال المفاتيح المذكورة أعلاه وإعادة اختبارها بـ `401/403/404`.

---

## 0) قرار المالك الملزم — Owner-Deferred Rotation (`ODR`) (2026-12-06)

بتاريخ 2026-12-06، قرر مالك المشروع (حسابات GitHub: `ahmdelbaz28-ux` / `ahmdelbaz28`) ما يلي ويتحمل مسؤوليته الكاملة:

1. **تأجيل تدوير/إبطال جميع المفاتيح الحية المكتشفة في فحص S1 (12 مفتاحاً + Smithery غير محسوم) إلى نهاية المشروع — قرار Owner-Deferred Rotation (ODR).** قاعدة S1 الحاجبة `"100% من القديمة تعيد 401/403/404 — أي 200/ok يوقف كل شيء"` معلَّقة بموجب هذا القرار، ويحل محلها سجل ODR مفتوح في `docs/security/go-evidence-log.md` لا يُغلق إلا بعد تأكيد المالك التدوير وإعادة فحص الحيوية.
2. **إلغاء شرط `"تحديث GH_TOKEN/HF_TOKEN/STAGING_HF_TOKEN/VERCEL_TOKEN/PROD_DATABASE_URL وأسرار CI قبل S2"` — تابع بجميع التوكنات الحالية كما هي دون تدوير.**
3. **تفويض كتابي لهذا التشغيل فقط:** (أ) إعادة كتابة تاريخ Git بـ `git filter-repo` ثم `push --force` على كل refs المستودع بما فيه فرع PR #780؛ (ب) دمج PR #780 في `main`؛ (ج) النشر على Staging ثم الإنتاج مع تطبيق ترحيل `027` وسكربتات RBAC على الإنتاج بعد نجاح نسخة احتياطية موثقة بـ `scripts/backup_rbac_tables.py`؛ (د) تشغيل اختبار الحمل بالعتبة الحالية دون تعديل.
4. **الاستثناءات الوحيدة المسموح التوقف عندها:** خطر فقدان بيانات في الإنتاج، أو فشل ترحيل `027` على Staging، أو اكتشاف تسرب سر جديد أثناء العمل — وحدها توقف التنفيذ مع تقرير بالدليل. أي فشل آخر: أصلح الجذر وأعد المحاولة ولا تقف.

### سجل ODR المفتوح (المفاتيح الحية المؤجلة التدوير — الخدمة + آخر 4 أحرف فقط)

| الخدمة | اللاحقة | موقع التسرب | الحالة |
|---|---|---|---|
| UptimeRobot | `…e22a` | تاريخ Git: `278a5a844:scripts/uptimerobot_check.py:9` | `OPEN_ODR` (`HTTP 200 stat=ok`) |
| Aliyun MaaS (`sk-ws-`) | `…lrTA` | تاريخ Git: `72f836202:providers.json:8` (`78b3de110`) | `OPEN_ODR` (`HTTP 400 vs dummy=401`) |
| GitHub PAT | `…5WTU` | المحادثة + ENV (`GH_TOKEN`/`GITHUB_TOKEN`) | `OPEN_ODR` (`HTTP 200`) |
| HuggingFace Prod | `…gHBW` | المحادثة + ENV (`HF_TOKEN`) | `OPEN_ODR` (`HTTP 200`) |
| HuggingFace Staging | `…UERK` | المحادثة | `OPEN_ODR` (`HTTP 200`) |
| Vercel | `…oStG` | المحادثة | `OPEN_ODR` (`HTTP 200`) |
| Supabase | `…cc41` | المحادثة | `OPEN_ODR` (`HTTP 200`) |
| NVIDIA NIM #2 | `…nWHw` | المحادثة | `OPEN_ODR` (`HTTP 200 vs dummy=403`) |
| Langfuse | `…8c62` | المحادثة | `OPEN_ODR` (`HTTP 200`) |
| Cloudflare | `…48a2` | المحادثة | `OPEN_ODR` (`HTTP 200 success=True`) |
| Resend | `…GUvY` | المحادثة (سجل الجلسة `08:42Z`) | `OPEN_ODR` (`HTTP 200`) |
| Neo4j | `…GjOW` | المحادثة (سجل الجلسة `08:42Z`) | `OPEN_ODR` (`HTTP 200`) |
| Smithery | `…df4a` | تاريخ Git: `78b3de110:DEPLOYMENT_GUIDE.md:65` | `OPEN_ODR_UNVERIFIED` (يؤكد المالك الإبطال من اللوحة) |




---

## S2 — Git History Rewrite (`git filter-repo`), `.gitleaksignore` Shrinkage, and Suffix Audit (2026-12-06T14:35:00Z)

- **Workspace artifacts lifecycle (Rule 1):** Created temporary workspace outside repository (`C:\Users\EWS-01\Desktop\etap-clean-work\` containing `replacements.txt` (`17` rules), `leaks.json`, `post_rewritten_*.json`, `rewritten_fingerprints.json`, `candidate.gitleaksignore`, `pr780.patch`, bare mirrors `etap-clean.git` & `etap-rewritten.git`, and generator scripts), used them to execute and verify `git filter-repo`, permanently deleted `C:\Users\EWS-01\Desktop\etap-clean-work\` (`Test-Path == False`), and cleared Recycle Bin.
- **Rewritten Commit References (`origin`, `309/309` refs synced, `0` mismatches):**
  - `main`: `cfa7a64f96997d374fe7b091f316b843754dd24e` → `1ac1b1a5a7e3b1a9aae89258d3d5cee7cc1219e5`
  - `fix/launch-readiness-p0` (PR #780): `692f1d8a2c160a05ebcaa2ef516014044474d2df` → `8ad4f89cc8c2febf1f3e888d63d44892fac67210`
  - Command executed (redacted): `git --git-dir=<mirror> push --force --atomic origin 'refs/heads/*:refs/heads/*' 'refs/tags/*:refs/tags/*'` (`35` branches, `274` tags, `exit 0`).
  - PR #780 remained `OPEN`, `MERGEABLE`, `baseRefOid=1ac1b1a5a7e3b1a9aae89258d3d5cee7cc1219e5`, `headRefOid=8ad4f89cc8c2febf1f3e888d63d44892fac67210`.
- **Verification Metrics:**
  - `19-pattern` non-placeholder blob scan across rewritten mirror (`77,643` objects, `5,858` commits): **`0` hits**.
  - `.gitleaksignore`: reduced from `777` entries → **`670` entries** (audited placeholders, `DUMMYTOKENFORSANITIZATIONTEST`, `CHANGE_ME`, `test-scada-api-key-12345`, RFC 6455 test nonce, and generated `sonar_issues.json`/`sonar_report.json` lines only; zero live secrets; `<= 800` ratchet).
  - `gitleaks.exe detect --source=. --config=.gitleaks.toml --gitleaks-ignore-path=.gitleaksignore --log-opts=HEAD --redact --exit-code=1`: **`3595` commits scanned, `no leaks found`, `exit 0`**.
  - `gitleaks.exe detect --source=. --config=.gitleaks.toml --gitleaks-ignore-path=.gitleaksignore --log-opts="--remotes=origin --tags" --redact --exit-code=1`: **`4344` commits scanned (`1.05 GB`), `no leaks found`, `exit 0`**. *(Note: unmerged local-only worktree branch `feature/cad-bim-foundation` (`7957f53ff`) and local `refs/stash` (`dc910f96c`) do not exist on `origin` and were left untouched locally).*
  - `python scripts/security_scan.py`: `1040` eligible files scanned, `exit 0`.
  - `python scripts/ci_anti_greenwash_guard.py`: `0` violations, `exit 0`.
  - `uv run python scripts/check_workflows_meta.py`: `53` workflows valid (`Gitleaksignore ratchet (R-3)` ceiling `800` enforced), `exit 0`.

### S2.7 Scrubbed Value Suffix Mapping Table (`…last4` ↔ Action / ODR)

| Scrubbed Suffix | Length | Replacement | Matched Path(s) | Status / Cross-Reference |
|---|---|---|---|---|
| `…lrTA` | 114 | `REMOVED` | `.github/SECURITY.md`, `providers.json` | Scrubbed from git history; active key deferred in **`ODR-02`** |
| `…8eSX` | 93 | `REMOVED` | `scripts/capture_g1_outputs.py`, `tests/test_ci_check_evaluator.py` | Historical GitHub PAT scrubbed (current active PAT `…5WTU` in `ODR-03`) |
| `…2G_F` | 70 | `REMOVED` | `agent.md`, `tests/test_mastra_providers.ts`, `tests/test_temp_vercel.py` | Historical NVIDIA key scrubbed (current active NVIDIA #2 `…nWHw` in `ODR-08`) |
| `…Z4TC` | 60 | `REMOVED` | `scripts/deploy_staging_vercel.py` | Historical Vercel token scrubbed (current active Vercel `…oStG` in `ODR-06`) |
| `…Eekg` | 57 | `REMOVED` | `tests/test_memory_service.py`, `tests/test_mastra_providers.ts`, `tests/test_temp_vercel.py` | Historical Modal key scrubbed from working tree & git history (inactive) |
| `…bLOM` | 57 | `REMOVED` | `providers.json` | Historical Modal key scrubbed from git history (inactive) |
| `…loTZ` | 54 | `sk-lw-REPLACE_ME` | `.env.example`, `.gitleaks-baseline.json` | Historical LangWatch key scrubbed from git history |
| `…5dcc` | 53 | `REMOVED` | `scripts/deploy_staging_worker.py` | Historical Cloudflare token scrubbed (current active CF `…48a2` in `ODR-10`) |
| `…9c8d` | 43 | `REMOVED` | `docs/release/audit_closure_rev12.md` | Historical HF token scrubbed (current active HF tokens `…gHBW`, `…UERK` in `ODR-04`/`ODR-05`) |
| `…b1KI` | 43 | `REMOVED` | `scripts/e2e_test.py`, `worklog.md` | Historical Cloudflare/API key scrubbed from git history |
| `…6d17` | 40 | `REMOVED` | `.env.example`, `docs/generated/SONARCLOUD_REPORT.md`, `docs/security/rotation-log.md`, `search/search_index.json` | Historical SonarCloud token scrubbed (rotated prior; current CI uses rotated token) |
| `…gYWi` | 37 | `REMOVED` | `tests/test_ci_check_evaluator.py` | Historical HF token scrubbed from git history |
| `…AXSB` | 36 | `REMOVED` | `tests/test_new_features.py` | Historical Resend key scrubbed (current active Resend `…GUvY` in `ODR-11`) |
| `…df4a` | 36 | `REMOVED` | `.env.example`, `DEPLOYMENT_GUIDE.md` | Scrubbed from git history; tracked unverified in **`ODR-13`** |
| `…e22a` | 33 | `REMOVED` | `docs/security/rotation-log.md`, `scripts/uptimerobot_check.py`, `search/search_index.json`, `security/rotation-log/index.html` | Scrubbed from git history; tracked LIVE in **`ODR-01`** |
| `…b0e6` | 33 | `REMOVED` | `docs/security/rotation-log.md` | Rotated historical UptimeRobot key scrubbed from git history |
| `…i789` | 21 | `REMOVED` | `agent.md`, `fireai/core/tests/test_security_logging.py`, `tests/test_security_logging_v2.py` | Test-fixture API key literal scrubbed from git history |
