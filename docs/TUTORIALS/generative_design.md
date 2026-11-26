---
title: "Tutorial: Generative Substation & Feeder Design Workflow"
version: "2.4.0"
last_updated: "2026-11-26"
maintainer: "Eng. Ahmed Elbaz / Platform Core Team"
---

# Generative Substation & Feeder Design (`DesignAgent`)

`DesignAgent` (`generative_design`) synthesizes distribution substation Single-Line Diagram (SLD) topologies, transformer MVA ratings, IEC 62271 switchgear ratings, IEC 60255 protection schemes, and runs a real four-stage cross-agent engineering validation pipeline.

## 1. Governing Standards

- **IEEE 141** (Red Book): Industrial power distribution design
- **IEEE 242** (Buff Book) & **IEC 60255**: Relay coordination & TCC selectivity
- **IEC 60076-5**: Power transformer MVA and impedance classes
- **IEC 62271-100**: Switchgear continuous and short-circuit breaking ratings
- **IEC 60909**: Prospective short-circuit currents
- **IEC 60364-5-52**: Feeder cable ampacity, voltage drop, and thermal short-circuit rating
- **IEEE 1584 / NFPA 70E**: Arc flash screening (PE stamp mandatory before PPE labeling)

## 2. Fail-Closed Governance & Zero Guessing

1. **Feature Flag Gate:** `generative_design` must be enabled (`PUT /api/v1/feature-flags/generative_design` or `FEATURE_FLAG_GENERATIVE_DESIGN=true`). When disabled, execution fails closed with `reason: "flag_disabled"`.
2. **Mandatory Inputs:** `primary_voltage_kv`, `secondary_voltage_kv`, and `total_load_mva` are strictly required. Missing inputs return `FAILED` / `Format B` disambiguation with explicit `missing_fields`.

## 3. Unified Chat Usage

In `ChatWorkspace`:

```text
صمم محطة توزيع 132/33 kV بحمل 40 MVA، N-1 redundancy، 4 فيدرات، growth margin 20%
```

If mandatory voltage or load values are omitted, the unified chat stream returns a **Format B** `DisambiguationRequest` asking for the missing parameters without guessing.

## 4. Python / REST API Usage

```python
from agents.design_agent import DesignAgent
from agents.models import EngineeringTask, StudyType

agent = DesignAgent()
task = EngineeringTask(
    task_id="substation_001",
    description="132/33 kV 40 MVA N-1 distribution substation",
    study_types=[StudyType.GENERATIVE_DESIGN],
    parameters={
        "primary_voltage_kv": 132.0,
        "secondary_voltage_kv": 33.0,
        "total_load_mva": 40.0,
        "redundancy": "N-1",
        "num_feeders": 4,
        "growth_margin_pct": 20.0,
    },
)
result = await agent.execute(task)
print(result.data["summary"])
print(result.data["validations"])
```

## 5. Cross-Agent Validation Outputs

`result.data["validations"]` contains deterministic outputs from:
1. `short_circuit` (`ShortCircuitAgent`): Prospective 3-phase fault current (`kA`) & breaking rating selection.
2. `arc_flash` (`ArcFlashAgent`): Incident energy (`cal/cm²`), arc boundary (`mm`), and PPE category.
3. `cable_sizing` (`CableSizingAgent`): Recommended IEC 60364 conductor size (`mm²`), derated ampacity, and voltage drop (`%`).
4. `protection_coordination` (`ProtectionCoordinationAgent`): IEC 60255 Feeder vs Incomer grading result.
5. `earth_grid` (`EarthGridAgent`): Executed when `soil_resistivity_ohm_m`, `grid_length_m`, and `grid_width_m` are provided; otherwise reports `skipped_missing_site_inputs`.
