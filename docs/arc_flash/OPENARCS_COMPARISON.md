# Arc Flash — independent comparison with sramharack/OpenArcs

Owner round 4 (Arc Flash). The platform's IEEE 1584-2018 calculation is the vendored reference
`third_party/arcflash` (github.com/LiaungYip/arcflash at `2a4bd82`, MIT), which reproduces every
value of Annex D.1 and D.2 and all 105,120 calculable rows of the official spreadsheet matrix
(`tests/test_arc_flash_ieee1584_matrix.py`). This note records the comparison with a second,
independent implementation, **github.com/sramharack/OpenArcs** (`arc_flash_studio`, MIT), at its
head `dbba8b9` (2026-03-01) on 2027-01-01, and explains every difference.

Reproduce with a local checkout (OpenArcs is not vendored):

```
python scripts/arc_flash_compare_openarcs.py --openarcs-path /path/to/OpenArcs --stride 1
```

## Result

| | Reference (platform) | OpenArcs `dbba8b9` | Official spreadsheet |
|---|---|---|---|
| Annex D.1 arcing current, full / reduced | 12.9795 / 12.6753 kA | 12.9795 / 12.6753 kA | 12.979 / 12.675 kA |
| Annex D.1 enclosure correction factor CF | 1.28384 | **1.29737** | 1.284 |
| Annex D.1 incident energy, full case (197 ms) | 12.152 J/cm² | **1.59 × 10¹⁵ J/cm²** | 12.152 J/cm² |
| Annex D.1 arc flash boundary, full case | 1606 mm | **8.6 × 10¹⁰ mm** | 1606 mm |
| Annex D.2 arcing current I_arc(600 V) | 32.4487 kA | 32.4487 kA | 32.449 kA |
| Annex D.2 arcing current, final (Eq. 25) | 28.7933 kA | **35.9916 kA** | 28.793 kA |
| Annex D.2 incident energy, full case (61.3 ms) | 11.585 J/cm² | **1.7 × 10⁴⁴ J/cm²** | 11.585 J/cm² |
| Matrix, 105,120 rows × 6 quantities | 0 of 630,720 over 0.1 % (worst 0.00024 %) | **489,776 of 630,720 over 0.1 %** (worst: energy 13 754 %, boundary 496 275 %, arcing current 67 %) | — |

Where both agree — the arcing-current equations for medium voltage (Eq. 1, 2, 16–18), the
variation correction factor, and the 600 V intermediate current of the low-voltage example —
they agree to every printed digit. OpenArcs' own acceptance test
(`tests/acceptance/test_ieee_1584_2018_annex_d1.py`) marks its incident-energy and boundary steps
as "TODO", which matches this result.

## Why each difference arises (read in OpenArcs' source)

| # | Difference | Cause in OpenArcs | Correct form (reference, Annex D) |
|---|---|---|---|
| 1 | Incident energy and arc flash boundary, every case | `calculations/ieee_1584_2018/incident_energy.py::_build_energy_exponent` adds `K3·lg(I_arc)` **and** the polynomial `K4·I_bf⁷ + … + K10·I_bf` straight into the exponent. IEEE 1584-2018 Eq. 3–6 use the **quotient** `K3·I_arc / (K4·I_bf⁷ + … + K10·I_bf)`. With I_bf = 15 kA the polynomial is about 1.7 × 10⁸, so the exponent explodes (the file's own comment says: "TODO: Verify the exact equation structure … needs validation"). | `equations.py::intermediate_E`: `x3 = (k3·I_arc) / (Σ k_i·I_bf^i)` |
| 2 | Final arcing current below 600 V (D.2: 35.99 vs 28.79 kA) | `arcing_current.py::equation_25_lv_arcing_current` computes `I_arc(600) / sqrt(1 + ((V/0.6)² − 1)·(I_arc(600)/I_bf)²)`, which for 0.48 kV gives a current **higher** than the 600 V value. | Eq. 25: `I_arc = 1 / sqrt( (0.6/V)² · ( 1/I_arc(600)² − (0.6² − V²)/(0.6²·I_bf²) ) )` → 28.793 kA |
| 3 | Enclosure size correction factor for D.1 (CF 1.29737 vs 1.28384; equivalent size 37.43 vs 36.316 in) | `enclosure.py::_calculate_equivalent_dimension` applies Eq. 11/12 as `660.4 + (dim − 660.4)·((V + A)/B)^(1/25.4)`; the exponent `1/25.4` is placed on the wrong factor. | Eq. 11/12: `dim₁ = (660.4 + (dim − 660.4)·(V + A)/B) / 25.4` inches → width₁ = 27.632 in for 762 mm at 4.16 kV |

Each of the three is a transcription difference between OpenArcs' code and the printed standard;
none is a modelling choice on which two correct implementations could legitimately differ.

## What this means for the platform

* The reference stays the measurement standard: it reproduces Annex D and the official spreadsheet
  matrix exactly (`PROVENANCE.md` in `third_party/arcflash`).
* OpenArcs is an independent confirmation of the arcing-current part of the calculation only. It
  is not used by the platform and it is not vendored.
* A future OpenArcs release that fixes the three points above should agree with the reference on
  the whole matrix; `scripts/arc_flash_compare_openarcs.py` is how that is checked.
