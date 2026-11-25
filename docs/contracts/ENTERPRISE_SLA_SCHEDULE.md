# Enterprise Service Level Agreement (SLA) Schedule

**Document ID:** `AETAP-SLA-ENT-2026`  
**Reference Baseline:** `docs/SLA_SLO_DOCUMENT.md` (v1.0.0)  
**Effective Date:** 2026-11-25  
**Tier Covered:** AhmedETAP Enterprise Plan  

---

## 1. Monthly Uptime Commitment

- **Guaranteed Monthly Availability:** **99.99%**
- **Maximum Permitted Monthly Unscheduled Downtime Budget:** **4.38 minutes** per calendar month.
- **Measurement:** Continuous synthetic health-check probes across `/health` and `/api/v1/*` from multi-region edge monitors (30-second intervals).

---

## 2. Engineering Response Latency Targets

| Metric | Enterprise Target | Scope |
|---|---|---|
| **P95 API Latency** | **< 1,000 ms** | Edge-to-origin response time for core platform & study dispatch APIs |
| **P99 API Latency** | **< 3,000 ms** | Edge-to-origin response time under peak concurrent enterprise load |

---

## 3. Enterprise Support Channels & Response Times

| Severity | Initial Response SLA | Target Resolution | Dedicated Channels |
|---|---|---|---|
| **Critical (P1 — Production Outage / Safety Gate)** | **15 minutes (24/7/365)** | **4 hours** | Dedicated TAM + Slack Connect + 24/7 Hotline |
| **High (P2 — Degraded Study Engine)** | **30 minutes (24/7/365)** | **8 hours** | Dedicated TAM + Slack Connect + Email |
| **Normal (P3 — Advisory / Configuration)** | **2 hours (Business)** | **1 business day** | Slack Connect + Email |

---

## 4. Service Credit Matrix

If Monthly Availability falls below **99.99%**, the Customer is eligible for a **25% Service Credit** of the monthly subscription fee for **each 0.01%** drop below the 99.99% target (capped at 100% of the monthly fee for the affected billing cycle):

| Achieved Monthly Availability | Service Credit (% of Monthly Fee) |
|---|---|
| `>= 99.99%` | 0% (SLA Met) |
| `99.98% – < 99.99%` | 25% |
| `99.97% – < 99.98%` | 50% |
| `99.96% – < 99.97%` | 75% |
| `< 99.96%` | 100% |

---

## 5. Exclusions

The following events are excluded from Monthly Availability calculations and Service Credit eligibility:
1. **Scheduled Maintenance:** Planned maintenance windows announced to the Customer at least **72 hours** in advance.
2. **Force Majeure:** Events beyond AhmedETAP's reasonable control, including acts of God, war, government sanctions, internet backbone failures, or upstream cloud/CDN provider outages.
3. **Customer-Caused Incidents:** Invalid credentials/API keys, malformed engineering payloads rejected by fail-closed validation, or exceeding contracted concurrency limits (`429 Too Many Requests`).
