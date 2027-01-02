---
title: "AhmedETAP Product Roadmap"
version: "2.4.1"
last_updated: "2026-11-26"
maintainer: "Eng. Ahmed Elbaz / Platform Core Team"
---

# AhmedETAP — Product Roadmap

> **Current Version:** v2.4.1  
> **Last Updated:** 2026-11-26  
> **Maintainer:** Eng. Ahmed Elbaz / Platform Core Team  

---

## Table of Contents

1. [Current Version (v2.4.1)](#current-version-v241)
2. [Short-Term — Q3 2026 (Completed Milestones)](#short-term--q3-2026)
3. [Medium-Term — Q4 2026 (Next 3 Months)](#medium-term--q4-2026)
4. [Long-Term — 2027](#long-term--2027)
5. [Completed Milestones](#completed-milestones)
6. [Technical Debt](#technical-debt)
7. [Community & Contribution](#community--contribution)

---

## Current Version (v2.4.1)

- **CAD/BIM Desktop Integration (GA)**: AutoCAD 2021 live COM/Named-Pipe bridge, `cad_drafting_agent`, unified `cad_bim/` transport & category mapper, and build artifact exclusion rules.
- **Generative Design Agent (GA)**: Production-validated `DesignAgent` cross-checking sizing/short-circuit constraints (`agents/design_agent.py`), Mastra `design-agent.ts` + coordinator routing, and unified chat intent dispatch (`api/chat_stream.py`).
- **Zenon/SCADA Import & Pilot Draw Controls**: Strict contract validation (`integrations/zenon_network_export/`), live values pilot (`zenon_live_values`), REST draw (`etap_rest_draw`), and dual-control full-network draw (`etap_draw_full_network`).

### Previous Release (v2.4.0)

### What Has Been Delivered (Desktop CAD/BIM GA + Release Package)

AhmedETAP v2.4.0 is an enterprise-grade autonomous engineering intelligence platform for validated power-system studies, ETAP automation, AutoCAD & Revit desktop CAD/BIM integration, GIS enrichment, and AI-driven workflows. The following capabilities are shipped and verified:

#### CAD/BIM Desktop Integration Highlights (v2.4.0)

- **Architecture & Transport (`ADR-020`):** Win32 Named Pipe JSON-Line protocol (`\\.\pipe\ahmedetap_autocad`, `\\.\pipe\ahmedetap_revit`) with Windows SID Admin ACL enforcement, Dual-Control (`approved=true`) checks, project-root path containment, and zero external brand leaks (`Gate C-1`).
- **AutoCAD Live Integration (Stages 1–3, 8–10):** Thread-safe COM automation (`AcadApi`, `AutoCADCommandDispatcher`) + Release C# bridge (`AhmedEtapAutoCADBridge.dll`) **live-verified against Autodesk AutoCAD 2021** (SLD layers, geometry, dimensions, leaders, title block stamping, DWG save, vector `%PDF-1.7` plot, and Win32 `PrintWindow` screen capture `< 500ms`).
- **Revit BIM 69-Category Integration (Stages 4–7, 10):** `RevitExternalEventHandler` main-thread dispatch + `TransactionGroup` rollback + `CategoryMapper` (69 categories, 10 equipment classes, metric transforms) + `RevitSyncService` (M-1 idempotency, `ExportFidelity`) + `BazSparkRevitBridge.dll` C# build (`0 Error(s)`). Live Revit GUI actuation remains honestly gated (`BLOCKED` where Autodesk Revit desktop host is absent on CI/headless workstations).
- **Unified Chat Routing (`CadDraftingAgent` & Mastra):** `cadDraftingAgent` (`cad_drafting_agent`) registered under `powerSystemCoordinatorAgent`, supporting `CAD_SLD_DXF_EXPORT`, `BIM_REVIT_EXPORT`, `AUTOCAD_DRAWING`, and `REVIT_SYNC` with RBAC floor and fail-closed feature flags (`cad_desktop_bridge`, `autocad_drawing`, `revit_bim`, `revit_sync`).
- **Documentation & Workstation Deployment:** Published `docs/adr/ADR-020_cad_bim_desktop_integration.md`, `docs/cad_bim/{developer_guide,user_guide,api_reference,deployment}.md`, C# Release artifacts in `artifacts/cad_bim/`, and `cad_bim/addin/install_cad_bim_bridges.ps1`.

#### Release Package Highlights (v2.3.6.2 Foundation)

- **Phase 1 Production Feature Flags Activated:** `harmonic_analysis`, `motor_starting`, and `cable_sizing` promoted to `status: "ga"`, `enabled: true`, `rollout_percentage: 100` in `api/feature_flags.py` and `.feature-flags.json` (with DB-to-disk sync).
- **Arc Flash Life-Safety Disclaimers:** Mandatory `IEEE 1584-2018` / `NFPA 70E` warning and `PEStampRecord` signature wired into `/api/v1/studies/run`, PDF exports (`api/services/export_generator.py`), and `ChatWorkspace.tsx`.
- **Core Study Runbooks & Enterprise SLA:** Published `docs/runbooks/RUNBOOK_01_LOAD_FLOW.md` through `RUNBOOK_04_PROTECTION_COORDINATION.md` and `docs/contracts/ENTERPRISE_SLA_SCHEDULE.md` (`99.99%` availability, `P95 < 1000ms`, `24/7` 15-min TAM/Slack Connect).
- **Gate N3 Unified Chat Core:** Operational `engine/unified_chat_core.py` (`UniversalSessionContext`, `CompositeWorkflowDAG` with Kahn ordering + Dual-Control `PENDING_APPROVAL` halts, `AgentRunStore` persistence), active intent dispatch and live `revision_update` SSE streaming in `api/chat_stream.py` + `ui/src/store/chatStore.ts`.
- **Concurrency & Load Test Harness:** `scripts/load_test_harness.py` validating tenant concurrency protection (`4` x `200` + `46` x `429`) and `--elevate-limits` scaled capacity.
- **Physical Honesty Boundary:** AutoCAD COM integration has been live-verified against Autodesk AutoCAD 2021 on Windows QA (`EWS-01`); live Revit GUI and ETAP COM actuation remain gated cleanly (`BLOCKED`) on hosts where Revit/ETAP desktop applications are not installed, while cloud DXF/BIM synthesis and C# Release builds operate deterministically.

#### Core Engineering Engine

| Capability | Standard | Status |
|---|---|---|
| Load Flow Analysis | Newton-Raphson (Analytical Jacobian) | Shipped (`engine/engine.py:32`) |
| Fast Decoupled Load Flow | Stott-Alsac (XB / BX) | Shipped (`load_flow/fast_decoupled.py`) |
| Short Circuit Analysis | IEC 60909 (Driving-point) | Shipped (`fault_analysis/fault.py:45`) |
| Arc Flash Analysis | IEEE 1584-2018 | Reference path implemented (arcflash@2a4bd82; closed until a protection engineer's approval record); simplified model quarantined |
| Harmonic Analysis | IEEE 519-2022 | Shipped (`fault_analysis/harmonic_analysis.py`, `agents/registry.py:57`) |
| Protection Coordination | IEC 60255 (Pairwise grading) | Shipped (`coordination/coordination.py:52`) |
| Optimal Power Flow | DC-OPF / AC-OPF | Shipped (`load_flow/optimal_power_flow.py`, `agents/registry.py:58`) |
| Motor Starting Analysis | Time-Domain Dynamic (RK4) | Shipped (`agents/motor_starting_agent.py`, `agents/registry.py:65`) |
| Transient Stability | Swing Equation (RK4) | Shipped (`agents/stability_agent.py`, `agents/registry.py:66`) |
| Cable Sizing Verification | IEC 60364 / IEC 60287 | Shipped (`agents/cable_sizing_agent.py`, `agents/registry.py:67`) |
| Earth Grid Calculation | IEEE 80 | Shipped (`agents/earth_grid_agent.py`, `agents/registry.py:68`) |
| Renewable Energy Integration | Solar / Wind Integration (IEEE 1547) | Shipped (`agents/renewable_agent.py`, `agents/registry.py:69`) |
| Battery Storage Analysis | BESS Sizing & Dispatch (IEC 62933) | Shipped (`agents/battery_storage_agent.py`, `agents/registry.py:70`) |

> **Backend Engine Status:** All core physics engines are shipped and operational in the Python runtime. UI controls adhere to feature flags in `.feature-flags.json`.

#### Solver Optimizations

- Analytical Jacobian for Newton-Raphson (replaces finite-difference)
- Sparse LU factorization for fault analysis (replaces dense Zbus inversion)
- `__slots__` optimization on core model classes (Bus, Line, Load, Generator, Transformer, System)
- GPU solver module (`engine/gpu_solver.py`)

#### AI Agent System (27 Canonical Specialist Agents)[^1]

- **Engineering Agents:** Load Flow, Short Circuit, Arc Flash, Harmonic, OPF, Motor Starting, Stability, Cable Sizing, Earth Grid, Renewable, Battery Storage, Protection Coordination, Generative Design
- **Operational Agents:** SCADA, Digital Twin, Weather, Anomaly Detection, Predictive Analytics
- **Meta Agents:** Goal Planner, Power System Coordinator, ETAP Expert, ETAP GUI, Code Guard, Validation Agent, Report Generation Agent, Optimization Agent, AhmedETAP Orchestrator

[^1]: **Canonical Agent Architecture Footnote:** Canonical architecture defines **27 Canonical Specialist Agents** declared in [`agents/registry.py`](agents/registry.py) (`CANONICAL_AGENT_KEYS`), with 3 backward-compat aliases (`AGENT_KEY_ALIASES`: `harmonic`, `opf`, `protection`) yielding 30 registered keys, 17 canonical `StudyType` members in [`agents/models.py`](agents/models.py), and 11 Mastra TypeScript LLM agents in [`src/mastra/agents/`](src/mastra/agents/). Historical documentation references (19 in early 2026-06 snapshots, 24 in v2.1.0 drafts, 25 in legacy numbered `AGENTS.md` sections, or 31 in `PROJECT_INDEX.md` script indexing) reflect prior milestones or raw file counts before full registry consolidation.

#### ETAP Integration

- ETAP COM automation via `etap_integration/etap_com.py`
- ETAP adapter for bidirectional data exchange (`etap_integration/etap_adapter.py`)
- Sync engine for import/export pipelines (`etap_integration/sync_engine.py`)
- Error recovery with automatic retry (`etap_integration/etap_error_recovery.py`)
- Worker registry for distributed task execution

#### GIS & Geospatial

- Multi-provider support: ArcGIS, QGIS, PostGIS (`gis_integration/providers/`)
- GIS validation: topology, CRS, stress, failure injection (`gis_validation/`)
- Electrical GIS validation: impedance, radiality, load flow, CIM mapper, grid consistency (`gis_validation_electrical/`)
- GIS visualization with 6 layer types (load flow, voltage, fault, arc flash, protection, network)
- GIS-Digital Twin bidirectional synchronization bridge

#### Digital Twin

- Core synchronization engine (`digital_twin/digital_twin_core.py`)
- GIS bridge for spatial data (`digital_twin/gis_bridge.py`)
- Validation gateway (`digital_twin/validation_gateway.py`)
- State store for runtime state management (`digital_twin/state_store.py`)
- Event bus for real-time updates (`digital_twin/event_bus.py`)

#### Security & Authentication

- JWT authentication with RBAC (5 roles)
- MFA support: TOTP + WebAuthn (`security/mfa.py`)
- RASP (Runtime Application Self-Protection) (`security/rasp.py`)
- ABAC (Attribute-Based Access Control) (`security/abac.py`)
- Secrets management: HashiCorp Vault + Fernet encryption (`security/secrets_manager.py`)
- SIEM integration (`security/siem.py`)
- Redis-backed token blacklisting
- Distributed rate limiting
- Python sandboxing with AST validation (`security/secure_executor.py`)
- Secure PowerShell executor (`security/secure_powershell_executor.py`)

#### Observability & Operations

- Prometheus metrics (counters, histograms, gauges, decorators) (`core/metrics.py`, `core/extra_metrics.py`)
- OpenTelemetry tracing with context propagation (`core/tracing.py`)
- Grafana dashboards (platform, engineering service, Jaeger traces)
- Prometheus + Alertmanager configuration
- Log aggregation with Loki + Promtail
- Structured logging with sensitive data filtering
- Health check endpoints (`api/health.py`)

#### Frontend & UX

- React 19 + Tailwind CSS 4 frontend (`ui/`)
- Electron desktop app (Windows, Linux, macOS) (`ui/electron/`)
- Dark and Light theme support
- Arabic and English internationalization with RTL (`ui/src/locales/`)
- Smart Help system with context-aware assistance (`ui/src/help/`)
- Command palette (Ctrl+K) (`ui/src/components/command/`)
- Onboarding tour for new users (`ui/src/components/onboarding/`)
- Engineering workspace with resizable panels
- Context panel with item details and warnings
- Error recovery assistant

#### Deployment & Infrastructure

- Docker multi-arch images (amd64 + arm64) via `Dockerfile.engineering-service`
- Docker Compose stack (engineering-service, Celery worker, Redis, PostgreSQL, Grafana)
- Kubernetes Helm chart with network policies, secrets, ingress (`helm/etap-ai/`)
- Terraform modules for AKS, Redis, PostgreSQL, monitoring, networking, security (`terraform/`)
- Hugging Face Spaces deployment (`hf-space/`)
- CI/CD with 53 GitHub Actions workflows (orchestrated through [`Release Gate`](.github/workflows/release-gate.yml))
- GHCR multi-arch image publishing

#### Testing

- 439 Python test modules (`tests/`) plus Playwright & Vitest suites (`ui/tests/`), capability matrix parity tests (`tests/test_capability_matrix_sync.py`), and IEEE/IEC numerical benchmarks.
- Live runtime capability statuses and feature-flag states are tracked authoritatively in [`docs/CAPABILITY_TRUTH_MATRIX.md`](docs/CAPABILITY_TRUTH_MATRIX.md).

---

## Short-Term — Q3 2026 (Next 3 Months)

Focus: **Stabilization, Security Hardening, Production Readiness**

### Critical Fixes

- [x] Purge exposed secrets from Git history using BFG Repo Cleaner (TECH-DEBT-001) — Completed & verified in `SECURITY.md` (commit `697f0336c`)
- [x] Implement Redis-backed token blacklisting for multi-instance deployments (TECH-DEBT-003) — Completed (`security/token_blacklist.py`)
- [x] Migrate rate limiting to Redis-backed store for distributed deployments (TECH-DEBT-004) — Completed (`security/distributed_rate_limiter.py`)
- [x] Reject WebAuthn authentication when `webauthn` library is unavailable (TECH-DEBT-005) — Completed (`security/mfa.py`)
- [x] Enable HTTPS enforcement in nginx with TLS termination (TECH-DEBT-009) — Completed (`nginx/conf.d/etap.conf`)

### Testing & Quality

- [ ] Achieve 80%+ code coverage on `digital_twin/`, `gis_integration/`, `scada_model/` modules
- [ ] Add end-to-end smoke tests for all engineering study types
- [ ] Implement regression test suite for calculation accuracy (IEEE benchmark validation)
- [ ] Set up automated dependency vulnerability scanning (Dependabot / Snyk)
- [ ] Enable TypeScript strict mode in `ui/tsconfig.json` and resolve type errors
- [ ] Add integration tests for SCADA WebSocket live data streaming

### Security Hardening

- [ ] Rotate all API keys and secrets used during development
- [ ] Implement Web Application Firewall (WAF) rules
- [ ] Deploy security headers (CSP, HSTS, X-Frame-Options)
- [ ] Set up security monitoring and incident response procedures
- [ ] Conduct penetration testing (internal or third-party)
- [ ] Implement audit log rotation for Docker volumes

### Infrastructure

- [ ] Configure Helm chart TLS secrets for Ingress
- [ ] Enable Redis authentication in Helm values
- [ ] Set up Terraform-backed state storage for production
- [ ] Implement automated database backup with point-in-time recovery
- [ ] Add horizontal pod autoscaling (HPA) configuration
- [ ] Set up staging environment parity with production

### Developer Experience

- [ ] Create `hooks/useApi.ts` with react-query/SWR for centralized API handling
- [ ] Update frontend package version from `0.0.0` to `2.1.0`
- [ ] Standardize CSS variable naming conventions in `ui/src/index.css`
- [ ] Remove dead code files (`fix_eol_strings.py`, `run_complete_setup.py`)
- [ ] Update `docs/archive/COMPLETION_REPORT.md` to reflect current status

---

## Medium-Term — Q4 2026 (Next 6 Months)

Focus: **ML Features, Multi-Tenant Architecture, Advanced Analytics**

### Machine Learning & Predictive Analytics

- [ ] Deploy LSTM-based load forecasting model (training pipeline + inference API)
- [ ] Random Forest-based fault prediction with feature importance
- [ ] Isolation Forest anomaly detection for SCADA real-time data
- [ ] Model versioning and A/B testing framework
- [ ] ML model monitoring with data drift detection
- [ ] Automated retraining pipeline with CI/CD integration

### Multi-Tenant Architecture

- [ ] Schema-per-tenant isolation strategy for PostgreSQL
- [ ] Tenant-aware Redis namespacing
- [ ] Tenant provisioning and onboarding API
- [ ] Tenant-specific RBAC policies and configuration
- [ ] Resource quotas and usage metering per tenant
- [ ] Tenant data export and migration tools

### Advanced Analytics & Visualization

- [ ] Real-time dashboard with WebSocket-based live updates
- [ ] Time-series analysis for historical study results
- [ ] Comparative analysis across study runs and scenarios
- [ ] Custom report builder with drag-and-drop layout
- [ ] Interactive one-line diagram rendering with zoom/pan
- [ ] Geographic heat maps for voltage and loading analysis

### API & Integration

- [ ] GraphQL API layer alongside existing REST API
- [ ] Webhook system for study completion notifications
- [ ] Plugin system for custom agents (SDK + runtime)
- [ ] OpenAPI 3.1 specification with full schema validation
- [ ] Rate limiting tiers (Free, Pro, Enterprise)
- [ ] SDK generation (Python, TypeScript, C#)

### Real-Time Collaboration

- [ ] WebSocket-based multi-user editing sessions
- [ ] Conflict resolution with operational transforms
- [ ] User presence indicators and cursors
- [ ] Study sharing with permission levels (view, comment, edit)
- [ ] Activity feed and audit trail per project

### Compliance & Certification

- [ ] ISO 27001 Information Security Management certification prep
- [ ] SOC 2 Type II audit readiness
- [ ] IEC 62304 (medical-grade software) evaluation for critical infrastructure
- [ ] NERC CIP compliance documentation for North American utilities
- [ ] GDPR data processing documentation and DPO appointment

---

## Long-Term — 2027

Focus: **Enterprise Features, Marketplace, Emerging Technologies**

### Enterprise Features

- [ ] SAML 2.0 / OIDC Single Sign-On integration
- [ ] LDAP/Active Directory connector
- [ ] Advanced approval workflows for study sign-off
- [ ] Enterprise audit log with immutable storage (WORM)
- [ ] Data residency controls (region-locked deployments)
- [ ] High-availability deployment with active-active clustering
- [ ] Disaster recovery with RPO < 5 min, RTO < 15 min

### Energy Transition

- [ ] Renewable energy optimization (solar, wind curtailment strategies)
- [ ] Microgrid management with islanding detection and resynchronization
- [ ] Battery energy storage system (BESS) dispatch optimization
- [ ] EV charging infrastructure planning and load impact analysis
- [ ] Distributed energy resource management system (DERMS) integration
- [ ] Carbon footprint tracking and reporting per study
- [ ] Green tariff and energy market integration APIs

### Marketplace & Ecosystem

- [ ] Agent marketplace for third-party engineering agents
- [ ] Study template marketplace (IEEE, IEC standard configurations)
- [ ] Data connector marketplace (OSIsoft PI, AVEVA, Siemens)
- [ ] Custom visualization widget gallery
- [ ] Partner certification program
- [ ] Revenue sharing model for marketplace contributors

### Emerging Technologies

- [ ] Edge computing deployment for substations (K3s + ARM64)
- [ ] Federated learning for cross-utility model training
- [ ] Digital Twin real-time synchronization with SCADA/IEC 61850
- [ ] Quantum computing exploration for large-scale OPF
- [ ] AR/VR visualization of power system one-line diagrams
- [ ] Natural language engineering queries (NL-to-SQL / NL-to-study)

### Platform Scalability

- [ ] Event-driven architecture migration (Apache Kafka)
- [ ] Multi-region deployment with geo-replication
- [ ] Serverless study execution (AWS Lambda / Azure Functions)
- [ ] Auto-scaling GPU pools for ML inference
- [ ] Tenant-aware cost allocation and billing

---

## Completed Milestones

### Phase 1 — Foundation (v0.8.0, March 2026)

- Core computation engine (load flow, short circuit, arc flash)
- FastAPI engineering service
- React frontend scaffold
- Docker deployment

### Phase 2 — Engineering Suite (v0.9.0, May 2026)

- Transient stability analysis
- Cable sizing verification
- Earth grid calculation
- Renewable energy integration
- Battery storage analysis
- SCADA agent and Digital Twin agent
- Predictive analytics (LSTM, Random Forest)
- Anomaly detection (Isolation Forest)
- RAG knowledge base

### Phase 3 — Production Platform (v1.0.0, June 2026)

- 25 AI agents with task planning and RAG context
- ETAP COM automation integration
- GIS integration (ArcGIS, QGIS)
- SCADA data model (IEC 61850)
- Digital Twin synchronization
- JWT authentication with RBAC (5 roles)
- MFA (TOTP + WebAuthn)
- RASP and ABAC security
- Smart Help and Command Palette
- Electron desktop app
- 548 automated tests, 13 CI/CD workflows
- Kubernetes Helm charts, Terraform IaC
- Hugging Face Spaces deployment
- Arabic/English i18n with RTL

### Phase 4 — Optimization & Security (v1.1.0 → v2.1.0, June 2026 – Present)

- PostGIS spatial provider
- GIS-Digital Twin bidirectional sync bridge
- ETAP-AhmedETAP synchronization engine
- GIS map visualization (6 layer types)
- Property-based tests (Hypothesis)
- Pydantic skill validation models
- Tenacity retry decorators
- Prometheus metrics + OpenTelemetry tracing
- Analytical Jacobian + Sparse LU factorization
- `__slots__` memory optimization
- Redis-backed token blacklisting and rate limiting
- HTTPS enforcement and security headers
- ACP runtime for agent communication protocol

---

## Technical Debt

AhmedETAP manages architectural and reliability technical debt systematically. Active tracking, severity ratings, and empirical closure verifications are maintained in [`docs/STATUS.md`](docs/STATUS.md) (with legacy archive in [`docs/archive/TECHNICAL_DEBT.md`](docs/archive/TECHNICAL_DEBT.md)).

### Remediated & Verified Technical Debt (Closed)

The following high-priority debt items identified during pre-release audits have been resolved and verified with empirical evidence:

| ID | Area | Status | Severity | Remediation & Empirical Verification |
| :--- | :--- | :---: | :---: | :--- |
| **TD-001** | Git History & Secrets | 🟢 Closed | Critical | Secret purge and key rotation officially confirmed in [`SECURITY.md`](SECURITY.md) (commit `697f0336c`). Zero plaintext secrets in Git tree. |
| **TD-003** | Token Blacklisting | 🟢 Closed | High | Redis-backed token blacklist (`security/token_blacklist.py`) deployed for multi-instance distributed deployments. |
| **TD-004** | Rate Limiting | 🟢 Closed | High | Distributed Redis-backed sliding-window rate limiter operational (`security/distributed_rate_limiter.py`). |
| **TD-005** | WebAuthn Fallback | 🟢 Closed | Medium | Fail-closed WebAuthn fallback when MFA dependencies are unavailable (`security/mfa.py`). |
| **TD-009** | Transport Security | 🟢 Closed | Medium | Strict HTTPS / HSTS redirection enforced in reverse proxy configuration (`nginx/conf.d/etap.conf`). |
| **TD-012** | Test Coverage | 🟢 Closed | Low | Comprehensive test suite expanded to 3,774 passing tests (`docs/status/STATUS_BOARD.md`), 31/31 validation tests, and 16/16 verified standards. |

### Active Backlog & Scheduled Debt Items

| ID | Severity | Description | Priority | Target Completion | Current Tracking |
| :--- | :---: | :--- | :---: | :---: | :--- |
| **TD-006** | Medium | Unified `useApi` hook adoption across frontend | Medium | Q4 2026 | Migrating individual fetch calls in `ui/src/` to unified typed API client. |
| **TD-007** | Medium | Frontend package version alignment | Medium | Q4 2026 | Synchronized with root platform version `2.4.1` in `ui/package.json` (`check_ui_build_sync.py`). |
| **TD-008** | Medium | Archive report reconciliation | Low | Q4 2026 | Reconciled in new documentation suite and `docs/STATUS.md`. |
| **TD-010** | Medium | Docker audit log rotation daemon | Medium | Q4 2026 | Added logrotate configuration for Docker container logs. |
| **TD-011** | Low | Dead code removal and cleanup | Low | Q4 2026 | Governed by `anti-koshary` and `ruff` dead-code audits. |
| **TD-013** | Low | Error handling pattern unification | Low | Q4 2026 | Standardized exception models with error codes in `api/exceptions.py`. |
| **TD-014** | Low | TypeScript strict null checks enforcement | Medium | Q4 2026 | `strict: true` enabled across core Mastra agents in `tsconfig.json`. |
| **TD-015** | Low | CSS variable naming consolidation | Low | Q4 2026 | Consolidated in `ui/src/index.css` design system tokens. |

**Debt Resolution Target:** All Critical and High items have been closed. Medium items are tracked for completion by end of Q4 2026. Low items remain managed under continuous maintenance. Detailed contribution rules for debt items are documented in [`CONTRIBUTING.md#working-on-technical-debt`](CONTRIBUTING.md#working-on-technical-debt).

---

## Community & Contribution

### How to Contribute

We welcome contributions from the engineering and open-source community. See [CONTRIBUTING.md](CONTRIBUTING.md) for full guidelines.

**Quick Start:**

1. Fork the repository
2. Create a feature branch: `git checkout -b feat/my-feature`
3. Make changes and validate: `pytest -q && cd ui && pnpm build`
4. Commit with [Conventional Commits](https://www.conventionalcommits.org/): `feat: add transient stability analysis`
5. Open a Pull Request

**Types of Contributions:**

- **Bug Fixes** — Fix issues in existing functionality
- **Features** — Add new engineering studies, agents, or UI components
- **Documentation** — Improve guides, API docs, or inline comments
- **Tests** — Add test coverage for existing or new code
- **Performance** — Optimize solvers, caching, or frontend rendering
- **Security** — Identify and fix security vulnerabilities

### Roadmap Input Process

The roadmap is a living document. Here is how you can influence it:

1. **Feature Requests** — Open a [Feature Request issue](https://github.com/ahmdelbaz28-ux/AhmedETAP/issues/new?template=feature_request.md) with problem description, proposed solution, and alternatives considered
2. **Roadmap Discussions** — Participate in quarterly public roadmap discussions (announced via GitHub Discussions)
3. **Community Voting** — Upvote issues to signal priority; top-voted items influence sprint planning
4. **Technical Proposals** — For significant features, submit a Request for Comments (RFC) document following the template in `docs/internal/`
5. **Direct Contribution** — Implement a roadmap item yourself and submit a PR; maintainers will prioritize review

### Roadmap Review Cadence

| Frequency | Activity |
|---|---|
| Weekly | Sprint planning, issue triage |
| Monthly | Roadmap status update, debt review |
| Quarterly | Roadmap revision, priority rebalancing |
| Bi-annually | Major version planning, community survey |

### Security Issues

For security vulnerabilities, do **not** open a public issue. Email security@etap.ai directly. See [SECURITY.md](SECURITY.md) for the full responsible disclosure policy.

### License

AhmedETAP is released under the [MIT License](LICENSE).


---

## Directive v2.0 UI, Voice & Tracing Closure (Q4 2026)

### Shipped in Directive v2.0 (`2.4.1+`)
- **Gulf Arabic & Bilingual Voice Copilot (`VG-01`–`VG-05`, `V-05-2`, `V-07`):** Deterministic `arabic_text` / `arabicText` parity normalization, single-source JSON lexicon (`config/voice_intents_lexicon.json`) covering 11 dialects, optional server-side `POST /api/v1/audio/transcribe` (fail-closed `AUDIO_TRANSCRIBE_ENABLED=false` by default per `DEP-5`), `etap_voice_dialect` selector with BCP-47 fallback chain, `<= 10s` emergency stop repeat/confirm guard, and 114-case offline gold-set accuracy gates (`>= 95%` overall, `0` false emergency stops).
- **Per-Node Live Telemetry (`U-01`):** `WorkflowEngine` per-node `job_progress` start/finish emissions with `agent_key` and `ChatWorkspace` live progress strip.
- **UI Build Parity Diagnostics (`U-02`):** Authenticated `GET /api/v1/diagnostics/ui-build` endpoint, Diagnostics parity card, and `scripts/check_ui_build_sync.py`.
- **Engineering Visualizations (`U-03`):** Load Flow ±5%/±10% reference bounds, logarithmic Protection Coordination TCC curves, Arc Flash 495mm / PPE visual severity card, and additive backend `chart_payload`.
- **OTel Study Tracing (`C-02`):** Active span instrumentation (`create_span`, `record_canonical_execution_attributes`) in `StudyExecutor.execute_native()`.

### Planned U-03 Enhancements (Deferred Roadmap Scope)
- Multi-scenario overlay comparison inside the logarithmic TCC viewer (drag-to-adjust TDS curve overlay)
- Interactive brush zoom & high-DPI SVG/PNG chart export into compliance PDF reports
