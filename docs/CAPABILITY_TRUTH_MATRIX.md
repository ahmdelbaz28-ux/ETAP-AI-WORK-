# AhmedETAP Capability Truth Matrix

> **Auto-generated from authoritative code registries** (`engine/capability_registry.py`, `api/feature_flags.py`, `api/shared_handlers.py`) via `scripts/gen_capability_matrix.py`.
> Verified against commit state via `tests/test_capability_matrix_sync.py`. Do not hand-edit.

## Summary Counts

| Metric | Count |
|--------|-------|
| Total Registered Capabilities | 33 |
| Production (Always-On / Unflagged) | 12 |
| Production (Feature-Flag Controlled) | 10 |
| Pilot / Experimental | 9 |
| Disabled | 0 |
| Internal Only | 2 |
| Hard-Gated Capability Keys (`GATED_CAPABILITY_KEYS`) | 5 |
| Public `AGENTS` Catalog Entries | 25 |

## Registered Capabilities (`CapabilityRegistry`)

| Capability ID | Lifecycle | Feature Flag | Default Flag Enabled | Executor Kind | Production Supported | Benchmark Status |
|---------------|-----------|--------------|----------------------|---------------|----------------------|------------------|
| `ahmed_etap_orchestration` | `pilot` *(hard-gated)* | `ahmed_etap_orchestration` | `False` | `composite` | `False` | `PENDING` |
| `anomaly` | `internal` | `—` | N/A (always on) | `agent` | `False` | `NONE` |
| `arc_flash` | `production` | `arc_flash` | `True` | `native` | `True` | `VERIFIED_BENCHMARK` |
| `AUTOCAD_DRAWING` | `pilot` | `—` | N/A (always on) | `agent` | `False` | `PILOT_CANONICAL` |
| `battery_storage` | `production` | `battery_storage` | `True` | `agent` | `True` | `VERIFIED_BENCHMARK` |
| `BIM_REVIT_EXPORT` | `production` | `—` | N/A (always on) | `agent` | `True` | `VERIFIED_CANONICAL` |
| `breaker_duty` | `pilot` | `breaker_duty` | `False` | `external_service` | `False` | `VERIFIED_CANONICAL` |
| `cable_sizing` | `production` | `cable_sizing` | `True` | `agent` | `True` | `VERIFIED_BENCHMARK` |
| `CAD_SLD_DXF_EXPORT` | `production` | `—` | N/A (always on) | `agent` | `True` | `VERIFIED_CANONICAL` |
| `code_guard` | `production` | `—` | N/A (always on) | `agent` | `True` | `VERIFIED_CANONICAL` |
| `digital_twin` | `pilot` *(hard-gated)* | `digital_twin` | `False` | `agent` | `False` | `NONE` |
| `earth_grid` | `production` | `earth_grid` | `True` | `agent` | `True` | `VERIFIED_BENCHMARK` |
| `etap_execution` | `production` | `—` | N/A (always on) | `etap` | `True` | `VERIFIED_CANONICAL` |
| `etap_expert` | `production` | `—` | N/A (always on) | `agent` | `True` | `VERIFIED_EXPERT_KB` |
| `etap_gui` | `pilot` *(hard-gated)* | `etap_gui` | `False` | `agent` | `False` | `PENDING` |
| `generative_design` | `production` | `generative_design` | `False` | `agent` | `True` | `VERIFIED_CROSS_AGENT` |
| `goal_planner` | `production` | `—` | N/A (always on) | `agent` | `True` | `VERIFIED_CANONICAL` |
| `harmonic_analysis` | `production` | `harmonic_analysis` | `True` | `agent` | `True` | `VERIFIED_BENCHMARK` |
| `load_flow` | `production` | `—` | N/A (always on) | `native` | `True` | `VERIFIED_BENCHMARK` |
| `motor_starting` | `production` | `motor_starting` | `True` | `agent` | `True` | `VERIFIED_BENCHMARK` |
| `optimal_power_flow` | `production` | `optimal_power_flow` | `True` | `agent` | `True` | `VERIFIED_BENCHMARK` |
| `optimization` | `pilot` | `optimization` | `False` | `agent` | `False` | `PENDING` |
| `predictive` | `internal` | `—` | N/A (always on) | `agent` | `False` | `NONE` |
| `protection_coordination` | `production` | `—` | N/A (always on) | `native` | `True` | `VERIFIED_BENCHMARK` |
| `renewable_integration` | `production` | `renewable_integration` | `True` | `agent` | `True` | `VERIFIED_BENCHMARK` |
| `report` | `production` | `—` | N/A (always on) | `agent` | `True` | `VERIFIED_CANONICAL` |
| `REVIT_SYNC` | `pilot` | `—` | N/A (always on) | `agent` | `False` | `PILOT_CANONICAL` |
| `scada` | `pilot` *(hard-gated)* | `scada` | `False` | `agent` | `False` | `PENDING` |
| `short_circuit` | `production` | `—` | N/A (always on) | `native` | `True` | `VERIFIED_BENCHMARK` |
| `transient_stability` | `production` | `transient_stability` | `True` | `agent` | `True` | `VERIFIED_BENCHMARK` |
| `unbalanced_load_flow` | `production` | `—` | N/A (always on) | `native` | `True` | `VERIFIED_BENCHMARK` |
| `validation` | `production` | `—` | N/A (always on) | `agent` | `True` | `VERIFIED_CANONICAL` |
| `weather` | `pilot` | `—` | N/A (always on) | `agent` | `False` | `PENDING` |

## Public `AGENTS` Catalog Status (`api/shared_handlers.py`)

| Catalog ID | Name | Standard Scope | Default Catalog Status |
|------------|------|----------------|------------------------|
| `load-flow-agent` | Load Flow Agent | IEEE 3002.2 | `active` |
| `short-circuit-agent` | Short Circuit Agent | IEC 60909 | `active` |
| `arcflash-agent` | Arc Flash Agent | IEEE 1584 | `active` |
| `protection-agent` | Protection Agent | IEC 60255 | `active` |
| `motorstarting-agent` | Motor Starting Agent | IEEE 399 | `active` |
| `stability-agent` | Stability Agent | IEEE 399 | `active` |
| `harmonic-agent` | Harmonic Analysis Agent | IEEE 519 | `active` |
| `cable-sizing-agent` | Cable Sizing Agent | IEC 60364 | `active` |
| `earth-grid-agent` | Earth Grid Agent | IEEE 80 | `active` |
| `opf-agent` | Optimal Power Flow Agent | IEEE 3002.2 | `active` |
| `renewable-agent` | Renewable Energy Agent | IEEE 1547 | `active` |
| `battery-storage-agent` | Battery Storage Agent | IEC 62933 | `active` |
| `scada-agent` | SCADA Agent | IEC 61850 | `pilot-gated` |
| `digital-twin-agent` | Digital Twin Agent | IEC 61970 | `pilot-gated` |
| `predictive-agent` | Predictive Maintenance | ISO 13381 | `beta` |
| `anomaly-agent` | Anomaly Detection Agent | IEEE 1159 | `beta` |
| `coordination-agent` | Coordination Agent | IEC 60255 | `beta` |
| `report-agent` | Report Generation Agent | IEEE 3002.2 | `active` |
| `validation-agent` | Validation Agent | IEC 60038 | `active` |
| `etap-engineer-agent` | ETAP Engineer Agent | ETAP Manual | `active` |
| `goal-planner-agent` | Goal Planner Agent | Internal | `beta` |
| `weather-agent` | Weather Agent | IEC 60721 | `beta` |
| `power-system-coordinator` | Power System Coordinator | All | `active` |
| `etap-expert-agent` | ETAP Expert Skill Agent | IEEE/IEC/NEC/NFPA (all) | `active` |
| `etap-gui-agent` | ETAP GUI Agent (Computer Use Agent) | Safety + Audit | `pilot-gated` |
