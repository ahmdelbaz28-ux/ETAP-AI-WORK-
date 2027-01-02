#!/usr/bin/env python3
"""scripts/arc_flash_compare_openarcs.py — independent comparison with sramharack/OpenArcs.

Owner round 4 (Arc Flash): the platform's IEEE 1584-2018 results are compared with a second,
independent implementation. OpenArcs is not vendored (its HEAD does not reproduce Annex D beyond
the arcing currents — see docs/arc_flash/OPENARCS_COMPARISON.md); this script runs a local
checkout against the spreadsheet matrix and prints where the two differ.

    python scripts/arc_flash_compare_openarcs.py --openarcs-path /path/to/OpenArcs [--stride 21]

Only OpenArcs' ``arc_flash_studio/calculations/ieee_1584_2018`` package is loaded; the top-level
package imports ``pandapower``, which is not needed for the IEEE 1584 formulas.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import importlib
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MATRIX = ROOT / "tests" / "fixtures" / "arc_flash" / "ieee_1584_spreadsheet_results.csv.gz"
ANNEX_D = {
    "D.1": {
        "V": 4.16,
        "EC": "VCB",
        "G": 104.0,
        "D": 914.4,
        "h": 1143.0,
        "w": 762.0,
        "d": 508.0,
        "I": 15.0,
        "Tmax": 197.0,
        "Tmin": 223.0,
    },
    "D.2": {
        "V": 0.48,
        "EC": "VCB",
        "G": 32.0,
        "D": 609.6,
        "h": 610.0,
        "w": 610.0,
        "d": 254.0,
        "I": 45.0,
        "Tmax": 61.3,
        "Tmin": 319.0,
    },
}


def load_openarcs(path: Path):
    """Import only the ieee_1584_2018 subpackage of a checkout, without its pandapower dependency."""
    pkg_root = path / "arc_flash_studio"
    if not (pkg_root / "calculations" / "ieee_1584_2018" / "calculator.py").exists():
        raise SystemExit(f"not an OpenArcs checkout: {path}")
    for name, sub in (("arc_flash_studio", pkg_root), ("arc_flash_studio.calculations", pkg_root / "calculations")):
        if name not in sys.modules:
            module = types.ModuleType(name)
            module.__path__ = [str(sub)]
            sys.modules[name] = module
    return importlib.import_module("arc_flash_studio.calculations.ieee_1584_2018.calculator")


def _rel(spreadsheet: float, other: float) -> float:
    return abs(1 - spreadsheet / other) if other else float("inf")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--openarcs-path", required=True, type=Path)
    parser.add_argument("--stride", type=int, default=21, help="every n-th accepted matrix row")
    args = parser.parse_args()
    calculator = load_openarcs(args.openarcs_path.resolve())
    constants = importlib.import_module("arc_flash_studio.calculations.ieee_1584_2018.constants")

    print("== Annex D (full-current case energy, J/cm²) ==")
    for name, c in ANNEX_D.items():
        r = calculator.calculate_arc_flash(
            ibf_ka=c["I"], voc_kv=c["V"], gap_mm=c["G"], working_distance_mm=c["D"],
            arc_duration_ms=c["Tmax"], height_mm=c["h"], width_mm=c["w"], depth_mm=c["d"],
            config=constants.ElectrodeConfig[c["EC"]], arc_duration_min_ms=c["Tmin"],
        )
        print(
            f"{name}: I_arc={r.iarc_ka:.4f} kA I_arc_min={r.iarc_min_ka:.4f} kA CF={r.correction_factor:.6f} "
            f"EES={r.ees_inches:.4f} in | E_full={r.incident_energy_j_cm2:.6g} J/cm² AFB={r.afb_mm:.6g} mm | "
            f"E_reduced={r.incident_energy_min_j_cm2:.6g} J/cm²"
        )

    print(f"\n== spreadsheet matrix, every {args.stride}-th accepted row ==")
    with gzip.open(MATRIX, "rt", newline="") as handle:
        rows = [r for r in csv.DictReader(handle) if float(r["width"]) >= 4 * float(r["G"])]
    worst = dict.fromkeys(("I_arc_max", "E_joules_max", "AFB_max", "I_arc_min", "E_joules_min", "AFB_min"), 0.0)
    over = total = errors = 0
    for r in rows[:: args.stride]:
        try:
            c = calculator.calculate_arc_flash(
                ibf_ka=float(r["I_bf"]), voc_kv=float(r["V_oc"]), gap_mm=float(r["G"]),
                working_distance_mm=float(r["D"]), arc_duration_ms=float(r["T"]),
                height_mm=float(r["height"]), width_mm=float(r["width"]), depth_mm=float(r["depth"]),
                config=constants.ElectrodeConfig[r["EC"]],
            )
        except Exception:  # noqa: BLE001 — the comparison counts OpenArcs' failures
            errors += 1
            continue
        total += 1
        for k, ss, py in (
            ("I_arc_max", r["I_arc_max"], c.iarc_ka), ("E_joules_max", r["E_joules_max"], c.incident_energy_j_cm2),
            ("AFB_max", r["AFB_max"], c.afb_mm), ("I_arc_min", r["I_arc_min"], c.iarc_min_ka),
            ("E_joules_min", r["E_joules_min"], c.incident_energy_min_j_cm2), ("AFB_min", r["AFB_min"], c.afb_min_mm),
        ):
            d = _rel(float(ss), py)
            worst[k] = max(worst[k], d)
            over += d > 0.001
    print(
        f"rows compared: {total} (errors {errors}); comparisons over 0.1 %: {over} of {6 * total}; "
        "worst " + ", ".join(f"{k}={v:.4%}" for k, v in worst.items())
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
