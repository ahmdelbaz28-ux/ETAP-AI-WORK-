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

<h1>⚡ AhmedETAP Platform — Dedicated Staging Environment</h1>
<h3>Autonomous Engineering-Intelligence System & Power Systems Verification Gate</h3>

<p>
  Dedicated cloud staging verification environment for the AhmedETAP platform.
  Executes validated IEC and IEEE power-system calculations, dual-ingress API routing,
  and end-to-end multi-tenant isolation testing without impacting live operations.
</p>

<br/>

<!-- Staging Identity Badges -->
[![Environment](https://img.shields.io/badge/Environment-Dedicated%20Staging-orange?style=for-the-badge&logo=cloudflare&logoColor=white)](#)
[![Version](https://img.shields.io/badge/version-2.1.0-gold?style=for-the-badge&logo=semantic-release&logoColor=white)](#)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![React](https://img.shields.io/badge/React-19-61DAFB?style=for-the-badge&logo=react&logoColor=black)](https://react.dev)
[![Vite](https://img.shields.io/badge/Vite-6-646CFF?style=for-the-badge&logo=vite&logoColor=white)](https://vitejs.dev)
[![License](https://img.shields.io/badge/License-MIT-22c55e?style=for-the-badge&logo=open-source-initiative&logoColor=white)](LICENSE)

<br/>

<!-- Dedicated Staging Resource Links -->
**[🚀 Staging Web UI](https://etap-ai-work-staging.vercel.app)** &nbsp;•&nbsp;
**[⚡ Staging Worker Proxy](https://ahmedetap-staging-proxy.ahmedetap.workers.dev/worker-version)** &nbsp;•&nbsp;
**[🧠 Direct Staging API](https://bazahmedux-ahmedetap.hf.space/health)** &nbsp;•&nbsp;
**[📚 Staging OpenAPI Docs](https://bazahmedux-ahmedetap.hf.space/docs)**

</div>

---

## 🏭 Staging Platform Topology & Architecture

This Hugging Face Space (`bazahmedux/AHMEDETAP`) serves as the dedicated backend compute runtime for the Staging tier of AhmedETAP. It operates under strict dual-environment isolation boundaries to guarantee zero cross-talk with production networks:

| Staging Resource | Host & Technology | Configuration / Identifier | Operational Role |
|:---|:---|:---|:---|
| **Staging Web Frontend** | Vercel Edge CDN | `https://etap-ai-work-staging.vercel.app` (Project `prj_XHvIpATc0SF11QBeCNPatRe5t8Af`) | Single-page UI bundle targeting Staging Edge Proxy |
| **Staging Edge Ingress** | Cloudflare Workers | `https://ahmedetap-staging-proxy.ahmedetap.workers.dev` (`ahmedetap-staging-proxy`) | Edge proxy, CORS enforcement, security headers, rate limiting |
| **Staging Backend API** | Hugging Face Space | `https://bazahmedux-ahmedetap.hf.space` (`bazahmedux/AHMEDETAP`) | FastAPI runtime, 24 specialist agents, IEEE/IEC solvers |
| **Staging Database** | Supabase Managed PostgreSQL | Project Ref: `guunodspzhcxpmdwwyjv` | Persistent multi-tenant storage, migrations, and hashed invitation tokens |
| **Concurrency Pool** | Queue Governor | 1–8 bounded concurrent studies, fail-closed queue (10s timeout) | Capacity-governed execution protection |

---

## 🔬 Supported Engineering Capabilities (Staging Contract)

The staging runtime implements the authoritative 18-capability verification matrix:

### 13 Fully Executed & Verified Studies
1. **Load Flow**: IEEE 3002.2-2018 (Newton-Raphson, WSCC 9-bus benchmark match <= 2.0%)
2. **Short Circuit**: IEC 60909-0:2016 (Initial symmetrical current Ik'' match <= 5.0%)
3. **Arc Flash**: quarantined — the simplified screening model serves no result; the IEEE 1584-2018 incident-energy reference path (arcflash@2a4bd82) is closed until a protection engineer's approval record (`docs/arc_flash/REFERENCE_PATH.md`)
4. **Protection Coordination**: IEC 60255-151 / IEEE 242 (CTI margin >= 0.20s selectivity)
5. **Harmonic Analysis**: IEEE 519-2022 Table 1 (Voltage THD <= 5.0% for V <= 69 kV)
6. **Optimal Power Flow**: IEEE 3002.2-2018 / Alsac-Stott (3-bus economic dispatch merit order)
7. **Motor Starting**: IEEE 399-1997 (Induction motor dynamic simulation & voltage dip 0 < dip <= 25%)
8. **Transient Stability**: IEEE 399-1997 (Critical clearing time dynamic simulation 0.10s <= CCT <= 0.40s)
9. **Cable Sizing**: IEC 60364-5-52:2009 (Table B.52.4 Ampacity derating formulations)
10. **Earth Grid**: IEEE 80-2013 Annex B (Safety limits check: E_mesh <= E_touch_allowable, perimeter touch & step)
11. **Renewable Integration**: IEEE 1547-2018 (DER interconnection voltage regulation 0.80 <= V_poi <= 1.20 pu)
12. **Battery Energy Storage (BESS)**: IEC 62933-2-1:2017 (Storage sizing, dispatch, and SoC invariants)
13. **ETAP Expert Assistant**: Deterministic 6-step engineering rule-based assistant

### 5 Policy-Gated Studies (Fail-Closed Enforcement)
The following capabilities are architecturally restricted and strictly fail closed with HTTP 403 in the cloud staging environment:
- `scada`: Real-time industrial telemetry (IEC 61850)
- `digital_twin`: Live asset state synchronization (ISO 23247)
- `etap_gui`: Graphical desktop automation (CUA)
- `generative_design`: Generative topology synthesis (IEEE 141)
- `ahmed_etap_orchestration`: Multi-study autonomous orchestration

---

## 🔒 Governance & Security Guarantees

1. **Zero Synthetic Engineering Fallbacks**: Solvers execute authentic physical and numerical algorithms. Incomplete parameters trigger explicit HTTP 422 errors.
2. **Dual-Ingress Parity**: All tests pass uniformly through both Direct Hugging Face Origin and Cloudflare Edge Proxy.
3. **Multi-Tenant Isolation**: Tenant boundaries enforced strictly via authenticated session tokens and tenant ID checks; cross-tenant access attempts are rejected with HTTP 403/404.
4. **Single-Use Secure Invitations**: Registration tokens are SHA-256 hashed and burned on single use.
5. **Session Revocation**: Durable session invalidation immediately revokes access across all endpoints.
