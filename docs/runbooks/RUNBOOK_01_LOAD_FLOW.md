# RUNBOOK 01 — Load Flow Study (IEEE 3002.7)

**Standard:** IEEE Std 3002.7 (Recommended Practice for Conducting Load-Flow Studies and Analysis of Industrial and Commercial Power Systems)
**Engine:** Newton-Raphson Solver (`load_flow/load_flow.py`) via `LoadFlowAgent`

---

## 1. Mandatory Inputs (Zero-Guessing Policy)

All parameters must be explicitly supplied by the user or loaded from an authoritative project `system_config`. Missing values fail closed (`INSUFFICIENT_DATA`).

| Component | Required Fields | Units |
|---|---|---|
| **Swing (Slack) Bus** | `id`, `nominal_kv`, `voltage_pu` (magnitude), `angle_deg` (reference = 0°) | kV, pu, deg |
| **PV (Generator) Buses** | `id`, `nominal_kv`, `p_gen_mw`, `v_set_pu`, `q_min_mvar`, `q_max_mvar` | kV, MW, pu, MVAr |
| **PQ (Load) Buses** | `id`, `nominal_kv`, `p_load_mw`, `q_load_mvar` | kV, MW, MVAr |
| **Lines / Cables** | `from_bus`, `to_bus`, `r_ohm` (or `r_pu`), `x_ohm` (or `x_pu`), `b_pu`, `ampacity_a` | Ω / pu, A |
| **Transformers** | `from_bus`, `to_bus`, `rating_mva`, `z_percent`, `x_r_ratio`, `tap_ratio` | MVA, %, ratio |

---

## 2. Acceptance Criteria

- **Convergence:** Maximum power mismatch `max(|ΔP|, |ΔQ|) < 1e-6` pu within `max_iterations` (default `50`).
- **Bus Voltage Profile:** Normal operating band `0.95 pu <= V <= 1.05 pu` (ANSI C84.1 Range A).
- **Thermal Loading:** Branch current `I <= 100%` rated ampacity / MVA.

---

## 3. Divergence Troubleshooting & Newton-Raphson Tuning

1. **Missing or Isolated Island:** Verify every bus has a topological path to the Swing Bus (`connected_components == 1`).
2. **Ill-Conditioned / High R/X Ratio Feeders:** Reduce step damping or initialize flat start (`V = 1.0 pu, θ = 0°`) and increase `max_iterations` to `100`.
3. **Reactive Power Limit Hit (PV → PQ Switching):** Check generator `q_min_mvar` / `q_max_mvar` bounds; excessive reactive demand collapses bus voltage.
4. **Zero-Impedance Branch:** Replace near-zero `Z < 1e-5 pu` ties with a closed breaker/bus coupler or increase tolerance slightly only with engineering justification.
