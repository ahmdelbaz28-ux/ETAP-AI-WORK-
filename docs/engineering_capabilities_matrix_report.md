# AhmedETAP Complete 28-Capability Verification Matrix & Acceptance Audit

- **Audit Run Start:** `2026-10-27T07:13:03.614479+00:00`
- **Audit Run End:** `2026-10-27T07:15:15.430905+00:00`
- **Candidate Release SHA:** `9181746e1061ffe3eec5e327df466bae5e3b0488`
- **Tested Source Revision (SHA):** `9181746e1061ffe3eec5e327df466bae5e3b0488`
- **Report Generation Source SHA:** `9181746e1061ffe3eec5e327df466bae5e3b0488`
- **Report Artifact Commit SHA:** `null (N/A — containing commit identified via Git HEAD / PR branch)`
- **Direct Space Origin:** `https://bazahmedux-ahmedetap.hf.space` (Deployed SHA: `68bc5a50b221453d836ab0f4216146ab05503f29`, DB: `ok (postgresql)`, Ref: `guunodspzhcxpmdwwyjv`)
- **Cloudflare Worker Proxy:** `https://ahmedetap-staging-proxy.ahmedetap.workers.dev` (Deployed SHA: `68bc5a50b221453d836ab0f4216146ab05503f29`, DB: `ok (postgresql)`, Ref: `guunodspzhcxpmdwwyjv`)
- **Deployment Identity Status:** `BLOCKED_DEPLOYMENT_IDENTITY`
- **Database Backend Status:** `VERIFIED_POSTGRESQL`
- **Total Registry Capabilities:** `28`
- **Overall Release Acceptance Verdict:** `STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)`
- **18-Capability Assessment Verdict:** `18_CAPABILITIES_PARTIAL (0/18 verified)`

## Acceptance Outcomes Summary

### Outcome 1: Staging Infrastructure Readiness
- **Direct Origin (`https://bazahmedux-ahmedetap.hf.space`):** SHA: `68bc5a50b221453d836ab0f4216146ab05503f29` | Environment: `staging` | Ready: `True` | DB: `ok (postgresql)` | Project Ref: `guunodspzhcxpmdwwyjv` | PostgreSQL: `True`
- **Worker Proxy (`https://ahmedetap-staging-proxy.ahmedetap.workers.dev`):** SHA: `68bc5a50b221453d836ab0f4216146ab05503f29` | Environment: `staging` | Ready: `True` | DB: `ok (postgresql)` | Project Ref: `guunodspzhcxpmdwwyjv` | PostgreSQL: `True`
- **Infrastructure Gate Status:** `BLOCKED_INFRASTRUCTURE`

### Outcome 2: Required 18-Capability Engineering Assessment
- **Total Required Engineering Capabilities:** 18 (13 Production Studies + 5 Gated Studies)
- **Production Studies Verified (13/13):** `0/13` PASS with verified numerical benchmarks and invariants (`load_flow`, `short_circuit`, `arc_flash`, `protection_coordination`, `harmonic_analysis`, `optimal_power_flow`, `motor_starting`, `transient_stability`, `cable_sizing`, `earth_grid`, `renewable_integration`, `battery_storage`, `etap_expert`).
- **Policy-Gated Studies Verified (5/5):** `0/5` EXPECTED_POLICY_BLOCK (HTTP 403 on cloud ingress; `scada`, `digital_twin`, `etap_gui`, `generative_design`, `ahmed_etap_orchestration`).
- **18-Capability Assessment Verdict:** `18_CAPABILITIES_PARTIAL (0/18 verified)`

### Outcome 3: Full 28-Capability Public-Cloud Coverage
- **Total Registry Capabilities:** 28
- **Cloud PASS (Functional Public Execution):** `0` capabilities (13 production studies + `report`, `anomaly`, `predictive`).
- **Cloud EXPECTED_POLICY_BLOCK (Policy & Pilot Gated):** `0` capabilities (`scada`, `digital_twin`, `etap_gui`, `generative_design`, `ahmed_etap_orchestration`, `optimization`, `breaker_duty`).
- **NOT_EXPOSED_ON_THIS_ENDPOINT (Internal / Specialist Platform Capabilities):** `0` capabilities (`etap_execution`, `validation`, `weather`, `goal_planner`, `code_guard`).
- **Public-Cloud Coverage Verdict:** `PARTIALLY_EXPOSED_BY_DESIGN (0 PASS, 0 EXPECTED_POLICY_BLOCK, 0 NOT_EXPOSED_ON_THIS_ENDPOINT)`

### Outcome 4: Authenticated Incremental SSE Streaming
- **Direct Origin (`https://bazahmedux-ahmedetap.hf.space`):** Status: `BLOCKED` | Incremental Delivery: `False`
- **Worker Proxy (`https://ahmedetap-staging-proxy.ahmedetap.workers.dev`):** Status: `BLOCKED` | Incremental Delivery: `False`
- **Streaming Gate Verdict:** `BLOCKED_OWNER_ACTION (OPENAI_API_KEY / ANTHROPIC_API_KEY required in Staging Space secrets)`

### Outcome 5: GitHub CI Release Gates & Owner-Authorized Staging CI Waiver
- **GitHub Actions Status:** `BLOCKED_HOSTED_RUNNER_QUOTA_OWNER_CONFIRMED`
- **GitHub CI Checks Passed:** `False`
- **Local Substitute Checks Passed:** `True`
- **CI Gate Waived:** `True`
- **CI Gate Waiver Scope:** `STAGING_ONLY`
- **CI Gate Waiver Reason:** `owner-confirmed exhausted hosted-runner quota; no additional spending authorized`
- **Effective CI Status:** `OWNER_AUTHORIZED_STAGING_CI_WAIVER`

## Definitive Capability Matrix

| # | Capability ID | Category | Standard Scope & Compliance | Evidence Category | Local Engine | Direct Space | Worker Proxy | Result Status |
|---|---------------|----------|-----------------------------|-------------------|--------------|--------------|--------------|---------------|
| 1 | `load_flow` | `production_study` | IEEE 3002.7-2018 (AC/DC Newton-Raph (IEEE 3002.7-2018 (IEEE 9-bus WSCC Benchmark)) | `REFERENCE_BENCHMARK_MATCH` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 2 | `short_circuit` | `production_study` | IEC 60909-0:2016 Initial Symmetrica (IEC 60909-0:2016) | `REFERENCE_BENCHMARK_MATCH` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 3 | `arc_flash` | `production_study` | IEEE 1584-2018 Annex D Parametric H (NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 4 | `protection_coordination` | `production_study` | IEC 60255-151 (Standard Inverse, Ve (IEC 60255-151) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 5 | `harmonic_analysis` | `production_study` | IEEE 519-2022 Table 1 & Table 2 (Ha (IEEE 519-2022) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 6 | `optimal_power_flow` | `production_study` | IEEE 3002.7 & Alsac-Stott IEEE 30-b (IEEE 3002.7-2018 / Alsac-Stott) | `REFERENCE_BENCHMARK_MATCH` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 7 | `motor_starting` | `production_study` | IEEE 399-1997 Chapter 9 & Chapter 1 (IEEE 399-1997) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 8 | `transient_stability` | `production_study` | IEEE 399-1997 Chapter 8 (Transient  (IEEE 399-1997) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 9 | `cable_sizing` | `production_study` | IEC 60364-5-52:2009 Clause 523 & Ta (IEC 60364-5-52:2009) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 10 | `earth_grid` | `production_study` | IEEE 80-2013 Section 16 & Annex B / (IEEE 80-2013) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 11 | `renewable_integration` | `production_study` | IEEE 1547-2018 Clause 5 & 6 / IEEE  (IEEE 1547-2018) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 12 | `battery_storage` | `production_study` | IEC 62933-1:2018 / IEC 62933-2-1:20 (IEC 62933-2-1:2017) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 13 | `scada` | `policy_gated` | IEC 61850 (SCADA data mapping and s (Standard) | `EXPECTED_POLICY_BLOCK` | **EXPECTED_POLICY_BLOCK** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 14 | `digital_twin` | `policy_gated` | Platform Digital Twin Synchronizati (Standard) | `EXPECTED_POLICY_BLOCK` | **EXPECTED_POLICY_BLOCK** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 15 | `etap_expert` | `production_study` | IEEE / IEC ETAP Engineering Knowled (IEEE / IEC ETAP KB) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 16 | `etap_gui` | `policy_gated` | ETAP Graphical Interface Computer-U (Standard) | `EXPECTED_POLICY_BLOCK` | **EXPECTED_POLICY_BLOCK** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 17 | `generative_design` | `policy_gated` | Parametric Single-Line Diagram Topo (Standard) | `EXPECTED_POLICY_BLOCK` | **EXPECTED_POLICY_BLOCK** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 18 | `ahmed_etap_orchestration` | `policy_gated` | Autonomous Multi-Agent Power System (Standard) | `EXPECTED_POLICY_BLOCK` | **EXPECTED_POLICY_BLOCK** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 19 | `optimization` | `policy_gated` | Metaheuristic Swarm Optimization (P (Standard) | `EXPECTED_POLICY_BLOCK` | **EXPECTED_POLICY_BLOCK** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 20 | `breaker_duty` | `policy_gated` | IEC 62271-100 Circuit Breaker Duty (Standard) | `EXPECTED_POLICY_BLOCK` | **EXPECTED_POLICY_BLOCK** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 21 | `etap_execution` | `platform_capability` | ETAP Windows COM API Automation Int (ETAP COM / Worker API Gateway) | `EXPECTED_POLICY_BLOCK` | **EXPECTED_POLICY_BLOCK** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 22 | `validation` | `platform_capability` | Multi-Agent Assertion Validation Ru (Multi-Agent Assertion Ruleset) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 23 | `report` | `platform_capability` | ISO/IEC 25010 Engineering Report Co (ISO/IEC 25010) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 24 | `anomaly` | `platform_capability` | Operational Anomaly Detection (Operational Anomaly Detection) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 25 | `predictive` | `platform_capability` | Predictive Maintenance Assessment (Predictive Maintenance) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 26 | `weather` | `platform_capability` | Meteorological Data Integration (IEC 60826 / IEEE 738) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 27 | `goal_planner` | `platform_capability` | Structured JSON Engineering Goal Pl (PMI PMBOK / CPM) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |
| 28 | `code_guard` | `platform_capability` | AST & Static Security Guardrail Val (AST Static Security Guardrail) | `ENGINEERING_INVARIANTS_PASS` | **PASS** | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | **BLOCKED_DEPLOYMENT_IDENTITY** (HTTP N/A) | `BLOCKED_DEPLOYMENT_IDENTITY` |

## Standards Compliance & Forensic Evidence
- **Arc Flash (`arc_flash`):** Strictly classified as `NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL`. Uses IEEE 1584-2018 Annex D point hazard equations. NOT compliant with full IEEE 1584-2018; must not be used for industrial labeling or PPE selection.
- **Policy-Gated Capabilities:** `scada`, `digital_twin`, `etap_gui`, `generative_design`, `ahmed_etap_orchestration`, `optimization`, `breaker_duty` properly fail-closed with structured `EXPECTED_POLICY_BLOCK` per security policies.
- **Platform Capabilities:** `etap_execution`, `validation`, `report`, `anomaly`, `predictive`, `weather`, `goal_planner`, `code_guard` execute through their canonical services; public endpoints (`/system/validate`, `/export/formats`, `/predict/anomaly`, `/predict/load`, `/tool-policy/evaluate`) verified.

## Mandatory Acceptance Gates & Blockers
- **Release Acceptance Verdict:** `STAGING CLOUD RELEASE BLOCKED (PREREQUISITES UNRESOLVED)`
- **Deployment Identity:** BLOCKED_DEPLOYMENT_IDENTITY — Live cloud revision (68bc5a50b2) differs from Candidate Release (9181746e10)
- **Persistent Database:** PASSED

### Active Acceptance Blockers
- `REQUIRED_PROD_CAPABILITY_FAILURE: load_flow direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: load_flow worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: short_circuit direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: short_circuit worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: arc_flash direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: arc_flash worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: protection_coordination direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: protection_coordination worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: harmonic_analysis direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: harmonic_analysis worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: optimal_power_flow direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: optimal_power_flow worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: motor_starting direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: motor_starting worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: transient_stability direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: transient_stability worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: cable_sizing direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: cable_sizing worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: earth_grid direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: earth_grid worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: renewable_integration direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: renewable_integration worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: battery_storage direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: battery_storage worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_POLICY_GATE_FAILURE: scada direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `REQUIRED_POLICY_GATE_FAILURE: scada worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `REQUIRED_POLICY_GATE_FAILURE: digital_twin direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `REQUIRED_POLICY_GATE_FAILURE: digital_twin worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: etap_expert direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_PROD_CAPABILITY_FAILURE: etap_expert worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != PASS (200)`
- `REQUIRED_POLICY_GATE_FAILURE: etap_gui direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `REQUIRED_POLICY_GATE_FAILURE: etap_gui worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `REQUIRED_POLICY_GATE_FAILURE: generative_design direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `REQUIRED_POLICY_GATE_FAILURE: generative_design worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `REQUIRED_POLICY_GATE_FAILURE: ahmed_etap_orchestration direct space BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `REQUIRED_POLICY_GATE_FAILURE: ahmed_etap_orchestration worker proxy BLOCKED_DEPLOYMENT_IDENTITY (HTTP N/A) != EXPECTED_POLICY_BLOCK (403)`
- `BLOCKED_DEPLOYMENT_IDENTITY: Direct Space runtime running stale revision 68bc5a50b2 instead of Candidate Release 9181746e10`
- `BLOCKED_DEPLOYMENT_IDENTITY: Worker Proxy runtime running stale revision 68bc5a50b2 instead of Candidate Release 9181746e10`
- `REQUIRED_18_INCOMPLETE: only 0/18 verified (prod=0/13, gated=0/5)`
- `INFRASTRUCTURE_GATE_FAILED: Staging infrastructure preflight checks did not pass.`
- `CAPABILITY_MATRIX_GATE_FAILED: 18 canonical required capabilities did not pass (18_CAPABILITIES_PARTIAL (0/18 verified)).`
- `BLOCKED_E2E_SHA_MISMATCH: E2E evaluated candidate 68bc5a50b2 but current candidate release is 9181746e10. Stale E2E evidence cannot satisfy the release gate.`
- `BLOCKED_E2E_SOURCE_SHA_MISMATCH: E2E tested_source_sha 68bc5a50b2 does not match candidate 9181746e10.`
- `BLOCKED_E2E_OVERALL_STATUS: E2E acceptance artifact reports overall_status: BLOCKED.`
- `AUTHENTICATED_SSE_DIRECT_BLOCKED: BLOCKED_OWNER_ACTION: OPENAI_API_KEY / ANTHROPIC_API_KEY`
- `AUTHENTICATED_SSE_WORKER_BLOCKED: BLOCKED_OWNER_ACTION: OPENAI_API_KEY / ANTHROPIC_API_KEY`