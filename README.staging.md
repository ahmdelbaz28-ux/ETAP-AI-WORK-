---
title: AhmedETAP Staging
emoji: "⚡"
colorFrom: yellow
colorTo: red
sdk: docker
pinned: false
license: mit
app_port: 7860
---

<div align="center">

# ⚡ AhmedETAP Platform (Staging Environment)
### Enterprise AI-Powered Power Systems Engineering — Controlled Staging Runtime

<p>
  Dedicated Staging Runtime for AhmedETAP power systems engineering platform.
  Executes validated IEC / IEEE engineering calculations in an isolated staging perimeter
  with strict policy gating, bounded study queues, and zero synthetic fallbacks.
</p>

<br/>

<!-- Identity badges -->
[![Environment](https://img.shields.io/badge/Environment-Staging-blue?style=for-the-badge&logo=git&logoColor=white)](#)
[![Version](https://img.shields.io/badge/version-2.1.0-gold?style=for-the-badge&logo=semantic-release&logoColor=white)](#)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![React](https://img.shields.io/badge/React-19-61DAFB?style=for-the-badge&logo=react&logoColor=black)](https://react.dev)
[![Vite](https://img.shields.io/badge/Vite-6-646CFF?style=for-the-badge&logo=vite&logoColor=white)](https://vitejs.dev)

<br/>

<!-- Staging status badges -->
[![UI](https://img.shields.io/badge/UI-Vercel%20Staging-000000?style=flat-square&logo=vercel&logoColor=white)](https://etap-ai-work-staging.vercel.app)
[![Proxy](https://img.shields.io/badge/Proxy-Cloudflare%20Worker-F38020?style=flat-square&logo=cloudflare&logoColor=white)](https://ahmedetap-staging-proxy.ahmedetap.workers.dev)
[![API](https://img.shields.io/badge/API-HF%20Staging%20Space-FFD21E?style=flat-square&logo=huggingface&logoColor=black)](https://bazahmedux-ahmedetap.hf.space)
[![DB](https://img.shields.io/badge/DB-Supabase%20PostgreSQL-3ECF8E?style=flat-square&logo=supabase&logoColor=white)](https://supabase.com)
[![Branch](https://img.shields.io/badge/Branch-infra%2Fstaging--environment--bootstrap-blueviolet?style=flat-square&logo=git)](https://github.com/ahmdelbaz28-ux/ETAP-AI-WORK-/tree/infra/staging-environment-bootstrap)

<br/>

**[🚀 Live Staging UI](https://etap-ai-work-staging.vercel.app)** &nbsp;•&nbsp;
**[🧠 Staging API Health](https://bazahmedux-ahmedetap.hf.space/health)** &nbsp;•&nbsp;
**[🛡️ Edge Ingress Version](https://ahmedetap-staging-proxy.ahmedetap.workers.dev/worker-version)** &nbsp;•&nbsp;
**[📚 Compliance & Verification](docs/COMPLIANCE.md)**

</div>

---

## 🏗️ Staging Topology & End-to-End Architecture

The AhmedETAP Staging environment operates under complete perimeter isolation from production systems:

```
[ Engineer / Browser Client ]
             │
             ▼
  Vercel Staging Frontend (SPA)
  URL: https://etap-ai-work-staging.vercel.app
  Project: prj_XHvIpATc0SF11QBeCNPatRe5t8Af
             │
             ▼  (API & SSE Traffic)
  Cloudflare Worker Edge Proxy
  URL: https://ahmedetap-staging-proxy.ahmedetap.workers.dev
  Role: Strict CORS, security headers, rate limiting, SSE passthrough
             │
             ▼
  Hugging Face Staging Space
  Repo: bazahmedux/AHMEDETAP
  URL: https://bazahmedux-ahmedetap.hf.space
  Runtime: Docker SDK / FastAPI / Python 3.11
             │
             ▼
  Staging Relational Persistence
  Provider: Supabase PostgreSQL (Project Ref: guunodspzhcxpmdwwyjv)
  Schema Migration Revision: 019_hash_invitation_tokens
```

---

## 🔒 Staging Isolation & Security Guardrails

| Perimeter Attribute | Staging Specification | Enforcement Mechanism |
|:---|:---|:---|
| **Environment Variable** | `ENVIRONMENT=staging` | Canonical resolver in `api/environment.py`, fail-closed if contradictory |
| **Database Target** | `STAGING_DATABASE_URL` (Supabase `guunodspzhcxpmdwwyjv`) | `api/staging_guard.py` strictly rejects production database identities |
| **SQLite in Staging** | Strictly Forbidden | Startup raises `RuntimeError` if SQLite is detected in staging mode |
| **Synthetic Fallbacks** | Zero Tolerance | Calculation engines fail explicitly on error rather than fabricating numbers |
| **Policy-Gated Features** | Disabled (Fail Closed) | `scada`, `digital_twin`, `etap_gui`, `generative_design`, `ahmed_etap_orchestration` return HTTP 403 `EXPECTED_POLICY_BLOCK` |
| **Study Queue Limits** | Bounded concurrency (1-8) | FIFO queue with 10s timeout preventing runaway cluster consumption |
| **Authentication Keys** | Staging-scoped JWT & API keys | Dual-control maker-checker required for administrative actions |

---

## 📊 Supported Specialist Studies (Staging Verified)

The following computational study modules are active and verified against authoritative numerical benchmarks:

- **Load Flow Analysis** — IEEE 3002.7 Newton-Raphson benchmark solvers
- **Short Circuit Analysis** — IEC 60909 fault currents (3-phase, SLG, LL, LLG)
- **Motor Starting Analysis** — IEEE 399 voltage dip & acceleration analysis
- **Harmonic Analysis** — IEEE 519 distortion limits and harmonic impedance spectra
- **Transient Stability** — Swing equation RK4 numerical solvers
- **Cable Sizing** — IEC 60364 ampacity and voltage drop rules
- **Earth Grid Analysis** — IEEE 80 touch/step/mesh safety limits verification
- **Renewable & Battery Storage** — IEEE 1547 / IEC 62933 dispatch optimization

---

## 📜 Compliance & Safety Disclosure

AhmedETAP computational algorithms are benchmarked against first-principles physics and numerical test suites.
- Arc Flash calculations in Staging are classified as `NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL` pending field IEEE 1584 arc-duration database validation.
- Earth Grid calculations verify numerical safety thresholds against IEEE 80 limits (`SAFETY_LIMITS_CHECK_PASSED`), not a third-party safety certification.
- See [`docs/COMPLIANCE.md`](docs/COMPLIANCE.md) for complete transparent classification across all study modules.
