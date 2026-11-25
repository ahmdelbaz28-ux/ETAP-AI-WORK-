# RUNBOOK 04 — Protection Coordination (IEC 60255 & IEEE 242)

**Standards:** IEC 60255-151 (Measuring relays and protection equipment) & IEEE Std 242 (Buff Book — Protection and Coordination of Industrial and Commercial Power Systems)
**Engine:** `coordination/coordination.py` via `ProtectionCoordinationAgent`

---

## 1. Time-Current Curve (TCC) Coordination Principles

1. **Selectivity:** Only the protective device immediately upstream of the fault shall trip, minimizing outage scope.
2. **IEC 60255 Standard Inverse Curves:**
   - Standard Inverse (SI): `t = TMS * 0.14 / ((I/Is)^0.02 - 1)`
   - Very Inverse (VI): `t = TMS * 13.5 / ((I/Is) - 1)`
   - Extremely Inverse (EI): `t = TMS * 80 / ((I/Is)^2 - 1)`

---

## 2. Grading Margin (Coordination Time Interval — CTI)

- **Target Grading Margin:** **200 ms to 300 ms** between downstream and upstream relay/breaker curves across the full fault current range (`I_min` to `I_max_3PH`).
- **Breakdown of 200–300 ms Margin:**
  - Downstream breaker interrupting time (~50–80 ms)
  - Relay overtravel / reset time (~30–50 ms)
  - CT & relay tolerance margin (~50–80 ms)
  - Safety buffer (~50–90 ms)

---

## 3. CT Saturation Avoidance

- Verify CT knee-point voltage `Vk >= I_max_fault * (R_ct + R_lead + R_relay) * K_al` (accuracy limit factor).
- Ensure instantaneous (`50` / `I>>`) pickup is set above downstream transformer inrush and below minimum busbar fault current where possible, or graded with a short time delay (`50TD`) to prevent nuisance tripping during CT transient saturation.
