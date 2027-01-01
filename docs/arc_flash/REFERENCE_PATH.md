# Arc flash — the IEEE 1584-2018 reference path and its gate

Owner round 4 (2027-01-01). This note describes how the platform's arc flash calculation is
replaced by the IEEE 1584-2018 reference, what opens it, and what each path does while it is
closed.

## What is calculated

* The calculation is the vendored reference `third_party/arcflash` (github.com/LiaungYip/arcflash
  at `2a4bd82`, MIT — see `third_party/arcflash/PROVENANCE.md`), called only through the strict
  binding layer `fault_analysis/arc_flash_ieee1584.py`.
* Both arcing-current cases are calculated (full current and reduced current); each gets its own
  clearing time, read from a protective-device time-current curve or given by the user; the case
  with the higher incident energy governs.
* Only incident energy and arc flash boundary come out. **No PPE category is derived or mixed in**
  anywhere on this path (results, reports, labels, stamp).
* Reproduced and tested: every intermediate and final value of Annex D.1 and D.2
  (`tests/test_arc_flash_ieee1584_binding.py`) and all 144,000 rows of the official spreadsheet
  matrix — 105,120 computed with no relative difference above 0.1 %, 38,880 refused because the
  enclosure width is below four times the gap (`tests/test_arc_flash_ieee1584_matrix.py`).

## Inputs — required, named with their unit, never defaulted

| input | request names | unit | range (IEEE 1584-2018) |
|---|---|---|---|
| voltage | `voltage_kv`, `base_kv` | kV | 0.208 – 15 |
| bolted fault current | `bolted_fault_current_ka`, `fault_current_ka`, `bolted_fault_ka` | kA | 0.5 – 106 below 600 V; 0.2 – 65 above |
| gap | `arc_gap_mm`, `conductor_gap_mm`, `gap_mm` | mm | 6.35 – 76.2 below 600 V; 19.05 – 254 above |
| working distance | `working_distance_mm` | mm | ≥ 305 |
| electrode configuration | `electrode_config` | — | VCB, VCBB, HCB, VOA, HOA |
| enclosure | `enclosure_type` = `box` + `enclosure_width_mm`, `enclosure_height_mm`, `enclosure_depth_mm` | mm | width ≥ 4 × gap (required for VCB / VCBB / HCB; open air takes `enclosure_type` = `open`) |
| clearing time | `arc_duration_sec` (or `clearing_time_s`, `arc_duration_s`, `*_ms`), optionally `clearing_time_reduced_s` for the reduced case; **or** `device_curve` = `{"points": [[current_kA, time_ms], …]}` | s or ms | positive; the device curve must cover both arcing currents (never extrapolated) |

A missing, unrecognised or out-of-range input is refused with a message naming it. Nothing is
converted on a guess: a value entered in the wrong unit is outside the range and refused.

## The gate — closed by default

The path opens only when **both** hold:

1. the feature flag `arc_flash_ieee1584_reference` is strictly enabled (default: disabled, rollout
   0), and
2. an approval record of a protection engineer is present and valid: cases from the owner's
   projects compared with ETAP.

The record is supplied by the owner through `ARC_FLASH_REFERENCE_APPROVAL_FILE` (path of a JSON
file) or `ARC_FLASH_REFERENCE_APPROVAL_JSON` (the JSON itself, e.g. as a secret). The platform
never writes it and logs nothing from it. Required fields:

```json
{
  "standard": "IEEE 1584-2018",
  "reference": {"source": "github.com/LiaungYip/arcflash", "commit": "2a4bd82c6cbbef533f6d7e8f120e212e91a4f7cf"},
  "engineer": {"name": "…", "licence_id": "…", "role": "…", "jurisdiction": "…"},
  "approval": {
    "approved_on": "YYYY-MM-DD",
    "etap_version": "…",
    "cases_compared": 1,
    "accepted_tolerance": 0.0,
    "max_relative_difference": 0.0,
    "statement": "…",
    "expires_on": "YYYY-MM-DD (optional)"
  }
}
```

The record is valid when every field is present, the reference commit is the vendored one, the
date is not in the future (and not expired), at least one case was compared, and the measured
largest relative difference does not exceed the tolerance the engineer accepted. The status
(without personal data) is `fault_analysis.arc_flash_reference.reference_mode_status()`.

Do not commit a real record to this public repository.

## What each path does

| path | closed (default) | open |
|---|---|---|
| `PowerSystemEngine.run_arc_flash` / `run_study("arc_flash")` | simplified model, unchanged (its results stay quarantined) | reference; a missing electrode configuration, enclosure, dimension or gap is refused (no VCB / box / 508 mm defaults) |
| `fault_analysis/arc_flash_calc.calculate_arc_flash` | legacy defaults unchanged | reference; no default electrode, enclosure or gap |
| `core/study_engine.StudyEngine` | VCB / box fallback unchanged | reference; no fallback |
| `agents/arc_flash_agent.py` | blocked (`ARC_FLASH_SIMPLIFIED_MODEL_BLOCKED`) | reference result (`ARC_FLASH_INPUT_REFUSED` for an incomplete input); the helper methods of the simplified model refuse instead of computing |
| digital twin `ArcFlashRefreshHandler` | per-bus simplified / Ralph Lee numbers unchanged | no number per bus: the network model carries no gap, electrode configuration, enclosure or clearing time (`NOT_COMPUTED` recorded) |
| `engine/benchmarks/ieee_cases.py` | simplified model unchanged | reference |
| capability policy, orchestrator, study catalog | `DISABLED` → `CAPABILITY_DISABLED` | the `arc_flash` capability runs as **PILOT** on the reference path: pilot role (admin / lead engineer / pilot tester) and a pilot grant, as for every pilot capability |
| `POST /api/v1/studies/run`, projects API | 403, results withheld | a reference result is served; an incomplete or invalid input is answered 422 with the refusal; a simplified result is still withheld |
| chat tools (`request_engineering_study`, study results) | blocked | reference results flow; the voltage must be given explicitly |
| PDF / Excel reports | quarantine notice | table and sheet with incident energy of both cases, the governing case and the boundary — no PPE column |
| label (`ArcFlashLabelSpec.from_reference_result`) | refused | the method and the governing case; no PPE category |
| PE stamp | `CANNOT_CERTIFY_ARC_FLASH` | a reference result is stamped; the statement names the incident energy method and that no PPE category is assigned |
| UI result card | educational notice | the governing case; no category is derived from the energy |

Tests: `tests/test_arc_flash_reference_consumers.py`, `ui/src/__tests__/arcFlashReferenceCard.test.tsx`.

Tests of the calculation paths: `tests/test_arc_flash_reference_path.py` (gate, policy, every
calculation path, closed and open), `tests/test_arc_flash_ieee1584_binding.py`,
`tests/test_arc_flash_ieee1584_matrix.py`, `tests/test_arc_flash_reference_provenance.py`.
