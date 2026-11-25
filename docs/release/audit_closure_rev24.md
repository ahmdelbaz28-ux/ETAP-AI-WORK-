# التقرير التنفيذي المعتمد — الجولة 18: إغلاق F-17.1–F-17.5 وتجهيز O-11 (`rev24`)

**التاريخ:** 2026-11-25
**المرجع الأساسي (`main` مجمد):** `75eab0a12152f3aea69d4ef0272b49eccce14e70`

---

## 1. حالة اكتشافات الجولة 17 (`F-17.1`–`F-17.6`)

| المعرّف | الوصف | الحالة | الدليل |
|---|---|---|---|
| **F-17.1 (T-A1)** | تخصيص `IdempotencyStore` بالمستخدم + ربط `execute_plan` بـ `PLAN_USER_MISMATCH` | **CLOSED** | `api/agent_executor.py` + `tests/test_gate_n1_security.py` |
| **F-17.2 (T-A3)** | قفل مصنع `IdempotencyStore` لكل مفتاح (double-checked locking) | **CLOSED** | `engine/resilience.py` + اختبار التزامن في `tests/test_gate_n1_security.py` |
| **F-17.3 (T-A2)** | استهلاك `ApprovalRecord` ذرياً في قسم حرج واحد + تحرير الحجز عند فشل الإرسال | **CLOSED (بحدود موثقة)** | `api/cad_bim_routes.py` + اختبار التزامن في `tests/test_command_registry_contract.py` *(محدود أحادي العملية — يتطلب مخزناً مشتركاً عند التوسع)* |
| **F-17.4 (T-A5)** | بوابة `/bim/sync-payload/{study_run_id}` تفشل مُقفلةً بـ `409 STALE_STUDY_REQUIRES_RECOMPUTATION` ما لم يُمرر `acknowledge_stale=true` | **CLOSED** | `api/cad_bim_routes.py` + `tests/test_cad_bim_honesty_and_sld.py` |
| **F-17.5 (T-A4)** | إغلاق `WssGateway.dispatch_command` على `not has_valid_approval` (رفض `approval_id="fake"`) | **CLOSED** | `cad_bim/transport/wss_gateway.py` + `tests/test_cad_bim_transport.py` |
| **F-17.6 (T-B2)** | تصحيح سطر الحكم (`main FROZEN`) وتعليق `pyproject.toml` (`>=3.12`) | **CLOSED** | `docs/release/audit_closure_rev24.md` + `pyproject.toml:316` |

---

## 2. خريطة الملكية المحدّثة

- **`AGENT-SCOPE = 0`** (صفر بنود مفتوحة مملوكة للوكيل بعد الجولة 18).
- **`OWNER-BLOCKED`:**
  - `O-2`: تفعيل استراتيجية CI (Option 1 / Option 2 عبر `.github/workflows/ci-sharded.yml`).
  - `O-10`: إبطال وتوقيع PAT المنتهي بـ `8eSX` (`docs/security/pat_revocation_checklist.md`).
  - `O-11`: تنفيذ الدمج السباعي في `docs/release/merge_runbook_v2.3.6.2.md` والوسم والنشر.
  - `O-12`: اعتماد التموضع التسويقي `pilot-أولاً`.
  - `Windows-QA`: تنفيذ `TC-01..TC-06` في `docs/cad_bim/windows_physical_qa_checklist.md` (`unverified until Windows QA`).

---

## 3. سطر الحكم

```text
ROUND 18 (REV24) — main FROZEN @75eab0a12; F-17.1..F-17.5 CLOSED; AGENT-SCOPE=0; O-2/O-10/O-11/O-12 OWNER-BLOCKED; TC-01..TC-06 unverified until Windows QA
```
