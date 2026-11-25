# RUNBOOK 02 — Short-Circuit Analysis (IEC 60909:2016)

**Standard:** IEC 60909-0:2016 (Short-circuit currents in three-phase a.c. systems)
**Engine:** `fault_analysis/fault.py` via `ShortCircuitAgent`

---

## 1. Supported Fault Types

| Fault Type | Code | Symmetrical / Sequence Network |
|---|---|---|
| **Three-Phase Symmetrical** | `3PH` | Positive-sequence network (`Z1`) only |
| **Single Line-to-Ground** | `SLG` | Series connection of `Z1 + Z2 + Z0 + 3*Zf` |
| **Line-to-Line** | `LL` | Parallel `Z1` and `Z2` (`Ia = -Ib`) |
| **Double Line-to-Ground** | `LLG` | `Z1` in series with `Z2 || (Z0 + 3*Zf)` |

---

## 2. Mandatory Inputs

- Voltage factor `c_max` (`1.10` for max fault, `1.05` for LV > 1 kV, `1.00` for min fault per IEC 60909 Table 1).
- Positive, negative, and zero-sequence impedances (`R1, X1, R2, X2, R0, X0`) for all sources, transformers (including vector group & neutral grounding), and lines.
- Subtransient reactance `X''d` for synchronous machines and locked-rotor impedance for induction motors.

---

## 3. Breaking & Peak Withstand Verification

1. **Initial Symmetrical Short-Circuit Current (`Ik''`):** Compare against switchgear rated short-circuit breaking current (`Isc`). Pass criterion: `Ik'' <= 0.85 * Isc` (recommended 15% safety margin) and strictly `Ik'' <= Isc`.
2. **Peak Short-Circuit Current (`ip`):** Calculated as `ip = κ * √2 * Ik''` where `κ = 1.02 + 0.98 * exp(-3 * R/X)`. Verify `ip <= I_peak_withstand` of busbars and circuit breakers.
3. **Thermal Equivalent Current (`Ith`):** Verify `Ith^2 * t_k <= (I_cw)^2 * 1s` for cable and switchgear short-time withstand.
