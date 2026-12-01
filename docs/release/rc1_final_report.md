# تقرير إتمام الإصدار — AhmedETAP v2.4.1 (RC1 Final) — 2026-11-30

- **الوضع التشغيلي:** وكيل إتمام الإصدار (Release Completion Operator)
- **SHA النهائي:** `91b5480fdc417d2a4237e1749899732062077418` (docs) على `main`
- **DEPLOY_SHA (Staging + Production):** `91b5480fdc417d2a4237e1749899732062077418`
- **المرجع التفصيلي:** [`docs/release/rc1_execution_ledger.md`](rc1_execution_ledger.md)

---

## ملخص البوابات (G0 → G7) — الحالة النهائية

| البوابة | الحالة | الدليل الموثق |
|---|---|---|
| `G0` التحقق الأساسي (DoD) | ✅ `PASS` | 129 passed على `main@a3b4ea2a2` (2026-11-30T12:45:55Z) |
| `G1` Meta-Guard / EXC-015-CM | ⚠️ `EXC-015-CM` | `runner_id=0` — قيد بنية تحتية؛ جميع الضوابط الخمسة التعويضية مستوفاة |
| `G2` فحص الأسرار / تدوير التوكنات | ⚠️ `OWNER_DEFERRED` | المالك يتولى التدوير بعد الإطلاق |
| `G3` دمج PR #774 + #775 + #776 | ✅ `DONE` | `main@a3b4ea2a2` — جميع PRs مدموجة `[EXC-015-CONDITIONAL-MERGE]` |
| `G4` نشر Staging + الرحلة الذهبية 12/12 | ✅ `PASS` | 12/12 (2026-11-30T12:54:04Z) — `[12.7]` PDF 3055 bytes + `[12.8]` refresh 200 OK |
| `G5` ترقية الإنتاج | ✅ `PASS` | Prod @ `91b5480fd`, tree parity `80a7cfad8` == `80a7cfad8` |
| `G6` حماية `main` | 📋 `OWNER_PRO_PATH` | GitHub Pro upgrade — موثق في `EXC-014` |
| `G7` التوثيق النهائي | ✅ `COMPLETE` | هذا الملف + `rc1_execution_ledger.md` |

---

## الإصلاح الجوهري — PR #776

**المشكلة:** `HTTP 503` حتمي على `POST /api/v1/auth/refresh` مباشرةً بعد `POST /api/v1/export/{id}/pdf`.

**السبب الجذري:**
`api/export.py` كان يعيد `StreamingResponse(io.BytesIO(...))` داخل مكدس `BaseHTTPMiddleware` في `hf-space/app.py`، مما أجهض `get_db()` teardown عبر anyio task-group boundaries → تلوّث pool connection → `RuntimeWarning: coroutine 'Connection._cancel' was never awaited` → checkout التالي لقاعدة البيانات (`_is_token_blacklisted`) → `503`.

**الحل:**
- `api/export.py`: `_finalize_export_response()` helper يستخدم `Response` عادية (لا `StreamingResponse`)
- `hf-space/app.py`: جميع `BaseHTTPMiddleware` → Pure ASGI classes
- `api/auth.py`: تمرير `session=db` عبر `_is_token_blacklisted` و`_blacklist_token`

**الإثبات:** الرحلة الذهبية `[12.7]` + `[12.8]` على Staging `bazahmedux/AHMEDETAP@91b5480fd` — نجاح كامل.

---

## سلسلة الأدلة الكاملة

| الخطوة | الناتج |
|---|---|
| `ruff check . --config ruff.toml` على `main@a3b4ea2a2` | `All checks passed!` ✅ |
| `uv lock --check` | `exit 0` ✅ |
| `ci_anti_greenwash_guard.py` | `0 violations` ✅ |
| `git grep` (forbidden claims) | `GREP_EXIT=1` ✅ |
| `ALL_SUBSTITUTE_GUARDS_OK` | ✅ |
| pytest (11 suites) على `main@a3b4ea2a2` | **129 passed in 234.04s** ✅ |
| Staging `/health` | `200`, `v2.4.1`, `agents=25` ✅ |
| Staging `/readyz` | `200`, `schema=026_add_kill_switch_state` ✅ |
| Golden Journey 12/12 | **ALL PASSED** ✅ — `[12.7]` 3055 bytes + `[12.8]` 200 OK |
| Production push | `[SUCCESS]` ✅ |
| Tree Parity Prod == Staging | `80a7cfad8 == 80a7cfad8` ✅ |

---

## خطوات المالك بعد الإصدار وتحديث تدقيق الأعلام (2026-12-01)

1. **تدوير التوكنات** (HF Prod + HF Staging + GitHub PAT) على اللوحات — `قرار-4`
2. **ترقية GitHub Pro** لتفعيل Branch Protection على `main` — `EXC-014`
3. **إكمال بوابة Feature Flags على Production وحسم حواجز التصدير (راجع [`flags_audit_report.md`](flags_audit_report.md) و[`rc1_execution_ledger.md`](rc1_execution_ledger.md)):**
   - **تم إثباته على Staging (2026-12-01):** جرد الـ`42` علمًا + اختبار التراجع بلا redeploy لـ`data_export` (`403`/`200`) و`earth_grid` (`403`/`200`) وتفعيل `chat_history_prune` (`12 ON / 30 OFF`, `/readyz=200`).
   - **حاجز Production:** `POST /api/v1/auth/login` على الإنتاج أعاد **`401 Invalid credentials`** مع غياب `ENGINEERING_SERVICE_API_KEY` محليًا — يلزم ضبط بيانات اعتماد Production عبر متغيرات البيئة الآمنة لسحب الحالة الحية وترقية `earth_grid` و`chat_history_prune` وحسم `data_export`.
   - **حاجز ملف PDF > 10KB لدراسات المستخدمين:** `POST /api/v1/studies/re-run` يعيد `500` على PostgreSQL (`MAX() FOR UPDATE` في `api/services/study_execution_service.py:48`) بينما `/studies/run` لا يكتب إلى `StudyResult`، و`ieee-14bus-feeder` ينتج `6,275 bytes` (`< 10KB`) — يتطلب PR إصلاح كود منفصل قبل فتح `data_export` كـGA كامل إن لزم تصدير مشاريع المستخدمين >10KB.
