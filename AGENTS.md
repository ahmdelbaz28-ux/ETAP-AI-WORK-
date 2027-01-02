---
title: "AhmedETAP Agent Reference"
version: "2.1.0"
last_updated: "2026-10-19"
maintainer: "Eng. Ahmed Elbaz / Platform Core Team"
---

# AGENTS.md — AhmedETAP Agent Reference

This document describes every AI agent in the AhmedETAP, their capabilities, standards compliance, and the prompt loading system.

---

## 📋 Table of Contents

- [Agent Architecture](#agent-architecture)
- [Prompt Management System](#prompt-management-system)
  - [Prompt File Structure](#prompt-file-structure)
  - [Available Prompt Files](#available-prompt-files)
- [Mastra (TypeScript) Agents](#mastra-typescript-agents)
- [Python Agents](#python-agents)
- [Orchestrator](#orchestrator)
- [Adding a New Agent](#adding-a-new-agent)
- [Observability](#observability)
- [Chat-First Architecture & Rollout (v3.0)](#chat-first-architecture--rollout-v30)

---

## Agent Architecture

The platform uses a **dual-runtime architecture** comprising **27 canonical specialist agents (31 registered keys incl. 4 backward-compat aliases; 25 in the public AGENTS catalog)**[^1]:

1. **Mastra (TypeScript) Agents (11 agents)** — LLM-powered agents running in the Node.js runtime (`src/mastra/agents/`), handling user interaction, tool orchestration, and specialist routing.
2. **Python Agents (27 canonical keys, 30 registry keys)** — Computation-focused agents in the Python runtime (`agents/registry.py`), executing validated power-system calculations (Newton-Raphson, IEC 60909, IEEE 1584, etc.) conforming to 17 canonical `StudyType` members.

The **Engineering Service API** bridges both runtimes: Mastra agents call `POST /api/v1/studies/run` which dispatches to the appropriate Python agent via `engine/dispatch.py`.

[^1]: **Canonical Agent Architecture Footnote:** Canonical architecture defines **27 Canonical Specialist Agents** declared in [`agents/registry.py`](agents/registry.py) (`CANONICAL_AGENT_KEYS`), with 3 backward-compat aliases (`AGENT_KEY_ALIASES`: `harmonic`, `opf`, `protection`) yielding 30 registered keys, 17 canonical `StudyType` members in [`agents/models.py`](agents/models.py), and 11 Mastra TypeScript LLM agents in [`src/mastra/agents/`](src/mastra/agents/). Historical documentation references (19 in early 2026-06 snapshots, 24 in v2.1.0 drafts, 25 in legacy numbered `AGENTS.md` sections, or 31 in `PROJECT_INDEX.md` script indexing) reflect prior milestones or raw file counts before full registry consolidation.

---

## Prompt Management System

All agent prompts are managed through a **manifest-first fallback system**:

| Priority | Source | Configuration |
|----------|--------|---------------|
| 1 (highest) | **`prompts.json` manifest** | binds each handle to its canonical file (e.g. `etap_engineer_agent` → v2); consulted before filename patterns |
| 2 | **Local YAML files** | `prompts/*.yaml` filename-pattern fallback |
| 3 (lowest) | **Default prompt** | Generic engineering assistant prompt in `src/mastra/prompts.ts` |

Remote prompt overrides (Langfuse) apply only in the async loading path;
`get_system_prompt` is sync and YAML-only by design.

### Prompt File Structure

Each prompt YAML follows this schema:
```yaml
model: gpt-5.5
temperature: 0.2
messages:
  - role: system
    content: |
      Detailed system instructions...
  - role: user
    content: "{{input}}"
```

### Available Prompt Files

| File | Agent | Temperature |
|------|-------|-------------|
| `etap_engineer_agent_v2.yaml` | ETAP Engineer (canonical; `prompts.json` binds the `etap_engineer_agent` handle here) | 0.2 |
| `etap_engineer_agent.yaml` | ETAP Engineer (v1 — local-only legacy, not in manifest, never synced) | 0.2 |
| `etap_expert_agent.prompt.yaml` | ETAP Expert Skill | 0.2 |
| `etap_gui_agent.prompt.yaml` | ETAP GUI (CUA) | 0.2 |
| `load_flow_agent.prompt.yaml` | Load Flow | 0.2 |
| `short_circuit_agent.prompt.yaml` | Short Circuit | 0.2 |
| `arcflash_agent.prompt.yaml` | Arc Flash | 0.2 |
| `protection_agent.prompt.yaml` | Protection Coordination (primary) | 0.2 |
| `coordination_agent.prompt.yaml` | Protection Coordination (legacy alias handle — literal byte-copy) | 0.2 |
| `motor_starting_agent.prompt.yaml` | Motor Starting | 0.2 |
| `power_system_coordinator_agent.prompt.yaml` | Coordinator (router) | 0.2 |

| `goal_planner_agent.yaml` | Goal Planner | 0.7 |
| `weather_agent.prompt.yaml` | Weather | 0.2 |
| `stability_agent.prompt.yaml` | Stability | 0.2 |
| `cable_sizing_agent.prompt.yaml` | Cable Sizing | 0.2 |
| `earth_grid_agent.prompt.yaml` | Earth Grid | 0.2 |
| `renewable_agent.prompt.yaml` | Renewable | 0.2 |
| `battery_storage_agent.prompt.yaml` | BESS | 0.2 |
| `scada_agent.prompt.yaml` | SCADA | 0.2 |
| `digital_twin_agent.prompt.yaml` | Digital Twin | 0.2 |
| `harmonic_agent.prompt.yaml` | Harmonic | 0.2 |
| `opf_agent.prompt.yaml` | OPF | 0.2 |
| `validation_agent.prompt.yaml` | Validation | 0.2 |
| `anomaly_agent.prompt.yaml` | Anomaly | 0.2 |
| `report_agent.prompt.yaml` | Report | 0.3 |
| `predictive_agent.prompt.yaml` | Predictive | 0.2 |
| `code_guard_agent.prompt.yaml` | Code Guard | 0.1 |
| `qgis_agent.prompt.yaml` | GIS & Geospatial Integration (ArcGIS Pro / ArcGIS Online / QGIS) | 0.2 |
| `design_agent.prompt.yaml` | Generative Design | 0.2 |
| `fallback_agent.prompt.yaml` | Safety-net fallback | 0.2 |

---

## Mastra (TypeScript) Agents

### 1. ETAP Engineer Agent (`etap-engineer-agent`)
- **File**: `src/mastra/agents/etap-engineer-agent.ts`
- **Prompt**: `etap_engineer_agent` (manifest → `etap_engineer_agent_v2.yaml` local)
- **Tools**: `run_python`
- **Purpose**: General-purpose ETAP study assistant. Handles MV network analysis, protection coordination, arc flash queries.
- **Key Constraint**: MUST NOT guess values — all parameters must be provided by the user or extracted from ETAP project data.

### 2. Power System Coordinator Agent (`power-system-coordinator-agent`)
- **File**: `src/mastra/agents/power-system-coordinator-agent.ts`
- **Prompt**: `power_system_coordinator_agent` (manifest) / `power_system_coordinator_agent.prompt.yaml` (local)
- **Tools**: None (network agent — routes to sub-agents)
- **Sub-agents**: loadFlowAgent, shortCircuitAgent, protectionAgent, motorStartingAgent, arcFlashAgent, etapEngineerAgent, goalPlannerAgent
- **Purpose**: Triage and routing. Analyzes user requests and delegates to the appropriate specialist agent.
- **Routing Strategy**: Prefers the narrowest specialist that can safely answer the request.

### 3. Load Flow Agent (`load-flow-agent`)
- **File**: `src/mastra/agents/loadflow-agent.ts`
- **Prompt**: `load_flow_agent` (manifest) / `load_flow_agent.prompt.yaml` (local)
- **Tools**: `run_python`
- **Standard**: IEEE 3002.2
- **Purpose**: Newton-Raphson load flow analysis, voltage profile assessment, power loss calculation.
- **Key Constraint**: Flags overloaded lines and out-of-range voltages. Never guesses impedance values.

### 4. Short Circuit Agent (`short-circuit-agent`)
- **File**: `src/mastra/agents/shortcircuit-agent.ts`
- **Prompt**: `short_circuit_agent` (manifest) / `short_circuit_agent.prompt.yaml` (local)
- **Tools**: `run_python`
- **Standard**: IEC 60909
- **Purpose**: Fault current analysis (3-phase, SLG, LL, LLG), equipment rating verification.
- **Key Constraint**: Never guesses system impedances.

### 5. Arc Flash Agent (`arcflash-agent`)
- **File**: `src/mastra/agents/arcflash-agent.ts`
- **Prompt**: `arcflash_agent` (manifest → `arcflash_agent.prompt.yaml` local)
- **Tools**: `run_python`
- **Standard**: IEEE 1584
- **Purpose**: Incident energy calculation, arc flash boundary, PPE category determination.
- **Key Constraint**: MUST use Python tool for all calculations — no manual estimates.
- **Status**: **QUARANTINED** (`ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED`, review item 2 of the AI-layer remediation, 2026-12-29). The platform's arc flash engine is the simplified educational screening model (`NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL`); until the certified IEEE 1584-2018 model is implemented (reference cases + review by a human engineer) the agent explains the method and the required inputs but produces **no** incident-energy, boundary or PPE value, and `POST /api/v1/studies/run` rejects `arc_flash` with 403. Since 2027-01-02 the IEEE 1584-2018 incident-energy method is implemented through the vendored reference arcflash@2a4bd82 behind a closed feature flag; it opens only after a protection engineer's approval record (`docs/arc_flash/REFERENCE_PATH.md`), and its results carry no PPE category.

### 6. Protection Agent (`protection-agent`)
- **File**: `src/mastra/agents/protection-agent.ts`
- **Prompt**: `protection_agent` (manifest) / `protection_agent.prompt.yaml` (local)
- **Tools**: `run_python`
- **Standard**: IEC 60255
- **Purpose**: Relay coordination, time-current curve analysis, protection selectivity verification.
- **Key Constraint**: Never guesses relay curve characteristics.

### 7. Motor Starting Agent (`motorstarting-agent`)
- **File**: `src/mastra/agents/motorstarting-agent.ts`
- **Prompt**: `motor_starting_agent` (manifest) / `motor_starting_agent.prompt.yaml` (local)
- **Tools**: `run_python`
- **Standard**: IEEE 399
- **Purpose**: Motor starting current analysis, voltage dip assessment, acceleration risk evaluation.
- **Key Constraint**: Must evaluate voltage dip impact on adjacent loads.

### 8. Goal Planner Agent (`goal-planner-agent`)
- **File**: `src/mastra/agents/goal-planner-agent.ts`
- **Prompt**: `goal_planner_agent` (manifest) / `goal_planner_agent.yaml` (local)
- **Tools**: None (structured output via Zod schema)
- **Purpose**: Converts free-form user objectives into structured, prioritized task lists for specialist agents.

### 9. Weather Agent (`weather-agent`)
- **File**: `src/mastra/agents/weather-agent.ts`
- **Prompt**: `weather_agent` (manifest) / `weather_agent.prompt.yaml` (local)
- **Tools**: `weatherTool`
- **Purpose**: Weather data retrieval for renewable energy planning and outdoor work scheduling.

---

## Python Agents

All Python agents inherit from `BaseAgent` in `agents/orchestrator.py`.

### 10. Load Flow Agent (`LoadFlowAgent`)
- **File**: `agents/orchestrator.py`
- **StudyType**: `LOAD_FLOW`
- **Standard**: IEEE 3002.2
- **Engine**: Newton-Raphson solver (`load_flow/load_flow.py`)

### 11. Short Circuit Agent (`ShortCircuitAgent`)
- **File**: `agents/orchestrator.py`
- **StudyType**: `SHORT_CIRCUIT`
- **Standard**: IEC 60909
- **Engine**: `fault_analysis/fault.py`

### 12. Harmonic Analysis Agent (`HarmonicAnalysisAgent`)
- **File**: `agents/orchestrator.py`
- **StudyType**: `HARMONIC_ANALYSIS`
- **Standard**: IEEE 519
- **Engine**: `fault_analysis/harmonic_analysis.py`

### 13. Optimal Power Flow Agent (`OptimalPowerFlowAgent`)
- **File**: `agents/orchestrator.py`
- **StudyType**: `OPTIMAL_POWER_FLOW`
- **Engine**: `load_flow/optimal_power_flow.py`

### 14. Protection Coordination Agent (`ProtectionCoordinationAgent`)
- **File**: `agents/orchestrator.py`
- **StudyType**: `PROTECTION_COORDINATION`
- **Standard**: IEC 60255
- **Engine**: `coordination/coordination.py`

### 15. ETAP Execution Agent (`ETAPExecutionAgent`)
- **File**: `agents/orchestrator.py`
- **Engine**: `etap_integration/etap_com.py` (Windows-only COM automation)

### 16. Validation Agent (`ValidationAgent`)
- **File**: `agents/orchestrator.py`
- **Purpose**: Cross-checks results against first principles and standards compliance.

### 17. Report Generation Agent (`ReportGenerationAgent`)
- **File**: `agents/orchestrator.py`
- **Purpose**: PDF/DOCX/XLSX report compilation from study results.

### 18. Stability Agent (`StabilityAgent`)
- **File**: `agents/stability_agent.py`
- **StudyType**: `TRANSIENT_STABILITY`
- **Standard**: IEEE 399
- **Methods**: Swing equation (RK4), eigenvalue analysis, critical clearing time

### 19. Cable Sizing Agent (`CableSizingAgent`)
- **File**: `agents/cable_sizing_agent.py`
- **Standard**: IEC 60364
- **Methods**: Ampacity calculation, voltage drop verification

### 20. Earth Grid Agent (`EarthGridAgent`)
- **File**: `agents/earth_grid_agent.py`
- **Standard**: IEEE 80
- **Methods**: Mesh/step/touch voltage calculation

### 21. Renewable Energy Agent (`RenewableAgent`)
- **File**: `agents/renewable_agent.py`
- **Standard**: IEEE 1547
- **Methods**: Solar PV & wind integration analysis

### 22. Battery Storage Agent (`BatteryStorageAgent`)
- **File**: `agents/battery_storage_agent.py`
- **Standard**: IEC 62933
- **Methods**: BESS sizing & dispatch optimization

### 23. SCADA Agent (`SCADAAgent`)
- **File**: `agents/scada_agent.py`
- **Standard**: IEC 61850
- **Methods**: Real-time data model mapping, state estimation

### 24. Digital Twin Agent (`DigitalTwinAgent`)
- **File**: `agents/digital_twin_agent.py`
- **StudyType**: `digital_twin`
- **LifecycleStatus**: `PILOT` (Silent-Observer; no automated actuation)
- **Feature Flag**: `digital_twin` (Fail-closed via `is_strict_feature_enabled`)
- **Standards**: ISO 23247, IEC 63278, IEC 61850, ISO 15926, OPC UA (IEC 62541)
- **Engine**: State Store, Event Bus, Time Series Store (`digital_twin/time_series_store.py`), Topology Store (`digital_twin/topology_store.py`)
- **Thresholds**: MDI < 0.05 (Synchronized), MDI > 0.15 (Drift Warning & Human Calibration Suggestion). Staleness threshold > 30s (`STALE_DATA`).
- **Validation**: `docs/validation/digital_twin_validation.md`

### 25. ETAP Expert Skill Agent (`ETAPExpertAgent`)
- **File**: `agents/etap_expert_agent.py`
- **Skill knowledge base**: `skills/etap-expert.md` (4,400+ lines, loaded once at startup)
- **System prompt**: `skills/etap-ai-agent-system-prompt.md` + `prompts/etap_expert_agent.prompt.yaml`
- **Prompt Handle**: `etap_expert_agent`
- **Study Type**: `etap_expert` (callable via `POST /api/v1/studies/run`)
- **Workflow**: Mandatory 6-step process (PARSE → SEARCH → VALIDATE → SIMULATE → FORMAT → QA)
- **Response Formats**:
  - **Format A** (Complete): `✅ REQUEST ANALYSIS: COMPLETE` + INTERNAL SIMULATION + ETAP STEPS + VALIDATION
  - **Format B** (Incomplete): `⚠️ REQUEST ANALYSIS: INCOMPLETE` + 1-3 clarifying questions
  - **Format C** (Wrong): `❌ REQUEST ANALYSIS: INCORRECT APPROACH` + correction + education
  - **Format D** (ADMS/DER): `🔷 ADMS REQUEST ANALYSIS` + operational context + actions
- **Classification**: Rule-based, deterministic (no external LLM required)
- **Coverage**: All ETAP modules — Load Flow, Short Circuit, Arc Flash, Protection, ADMS, GIS, Renewables, Transients, Industrial, API
- **Standards**: IEEE 80/141/242/399/519/1547/1584, IEC 60909/61363/61660/61850/62351, NEC, NFPA 70E
- **Test Suite**: `tests/test_etap_expert_skill.py` (22 tests covering all 4 formats + workflow)

### 26. Generative Design Agent (`DesignAgent`)
- **File**: `agents/design_agent.py`
- **Prompt**: `design_agent` (manifest → `design_agent.prompt.yaml`)
- **StudyType**: `GENERATIVE_DESIGN`
- **Feature Flag**: `generative_design` (default `False` in `DEFAULT_FEATURE_FLAGS`, fail-closed)
- **Lifecycle Status**: `LifecycleStatus.PRODUCTION` (`production_supported=True`, `benchmark_status="VERIFIED_CROSS_AGENT"`, feature-flag gated)
- **Cross-Agent Validation**: Invokes `ShortCircuitAgent` (IEC 60909), `CableSizingAgent` (IEC 60364), and `ProtectionCoordinationAgent` (IEC 60255). The `ArcFlashAgent` cross-check is **not executed** while the simplified arc flash model is quarantined: `validations.arc_flash` reports `status: "blocked"` (`ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED`) and the check is listed under `validations.blocked_checks` — never counted as passed
- **Standards Referenced**: IEEE 141, IEEE 242, IEC 62271, IEC 60076, IEC 60364, IEC 60909, IEC 60255, IEEE 1584
- **Purpose**: Generative topology synthesis of substation Single-Line Diagrams (SLD), transformer sizing, switchgear rating, and protection scheme allocation from explicit user parameters with automated cross-agent engineering verification.
- **Honest Limits & Constraints**: Requires `pint>=0.24.4` and an explicit active `generative_design` feature flag; fails closed (`AgentStatus.FAILED` with `reason="flag_disabled"` / `FEATURE_FLAG_DISABLED`) whenever inactive. Does not directly mutate external ETAP desktop project files; outputs require human licensed P.E. review and engineering stamp prior to physical construction. See [`docs/CAPABILITY_TRUTH_MATRIX.md`](docs/CAPABILITY_TRUTH_MATRIX.md).

### 27. ETAP GUI Agent (`ETAPGUIAgent`)
- **File**: `agents/etap_gui_agent.py`
- **StudyType**: `ETAP_GUI`
- **Key**: `etap_gui`
- **Engine**: CUA Execution Engine (`agents/cua_executor.py`, `agents/browser_cua_executor.py`)
- **Purpose**: Computer-Use Agent (CUA) automation for interacting with graphical desktop ETAP and browser-based interfaces with kill-switch safeguards.

### 28. AhmedETAP Orchestration Agent (`AhmedETAPOrchestrationAgent`)
- **File**: `agents/ahmed_etap_orchestrator.py`
- **Key**: `ahmed_etap`
- **Purpose**: Autonomous end-to-end multi-agent study orchestrator, synthesizing results across load flow, short circuit, and protection into unified deliverables.

---

## Orchestrator

### Chief Engineering Orchestrator
- **File**: `agents/orchestrator.py`
- **Class**: `ChiefEngineeringOrchestrator`
- **Responsibilities**:
  - Task decomposition
  - Agent selection based on study type
  - Result aggregation
  - Validation pipeline execution
  - Error recovery

---

## Adding a New Agent

1. **Create prompt YAML**: Add `prompts/<agent_name>.prompt.yaml` with system instructions, standard references, and constraints
2. **Register in LangWatch**: ensure the handle exists in prompts.json; remote versioning is served by Langfuse
3. **Create Mastra agent**: Add `src/mastra/agents/<name>-agent.ts` following existing patterns
4. **Create Python agent**: Add class in `agents/` inheriting from `BaseAgent`
5. **Add to coordinator**: Register in `power-system-coordinator-agent.ts` (if LLM-routed) or in `ChiefEngineeringOrchestrator` (if computation-only)
6. **Add scenario test**: Create `tests/scenarios/test_<name>_scenario.py`
7. **Update AGENTS.md**: Document the new agent here

---

## Observability

LLM tracing is provided by **Langfuse** via `integrations/langfuse_integration.py`:
- **API Keys**: `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` environment variables
- **Endpoint**: `LANGFUSE_BASE_URL` (default: `https://cloud.langfuse.com`)
- A legacy fallback tracker (`integrations/n_integration.py`) is used when
  Langfuse keys are absent.
- `engineering_service.py` does NOT initialize any tracing provider at startup;
  instrumentation happens inside the integration modules on first use.
- **Prompt Versioning**: Langfuse manages remote prompt versions with rollback;
  local canonical versions are pinned by `prompts.json`.

---

## Chat-First Architecture & Rollout (v3.0)

AhmedETAP Chat-First v3.0 introduces a unified conversational engineering workspace with specialized agent panels, authoritative server-side streaming, and tool execution gateways.

- **Feature Flag**: `chat_first_ui`
- **Rollout Schedule**:
  - Phase 1 (Canary): Evaluated internally with admin allow-list.
  - Phase 2 (Telemetry Rollout): Verified circuit breakers and real-time streams.
  - Phase 3 (Full Rollout): Defined in `DEFAULT_FEATURE_FLAGS` with `enabled=true, rollout_percentage=100, status="ga"` (Activated: 2026-09-20).
- **Feature Flag Storage Precedence**:
  - Stored `.feature-flags.json` on disk takes strict precedence over code defaults in `DEFAULT_FEATURE_FLAGS` (`api/feature_flags.py:288-292` via `_load_flags`). Any newly configured rollout percentage or status in code becomes active in deployment only upon deployment with a synchronized stored flags file.
- **Grace Period / Legacy Exit**:
  - "استخدم الواجهة الكلاسيكية" (`onExitToLegacy` via `ChatWorkspace`) is preserved for 2 months to ensure operational transition for industrial users.
- **Fail-Closed Security**:
  - Tool execution requires explicit `source` provenance `{user_input, project_data:{ref}, computed:{taskId}, standard:{clause}}` (HTTP 422 on absence).
  - Dangerous system tools (`powershell-tool`, `node-tool`) are permanently blocked (HTTP 403 `HARD_DENIED`).
  - Dual-control Maker-Checker enforcement on critical actions (HTTP 403 `MAKER_CHECKER_VIOLATION`).
  - Tenant isolation enforced strictly via `CurrentUser.tenant_id`.

---

## Live ETAP Network Auto-Draw & SCADA/ADMS Integrations (v3.1)

Live drawing into ETAP DataHub etapAPI directly from existing SCADA/ADMS source projects (Zenon, project asset definitions, and CIM models).

### Integration Modules & Contracts

| Module | Files | Role & Standards | Feature Flag |
|--------|-------|------------------|--------------|
| **Zenon Raw Dump & Classifier** | `integrations/zenon_network_export/raw_dump.py`, `classifier.py`, `config/zenon_element_patterns.yaml` | Strict Pydantic models & classifier mapping authentic zenon variable dumps and screen elements into formal export contracts with zero guessing. | `zenon_import` (default: `False`) |
| **Zenon Network Export v1** | `integrations/zenon_network_export/contract.py`, `reader.py`, `mapping.py`, `config/zenon_field_mapping.yaml`, `scripts/zenon_export_collector.vba` | Strict Pydantic contract & reader for ABB/COPA-DATA zenon SCADA topology. Missing values flagged explicitly; zero guessing. | `zenon_import` (default: `False`) |
| **Zenon Live SCADA Values Integration** | `integrations/zenon_network_export/live_values.py`, `scada_protocols/config/scada.yaml` | Real-time telemetry enrichment (V/A/P/Q/status) via zenon Process Gateway. Fail-closed: unreachable servers report `BLOCKED` without halting import. | `zenon_live_values` (default: `False`) |
| **ETAP REST Draw Element Expansion** | `etap_integration/etap_rest.py` | Expanded `ElementKind` & `_REQUIRED_PROPS` for bus, transformer, breaker, line, cable, load, generator, motor, capacitor, reactor, switch, fuse, relay. | `etap_rest_draw` (default: `False`) |
| **Atomic Draw Plan Builder** | `etap_integration/draw_plan_builder.py` | Dependency ordering (buses → transformers → switchgear → lines/loads/generators), chunking `<= 50` items, pre-flight bus connectivity checks, atomic rollback across failed chunks via `delete_elements`. | `etap_rest_draw` |
| **Dual-Control Project Draw Endpoint** | `api/etap_draw.py` (`POST /api/v1/etap/draw/from-project`) | Maker-Checker gated endpoint creating bounded atomic multi-chunk `PendingAction`. Admin approval strictly required; `etap_draw` is excluded from self-confirmation (`SCADA_CUA_CONTROL_TOOLS`). | `etap_draw_full_network` (default: `False`) |
| **Operational Post-Draw Verifier** | `etap_integration/post_draw_verifier.py` | Dispatches Load Flow study to `etap_worker_service` and verifies bus voltages against baseline within declared tolerance (default 2.0%). Failures flagged explicitly; offline workers report `BLOCKED`. | — |
| **External ADMS Connectors (Abstract)** | `integrations/external_adms_connectors.py` | Abstract fail-closed interfaces for ArcFM / Feeder Services and Schneider Electric EcoStruxure ADMS / GRR. Proprietary contracts are not mocked; reports `BLOCKED`. | `arcfm_connector`, `adms_ecostruxure_connector` (default: `False`) |

> [!NOTE]
> **Dual-Control Security Constraint:** `etap_draw` is strictly a dual-control tool and is NOT included in `SCADA_CUA_CONTROL_TOOLS`. Self-approval of ETAP draw actions is permanently forbidden and rejected with HTTP 403 `MAKER_CHECKER_VIOLATION`.



