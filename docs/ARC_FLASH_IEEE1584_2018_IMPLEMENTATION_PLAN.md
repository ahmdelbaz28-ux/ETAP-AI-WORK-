# Arc Flash — IEEE 1584-2018 implementation plan (blocked, not enabled)

> **Status: محجوب (blocked).** No arc flash result leaves the platform today and nothing in this plan
> changes that. The quarantine stays until the two conditions the owner set are met:
> the licensed IEEE 1584-2018 text is available to the team **and** a qualified engineer has
> reviewed the implementation against it. No value, approval or reviewer is invented here.
>
> Owner round 2027-01-01, item 11. Written from the code as it is on `main`; every claim below names
> the file it comes from.

## 1. Where the block is today

| Layer | What it does | File |
|---|---|---|
| Policy (single source) | `ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED`; `assert_arc_flash_allowed`, `arc_flash_blocked_result`, `is_simplified_arc_flash_payload`, `without_arc_flash` | `engine/arc_flash_policy.py` |
| Chat tools / numeric verifier | every arc-flash study type returns the blocked result; persisted arc-flash rows are never served | `api/chat_trust.py` (`_get_study_results`, tool dispatch) |
| Reports (PDF / Excel) | "WITHHELD — certified model pending"; no incident energy, boundary or PPE line | `api/services/export_generator.py` (`ARC_FLASH_WITHHELD_*`) |
| PE stamp | arc flash is excluded from what may be stamped | `api/pe_stamp.py` |
| Study API / agents / design cross-check | all ask the policy first | listed in the module docstring of `engine/arc_flash_policy.py` |

Tests that pin the block: `tests/test_arc_flash_simplified_block.py`,
`tests/test_arc_flash_honesty_gate.py`, `tests/test_arc_flash_remediation_p0.py`,
`tests/test_arc_flash_single_engine.py`, `tests/test_arc_flash_unification_regression.py`.
The feature flag `arc_flash` (`api/feature_flags.py`, status `ga`) gates the screening capability
only; it cannot release a withheld value.

## 2. What already exists (and how far it is from the standard)

- `fault_analysis/arc_flash_engine.py` — `ArcFlashEngine.calculate(voltage_kv, bolted_fault_current_ka,
  arc_duration_sec, working_distance_mm, electrode_config, enclosure_type, enclosure_width_mm…, arc_gap_mm)`
  with `calculate_arc_current` and `calculate_incident_energy`, described in the code as the IEEE 1584-2018
  equations. Default working distance 610 mm (24 in), enclosure reference 508 mm (20 in).
- `fault_analysis/ieee1584_database.py` — `DEFAULT_GAP_MM` ("per Table 8" in the code): 25 mm low voltage,
  152.4 mm medium voltage, every electrode configuration; result default working distance 457 mm (18 in).
- `fault_analysis/arc_flash_labels.py` — label spec; PPE category determination is fail-closed.
- `tests/gold_cases/ieee1584_st_published.json` — five cases ST-1 … ST-5 with "published" values.
- `tests/test_arcflash_1584_st_cases.py` — runs the five cases with tolerances of 5 % (arc current,
  reduced arc current) and 15 % (incident energy); the arc-flash boundary is only checked to be positive.

Measured on 2027-01-01 with the engine as it is (inputs of the five cases, default gap of the voltage class):

| case | V (kV) | I"k (kA) | t (s) | WD (mm) | electrodes / enclosure | I_arc calc / published (kA) | IE calc / published (cal/cm²) | AFB calc / published (mm) |
|---|---|---|---|---|---|---|---|---|
| ST-1 | 0.48 | 20 | 0.1 | 457 | VCB / box | 17.51 / 17.51 | 0.65 / 0.67 | 248 / 255 |
| ST-2 | 0.48 | 40 | 0.05 | 457 | VCBB / box | 31.44 / 31.44 | 0.26 / 0.26 | 83 / 86 |
| ST-3 | 4.16 | 25 | 0.15 | 914 | VCB / box | 25.00 / 25.00 | 0.45 / 0.46 | 340 / 348 |
| ST-4 | 13.8 | 20 | 0.1 | 914 | HCB / box | 20.00 / 20.00 | 0.31 / 0.32 | 219 / 224 |
| ST-5 | 0.48 | 15 | 0.2 | 457 | VOA / open | 13.28 / 13.28 | 1.40 / 1.44 | 532 / 548 |

What this shows:

1. Incident energy is 3–3.5 % low and the boundary about 3 % low in every case — a systematic offset,
   not noise. The 15 % tolerance hides it. A certified model must reproduce the reference values to
   their printed rounding; an engineer has to find the term that differs (the engine logs that it
   *clamps* the arcing current to the bolted fault current in ST-3 and ST-4 — the published arc current
   equals the bolted current there, so the match may be an artefact of the clamp, not of the equation).
2. **The provenance of the five "published" values is not established.** The test docstring and
   `docs/STANDARDS_COMPLIANCE_MATRIX.md` call them Annex D cases, but each record in the gold file says
   `standard_ref: "Regression Snapshot Case … (internal code snapshot, not certified Annex D)"`.
   They cannot serve as certification cases until an engineer transcribes the standard's worked
   examples from the licensed text and confirms or replaces them.

## 3. Inputs the implementation needs

Per calculation (the engine's own signature; names as in the code):

| input | unit | source in the platform | note |
|---|---|---|---|
| `voltage_kv` | kV | project bus data | — |
| `bolted_fault_current_ka` | kA | short-circuit study (IEC 60909 engine) | three-phase bolted fault at the equipment |
| `arc_duration_sec` | s | protection coordination (clearing time upstream) | **not** an arc-flash output; must come with its origin |
| `working_distance_mm` | mm | user / engineer input | two defaults exist in the code (457 and 610 mm) — see §6 |
| `electrode_config` | VCB, VCBB, HCB, VOA, HOA | engineer input | rejected when missing or unknown |
| `enclosure_type` + dimensions | box / open, mm | engineer input | reference 508 mm cube in the engine |
| `arc_gap_mm` | mm | engineer input, or `DEFAULT_GAP_MM` by voltage class | the default table is one of the values listed as «بانتظار مهندس» in `config/normative_reference_values.json` |

Out-of-range inputs: the gold file carries `is_out_of_bounds`; a certified model must define the
validity range from the standard and refuse outside it (fail closed), never extrapolate.

## 4. Reference cases

1. Transcribe the worked examples of the licensed IEEE 1584-2018 (engineer) into
   `tests/gold_cases/ieee1584_st_published.json` with, per case, the clause/table the values come from.
2. Keep the five current records as *regression snapshots* (their own `standard_ref` says so), not as
   certification cases.
3. Add cases that cover each electrode configuration, open and box enclosures, the LV and MV ranges,
   and at least one input outside the validity range (expected: refusal).
4. Acceptance for certification: every value equal to the reference at the reference's printed
   rounding; no percentage tolerance.

## 5. Work plan (in order; each step is a small PR with a failing test first)

| # | step | done when |
|---|---|---|
| 1 | Engineer confirms the provenance of ST-1…ST-5 or replaces them from the licensed text | every gold record carries a clause reference |
| 2 | Resolve the systematic 3 % offset (energy and boundary) and the arcing-current clamp | the five cases match at printed rounding |
| 3 | Validity range and refusal outside it | an out-of-range input returns no value (test) |
| 4 | Constants with provenance: gap table, enclosure reference, distance exponents and coefficients moved to reviewed data with source + edition | each constant names its clause; normative values go through `config/normative_reference_values.json` with `reviewed_by` / `reviewed_on` |
| 5 | Independent review by a qualified electrical engineer against the licensed standard | a signed review record (name, date, standard edition) is attached to the PR |
| 6 | Only then: lift the quarantine in `engine/arc_flash_policy.py` behind a flag, with the review record referenced in the code | block tests inverted one by one; reports, chat and stamp show the values with their source label |
| 7 | Labels: PPE category from the licensed NFPA 70E table, engineer-reviewed | label tests pass with the table's provenance |

Rollback at every step: the quarantine in `engine/arc_flash_policy.py` is the single switch; reverting
step 6 re-blocks every path at once.

## 6. Open questions for the engineer (not decided here)

- Which working-distance default is intended — 457 mm (`fault_analysis/ieee1584_database.py`) or
  610 mm (`fault_analysis/arc_flash_engine.py`) — and is either normative?
- Is the arcing-current clamp to the bolted fault current part of the method or a numerical guard?
- Which enclosure dimensions and gap table apply for each voltage class (clause references)?
- Which clearing-time source the platform may use for `arc_duration_sec`.

## 7. What the owner must provide

1. The licensed IEEE 1584-2018 text (and NFPA 70E for labels) — not available to the agent.
2. A qualified engineer for steps 1, 4, 5 and 7.
