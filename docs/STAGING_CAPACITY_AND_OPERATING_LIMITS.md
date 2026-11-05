# AhmedETAP Staging — Capacity & Operating Limits

**Document Version:** 2.1.0  
**Effective Date:** 2026-11-05  
**Active Release SHA:** `4482f8bbbbd8eed9c66e84e4b9aed55e5e1ae923`  
**Target Environment:** Staging (`bazahmedux/AHMEDETAP`)  
**Classification:** Engineering Specification & Release Governance  
**Maintainer:** Platform Infrastructure & SRE Team  

---

## 1. Executive Summary & Operational Scope

This document specifies the exact capacity boundaries, worker pool limits, queue semantics, and execution timeout budgets for the AhmedETAP Staging Environment (`bazahmedux/AHMEDETAP`). 

The staging deployment is sized and calibrated strictly for **Controlled Limited-Beta Acceptance**. It is purposefully deployed on a single-replica, CPU-constrained container (`cpu-basic`) to enforce fail-closed engineering gates, verify resource bounds under realistic constraints, and validate that the application behaves deterministically without unmanaged resource exhaustion.

> [!IMPORTANT]
> **Limited-Beta Scale Boundary:** This staging release is rated for **1 to 8 concurrent active engineering calculations**. It does NOT claim multi-region high availability or 100+ concurrent simulation capacity on a single node. High-scale enterprise operation requires horizontal container autoscaling and distributed queue offloading.

---

## 2. Infrastructure Deployment Topology

| Component | Provider / Platform | Tier / Configuration | Host / Identifier |
| :--- | :--- | :--- | :--- |
| **Backend Numerical Runtime** | Hugging Face Spaces | `cpu-basic` (2 vCPU, 16 GB RAM) | `bazahmedux/AHMEDETAP`<br>`https://bazahmedux-ahmedetap.hf.space`<br>Pinned SHA: `4482f8bbbbd8eed9c66e84e4b9aed55e5e1ae923` |
| **Edge Ingress Proxy** | Cloudflare Workers | Standard Worker Proxy | `ahmedetap-staging-proxy`<br>`https://ahmedetap-staging-proxy.ahmedetap.workers.dev`<br>Worker Build SHA: `4482f8bbbbd8eed9c66e84e4b9aed55e5e1ae923`<br>Strict Upstream: `bazahmedux-ahmedetap.hf.space` |
| **Web Application UI** | Vercel | Production Staging Alias | Project: `prj_XHvIpATc0SF11QBeCNPatRe5t8Af`<br>`https://etap-ai-work-staging.vercel.app`<br>Target Proxy: `https://ahmedetap-staging-proxy.ahmedetap.workers.dev` |
| **Authoritative Relational Store** | Supabase PostgreSQL | Staging Database Instance | Project Ref: `guunodspzhcxpmdwwyjv`<br>Schema Revision: `019_hash_invitation_tokens`<br>Migration Head: `019_hash_invitation_tokens` |
| **LLM Inference Engine** | NVIDIA NIM / OpenAI | Secure API Streaming Gateway | Endpoint: `/api/v1/chat/stream` |

---

## 3. Concurrency Limits & Queue Dynamics

AhmedETAP employs an in-process, bounded semaphore concurrency model to prevent thread pool starvation, numerical thrashing, and out-of-memory container crashes.

### 3.1 Worker Concurrency Bound
- **Configuration Parameter:** `MAX_CONCURRENT_STUDIES`
- **Default / Active Value:** `8`
- **Implementation:** `_STUDY_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_STUDIES)` (`api/shared_handlers.py`)
- **Scope:** Controls the maximum simultaneous numerical study calculations across all study types (Load Flow, Short Circuit, Arc Flash, Protection Coordination, etc.).

### 3.2 Bounded Queue Wait Timeout
- **Configuration Parameter:** `STUDY_QUEUE_TIMEOUT`
- **Default / Active Value:** `10.0` seconds
- **Behavior:** When all 8 calculation slots are actively occupied, incoming study requests queue on `_STUDY_SEMAPHORE.acquire()`.
- **Fail-Closed Rejection:** If slot acquisition exceeds `10.0s`, the request immediately times out and returns:
  - **HTTP Status:** `503 Service Unavailable`
  - **Response Payload:**
    ```json
    {
      "status": "failed",
      "error": "Server is under high calculation load; queue wait timed out. Please retry shortly",
      "_status": 503
    }
    ```

### 3.3 Slot Lifecycle & Anti-Leak Guarantee
- **Cancellation Protection:** When a client aborts or cancels an in-flight HTTP request, the worker slot is **NOT** prematurely released while the underlying computation is still running on the thread pool.
- **Done Callback:** Slot release is strictly bound via `exec_task.add_done_callback(_release_slot)` (`api/shared_handlers.py`).
- **Guarantee:** The semaphore counter accurately reflects genuine physical hardware utilization, preventing runaway task pileup or memory leaks.

---

## 4. Capability Execution Timeout Budgets

To prevent runaway iterative solvers (e.g. non-convergent Newton-Raphson or stiff differential equations) from holding resources indefinitely, each engineering study capability is governed by a dedicated execution timeout budget (`CAPABILITY_TIMEOUTS` in `api/shared_handlers.py`):

| Capability / Study Type | Governing Standard | Timeout Budget | Failure HTTP Code |
| :--- | :--- | :--- | :--- |
| **Load Flow** (`load_flow`) | IEEE 3002.7 | 45.0 seconds | HTTP 504 Gateway Timeout |
| **Short Circuit** (`short_circuit`) | IEC 60909 | 45.0 seconds | HTTP 504 Gateway Timeout |
| **Arc Flash** (`arc_flash`) | IEEE 1584 | 30.0 seconds | HTTP 504 Gateway Timeout |
| **Protection Coordination** (`protection_coordination`) | IEC 60255 | 60.0 seconds | HTTP 504 Gateway Timeout |
| **Motor Starting** (`motor_starting`) | IEEE 399 | 60.0 seconds | HTTP 504 Gateway Timeout |
| **Cable Sizing** (`cable_sizing`) | IEC 60364 | 30.0 seconds | HTTP 504 Gateway Timeout |
| **Earth Grid** (`earth_grid`) | IEEE 80 | 45.0 seconds | HTTP 504 Gateway Timeout |
| **Renewable Integration** (`renewable_integration`) | IEEE 1547 | 60.0 seconds | HTTP 504 Gateway Timeout |
| **Battery Storage** (`battery_storage`) | IEC 62933 | 60.0 seconds | HTTP 504 Gateway Timeout |
| **Transient Stability** (`transient_stability`) | IEEE 399 | 120.0 seconds | HTTP 504 Gateway Timeout |
| **Optimal Power Flow** (`optimal_power_flow`) | IEEE 3002.7 | 120.0 seconds | HTTP 504 Gateway Timeout |
| **Harmonic Analysis** (`harmonic_analysis`) | IEEE 519 | 90.0 seconds | HTTP 504 Gateway Timeout |
| **ETAP Expert Skill** (`etap_expert`) | Comprehensive | 30.0 seconds | HTTP 504 Gateway Timeout |
| **Default Fallback** | General | 60.0 seconds | HTTP 504 Gateway Timeout |

---

## 5. Policy-Gated Capabilities & Fail-Closed Boundaries

The AhmedETAP Staging environment enforces strict governance policies for high-consequence industrial modules. The following 5 capabilities are intentionally **disabled by policy** in the Limited-Beta staging release:

| Gated Capability | Feature Flag Key | Policy Status | Enforcement Behavior |
| :--- | :--- | :--- | :--- |
| **SCADA Protocol Control** | `scada_integration` / `scada` | `DISABLED` (0% rollout) | Fails closed with `HTTP 403 Forbidden` / `{"status": "failed", "error": "SCADA integration is disabled by policy"}` |
| **Digital Twin Real-Time State** | `digital_twin` | `DISABLED` (0% rollout) | Fails closed with `HTTP 403 Forbidden` / `{"status": "failed", "error": "Digital twin is disabled by policy"}` |
| **ETAP GUI Computer-Use Automation** | `etap_gui` / `cua` | `DISABLED` (0% rollout) | Fails closed with `HTTP 403 Forbidden` / `{"status": "failed", "error": "ETAP GUI automation is disabled by policy"}` |
| **Generative Design SLD Synthesis** | `generative_design` | `DISABLED` (0% rollout) | Fails closed with `HTTP 403 Forbidden` / `{"status": "failed", "error": "Generative design is disabled by policy"}` |
| **Autonomous Multi-Agent Orchestration** | `ahmed_etap_orchestrator` | `DISABLED` (0% rollout) | Fails closed with `HTTP 403 Forbidden` / `{"status": "failed", "error": "Autonomous orchestration is disabled by policy"}` |

> [!NOTE]
> **Zero Fabrication Policy:** When a capability is policy-gated, the system never returns synthetic outputs, mock metrics, or fabricated compliance badges. The matrix runner and claims auditor explicitly record `measured_deviation="N/A"` and audit status `POLICY_GATED_DISABLED`.

---

## 6. Error Sanitization & Information Disclosure Defense

Staging strictly enforces zero internal error disclosure across all public endpoints:
- All warnings, exceptions, and error strings are passed through `_SENSITIVE_PATTERNS` regex filtering (`api/shared_handlers.py`).
- Internal file paths (`*.py`, `*.txt`, Windows drive paths), SQL keywords (`SELECT`, `INSERT`, `UPDATE`), database connection strings (`postgresql://...`), credentials, tokens, and stack traces are stripped.
- Every internal failure is assigned a randomized tracking ID (`err_<hex12>`) logged on the server and returned to the client for debugging without data leakage.

---

## 7. Sizing Recommendations for Production Scale-Out

For future General Availability (GA) enterprise scale beyond Limited Beta:
1. **Horizontal Scaling:** Deploy multiple stateless backend containers behind an Application Load Balancer (ALB / Cloudflare Load Balancing).
2. **Distributed Job Queue:** Transition asynchronous long-running studies (`transient_stability`, `optimal_power_flow`) from the in-process semaphore to Celery / Redis / RabbitMQ workers.
3. **Database Read Replicas:** Route read-heavy metadata queries and feature-flag lookups to read replicas while keeping transactional migrations on the primary PostgreSQL instance.
