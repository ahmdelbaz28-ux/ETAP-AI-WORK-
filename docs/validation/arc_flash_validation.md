# IEEE 1584-2018 Arc Flash Validation Report

Corrected on 2027-01-02 (owner round 4). The previous version of this file compared the simplified
model with "published" values that were the model's own output (for ST-1 it listed a published
incident energy of 0.67 cal/cm² and a measured 0.67 cal/cm²; IEEE 1584-2018 gives 3.79 cal/cm² for
those inputs). It also cited "ST cases" as Annex D Table D.1 cases, which they are not.

## 1. What is validated

The platform's arc flash calculation is the vendored reference `third_party/arcflash`
(github.com/LiaungYip/arcflash at commit `2a4bd82c6cbbef533f6d7e8f120e212e91a4f7cf`, MIT), called
only through the strict binding layer `fault_analysis/arc_flash_ieee1584.py`. The simplified model
(`fault_analysis/arc_flash_engine.py`) is quarantined and serves no result.

## 2. IEEE 1584-2018 Annex D — the worked examples of the standard

| value | Annex D.1 (4.16 kV, VCB, 15 kA) printed | reference | Annex D.2 (0.48 kV, VCB, 45 kA) printed | reference |
|---|---|---|---|---|
| arcing current, full case | 12.979 kA | 12.97947 kA | 28.793 kA | 28.79327 kA |
| arcing current, reduced case | 12.675 kA | 12.67528 kA | 25.244 kA | 25.24440 kA |
| incident energy, full case | 12.152 J/cm² (2.9043 cal/cm²) | 12.15173 J/cm² | 11.585 J/cm² (2.7689 cal/cm²) | 11.58495 J/cm² |
| incident energy, reduced case | 13.343 J/cm² | 13.34333 J/cm² | 53.156 J/cm² | 53.15633 J/cm² |
| arc flash boundary, full / reduced case | 1606 / 1704 mm | 1606.0 / 1704.2 mm | 1029 / 2669 mm | 1029.0 / 2668.9 mm |
| variation correction factor | 0.047 | 0.047 | 0.247 | 0.247 |
| enclosure size correction factor | 1.284 | 1.28384 | 1.085 | 1.08498 |

Every intermediate value of both examples (D.9 to D.106) is asserted at the precision the
standard prints in `tests/test_arc_flash_ieee1584_binding.py`.

## 3. The official spreadsheet matrix — all rows

`tests/fixtures/arc_flash/ieee_1584_spreadsheet_results.csv.gz` holds the 144,000 rows of the
IEEE 1584-2018 spreadsheet results (six quantities per row). `tests/test_arc_flash_ieee1584_matrix.py`
runs every row through the binding layer:

* 105,120 rows are calculated; the largest relative difference to the spreadsheet is 0.00024 %
  (limit 0.1 %) over 630,720 comparisons;
* 38,880 rows are refused because the enclosure width is below four times the gap — the validity
  criterion of the standard — exactly the rows the spreadsheet does not calculate.

## 4. Independent comparison

`docs/arc_flash/OPENARCS_COMPARISON.md` records the comparison with a second implementation
(github.com/sramharack/OpenArcs): the arcing-current equations agree to every printed digit; the
differences in incident energy, boundary and the enclosure correction factor are traced to three
transcription differences in that implementation's source.

## 5. Regression cases

`tests/gold_cases/ieee1584_reference_cases.json` (written and verified by
`scripts/arc_flash_reference_gold.py`) holds the Annex D cases and five regression cases with the
values of the reference. ST-4 (13.8 kV, gap 152.4 mm, enclosure width 508 mm) is refused by the
standard's validity criterion.

## 6. Activation and safety

* The reference path is **closed** by default. It opens only when the feature flag
  `arc_flash_ieee1584_reference` is strictly enabled and a valid approval record of a protection
  engineer is present (cases from the owner's projects compared with ETAP); see
  `docs/arc_flash/REFERENCE_PATH.md`.
* Only incident energy and arc flash boundary are produced. No PPE category is derived; the arc
  rating of the protective clothing and the label are decided by a protection engineer.
* Field labels and PPE selection require a licensed professional engineer's review of every input
  (bolted fault current, clearing time, gap, working distance, electrode configuration, enclosure
  dimensions) against the as-built network.
