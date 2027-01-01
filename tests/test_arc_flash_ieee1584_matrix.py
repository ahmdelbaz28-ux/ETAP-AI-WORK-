"""tests/test_arc_flash_ieee1584_matrix.py — the full official-spreadsheet matrix, every row.

Owner round 4 (Arc Flash). ``tests/fixtures/arc_flash/ieee_1584_spreadsheet_results.csv.gz``
holds 144,000 input combinations that were calculated with the official IEEE 1584-2018
spreadsheet (it ships with the reference implementation). The reference target, which the
platform's binding layer must meet on ALL rows — no sample:

* 105,120 rows are calculated; each of the six results (arcing current, incident energy and
  arc flash boundary, for the full and the reduced arcing-current case) agrees with the
  spreadsheet within 0.1 % relative difference;
* 38,880 rows are refused because the enclosure width is smaller than four times the gap
  (``width < 4 G``), the one reason the model does not apply to them.

The run takes about six minutes (the reference calculates with unit-aware quantities), so the
test carries its own timeout instead of the suite's 90-second default — the default is a guard
against a hanging test, not a reason to sample the matrix. ``ARC_FLASH_MATRIX_STRIDE`` > 1 runs
every n-th row for a quick local look; the test then says so and does not claim the full count.
"""

from __future__ import annotations

import csv
import gzip
import os
import time
from pathlib import Path

import pytest

from fault_analysis.arc_flash_ieee1584 import (
    ArcFlashInput,
    ArcFlashInputError,
    calculate_arc_flash_ieee1584,
)

MATRIX = Path(__file__).resolve().parent / "fixtures" / "arc_flash" / "ieee_1584_spreadsheet_results.csv.gz"
TOTAL_ROWS = 144_000
REJECTED_ROWS = 38_880
COMPUTED_ROWS = 105_120
TOLERANCE = 0.001  # 0.1 % relative difference
REJECTION_REASON = "four times the gap"


def _rows(stride: int):
    with gzip.open(MATRIX, "rt", newline="") as handle:
        for index, row in enumerate(csv.DictReader(handle)):
            if index % stride == 0:
                yield index, row


@pytest.mark.timeout(1200)  # 144,000 rows through the reference: ~6 min locally, slower on CI
def test_every_row_of_the_official_spreadsheet_matrix():
    stride = max(1, int(os.environ.get("ARC_FLASH_MATRIX_STRIDE", "1")))
    started = time.monotonic()
    computed = 0
    rejected = 0
    other_rejections: list[tuple[int, str]] = []
    over_tolerance: list[tuple[int, str, float]] = []
    worst: dict[str, float] = {
        "I_arc_max": 0.0,
        "E_joules_max": 0.0,
        "AFB_max": 0.0,
        "I_arc_min": 0.0,
        "E_joules_min": 0.0,
        "AFB_min": 0.0,
    }
    for index, r in _rows(stride):
        width_below_four_gaps = float(r["width"]) < 4 * float(r["G"])
        try:
            inp = ArcFlashInput(
                voltage_kv=float(r["V_oc"]),
                bolted_fault_current_ka=float(r["I_bf"]),
                electrode_config=r["EC"],
                gap_mm=float(r["G"]),
                working_distance_mm=float(r["D"]),
                enclosure_height_mm=float(r["height"]),
                enclosure_width_mm=float(r["width"]),
                enclosure_depth_mm=float(r["depth"]),
                clearing_time_full_ms=float(r["T"]),
                clearing_time_reduced_ms=float(r["T"]),
            )
            result = calculate_arc_flash_ieee1584(inp)
        except ArcFlashInputError as exc:
            rejected += 1
            if REJECTION_REASON not in str(exc):
                other_rejections.append((index, str(exc)))
            continue
        if width_below_four_gaps:
            over_tolerance.append((index, "row with width < 4 G was not refused", float("nan")))
            continue
        computed += 1
        compared = (
            ("I_arc_max", float(r["I_arc_max"]), result.full.i_arc_ka),
            ("E_joules_max", float(r["E_joules_max"]), result.full.incident_energy_j_cm2),
            ("AFB_max", float(r["AFB_max"]), result.full.arc_flash_boundary_mm),
            ("I_arc_min", float(r["I_arc_min"]), result.reduced.i_arc_ka),
            ("E_joules_min", float(r["E_joules_min"]), result.reduced.incident_energy_j_cm2),
            ("AFB_min", float(r["AFB_min"]), result.reduced.arc_flash_boundary_mm),
        )
        for name, spreadsheet, platform in compared:
            diff = abs(1 - spreadsheet / platform)
            worst[name] = max(worst[name], diff)
            if diff > TOLERANCE:
                over_tolerance.append((index, name, diff))

    print(
        f"\narc flash matrix (stride {stride}): {computed} computed, {rejected} refused, "
        f"{len(over_tolerance)} over {TOLERANCE:.1%}, worst "
        + ", ".join(f"{k}={v:.5%}" for k, v in worst.items())
        + f", {time.monotonic() - started:.0f} s"
    )
    assert other_rejections == [], other_rejections[:5]
    assert over_tolerance == [], over_tolerance[:5]
    if stride == 1:
        assert computed == COMPUTED_ROWS, computed
        assert rejected == REJECTED_ROWS, rejected
        assert computed + rejected == TOTAL_ROWS
    else:  # a sample run: proportional counts only, and it never claims the full matrix
        assert computed > 0 and rejected > 0
        pytest.skip(f"sample run (stride {stride}): pass, but the full matrix was not run")
