# RUNBOOK 03 — Arc Flash Hazard Assessment (IEEE 1584-2018 & NFPA 70E)

**Standards:** IEEE Std 1584-2018 (Guide for Performing Arc-Flash Hazard Calculations) & NFPA 70E (Standard for Electrical Safety in the Workplace)
**Engine:** `fault_analysis/arc_flash_engine.py` via `ArcFlashAgent`

---

## 1. Mandatory Inputs & Electrode Configurations

- **System Voltage (`V`):** `0.208 kV` to `15 kV` (IEEE 1584-2018 empirical range).
- **Bolted Fault Current (`Ibf`):** 3-phase RMS symmetrical current from IEC 60909 / ANSI study.
- **Arcing Duration (`t_arc`):** Total clearing time from upstream protective device TCC curve (including breaker opening time).
- **Working Distance (`D`):** Default `457 mm` (18 in) for LV/MV switchgear, `914 mm` (36 in) for MV/HV equipment.
- **Electrode Configuration:** `VCB` (Vertical Conductors in Box), `VCBB` (Vertical with Barrier), `HCB` (Horizontal in Box), `VOA`, `HOA`.

---

## 2. Outputs: Incident Energy, AFB & PPE Categories

- **Incident Energy (`E`, cal/cm²):** Calculated per IEEE 1584-2018 intermediate & final equations at working distance `D`.
- **Arc Flash Boundary (`AFB`, mm):** Distance at which incident energy equals `1.2 cal/cm²` (onset of second-degree burn).
- **PPE Category Mapping (NFPA 70E):**
  - `<= 1.2 cal/cm²`: Category 0 (No arc-rated PPE required)
  - `> 1.2 to 4 cal/cm²`: Category 1 (Min `4 cal/cm²` arc-rated clothing)
  - `> 4 to 8 cal/cm²`: Category 2 (Min `8 cal/cm²`)
  - `> 8 to 25 cal/cm²`: Category 3 (Min `25 cal/cm²`)
  - `> 25 to 40 cal/cm²`: Category 4 (Min `40 cal/cm²`)
  - `> 40 cal/cm²`: **DANGER** — De-energize before working; no PPE rated for live work.

---

## 3. Life-Safety & P.E. Stamp Requirement

All Arc Flash outputs MUST carry the IEEE 1584-2018 / NFPA 70E legal disclaimer and require formal review and physical stamp by a licensed Professional Engineer (`PEStampRecord`) prior to field label printing or PPE selection.
