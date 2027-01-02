# Vendored reference: arcflash (IEEE 1584-2018)

| | |
|---|---|
| Upstream | https://github.com/LiaungYip/arcflash |
| Commit | `2a4bd82c6cbbef533f6d7e8f120e212e91a4f7cf` (2025-07-21, "Investigate anomalous calculation results…") |
| License | MIT — `LICENSE.txt` in this directory, copyright (c) 2022 Li-aung Yip |
| Vendored on | 2027-01-01 (owner round 4, Arc Flash) |
| Role | Measurement standard for the platform's IEEE 1584-2018 arc flash calculation |

## What is here

The Python package `arcflash/ieee_1584` is copied **verbatim** from the commit above. Nothing in
it is edited. `tests/test_arc_flash_reference_provenance.py` fails if any file below differs from
the recorded SHA-256, so a local edit can never pass silently. To upgrade, change the commit,
re-copy the files and update this table in the same commit.

| SHA-256 | file |
|---|---|
| `516e6005777e5e95f2efd22b0af1e016c59edd867ccbd79e4fbd99c9e710fa5f` | `LICENSE.txt` |
| `74c5d77ae36990ca5ff808185b31f02461a2a1cbdf45c43ebf1764b8b2946942` | `arcflash/__init__.py` |
| `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | `arcflash/ieee_1584/__init__.py` |
| `79211e32bed97098af29cc458916abf0d160e720dc51dfa1d8c259ff6118ce8a` | `arcflash/ieee_1584/calculation.py` |
| `72aa06add8d15b27383c7adf86e9a7a0705f380a9c39e7431bd03904e214a0ad` | `arcflash/ieee_1584/cubicle.py` |
| `a9ba4f2199626748d93a1a0d82f42d0d017882f60b6f407f69ab9742fdd7fa0d` | `arcflash/ieee_1584/equations.py` |
| `fb4fd18eab6802d0dfd8574959830a75c975cb4f093472d42c5c3b9cd2990ba9` | `arcflash/ieee_1584/multistep.py` |
| `b9f4f0af0263c8b23a185be290c93dc854165f061925f20ae67eefebfd6e7088` | `arcflash/ieee_1584/tables.py` |
| `ed20d73e668c8287ae7342c200702304359e04c24f8e2f2d3317cb380eeabd61` | `arcflash/ieee_1584/units.py` |

Not copied: the upstream test modules and the spreadsheet-comparison scripts. The upstream test
data file `arcflash/ieee_1584/additional_test_cases/ieee_1584_spreadsheet_results.csv`
(144,000 rows calculated with the official IEEE 1584-2018 spreadsheet) is stored gzip-compressed
as `tests/fixtures/arc_flash/ieee_1584_spreadsheet_results.csv.gz`; the uncompressed file has
SHA-256 `3afba6df93b989bee7e2837d6ffec0cf9f0e722269216e385efc7dab4819acb9`.

## How the platform uses it

`fault_analysis/arc_flash_ieee1584.py` is the only module that imports the package. It validates
every input first (the reference checks its own bounds with `assert`, which `python -O` removes),
then calls the reference, and returns every intermediate value. The vendored directory is put at
the front of `sys.path` by that module so that the copy recorded here is the one that runs.

## Dependency

`pint` (already in `requirements.txt`). The reference creates its own unit registry in
`arcflash/ieee_1584/units.py`.

## Regulatory basis

An arc flash hazard analysis is required by NFPA 70E-2018 §130.5 (arc flash hazard analysis).
The incident energy and the arc flash boundary that this analysis needs are computed here with
the incident-energy method of IEEE 1584-2018 through the vendored reference recorded above.
The platform does not derive a PPE category from them.
