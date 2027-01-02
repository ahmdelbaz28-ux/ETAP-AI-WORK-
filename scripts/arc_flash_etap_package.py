#!/usr/bin/env python3
"""scripts/arc_flash_etap_package.py — the ETAP comparison package of the IEEE 1584-2018
reference path (owner item 3e, 2027-01-02).

The package is what a protection engineer needs to compare the platform's reference
values with ETAP case by case: the inputs of every case (the platform's parameter names
and units), the values the platform computes, and — for the two Annex D cases — the
values IEEE 1584-2018 publishes. The engineer records the ETAP values next to them
(the workbook of the package has the empty columns) and decides the accepted tolerance.

The package is NOT an approval record: it names no engineer and approves nothing. The
approval record is written by the engineer from the comparison and is given to the
platform as a secret; it is never committed to the repository.

    python3 scripts/arc_flash_etap_package.py            # rewrite docs/arc_flash/etap_comparison/cases.json
    python3 scripts/arc_flash_etap_package.py --check    # the file on disk equals what the code computes
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.benchmarks.ieee_cases import IEEE_1584_ANNEX_D_CASES  # noqa: E402
from fault_analysis.arc_flash_reference import (  # noqa: E402
    REFERENCE_COMMIT,
    REFERENCE_SOURCE,
    ArcFlashInputError,
    calculate_reference_arc_flash,
)

OUT = ROOT / "docs" / "arc_flash" / "etap_comparison" / "cases.json"

#: The inputs a case gives the reference path (the platform's parameter names).
INPUT_KEYS: tuple[tuple[str, str], ...] = (
    ("voltage_kv", "kV"),
    ("bolted_fault_current_ka", "kA"),
    ("electrode_config", "VCB | VCBB | HCB | VOA | HOA"),
    ("arc_gap_mm", "mm"),
    ("working_distance_mm", "mm"),
    ("enclosure_type", "box | open_air"),
    ("enclosure_width_mm", "mm"),
    ("enclosure_height_mm", "mm"),
    ("enclosure_depth_mm", "mm"),
    ("arc_duration_sec", "s"),
    ("clearing_time_reduced_s", "s"),
)


def _published(case_id: str) -> Dict[str, Any]:
    """The values IEEE 1584-2018 Annex D publishes for a case (read from the benchmark module)."""
    case = next(c for c in IEEE_1584_ANNEX_D_CASES if c["case_id"] == case_id)
    return {
        "arc_current_ka": case["published_arc_current_ka"],
        "reduced_arc_current_ka": case["published_reduced_arc_current_ka"],
        "incident_energy_at_full_arc_current_j_cm2": case["published_energy_j_cm2"],
        "incident_energy_at_reduced_arc_current_j_cm2": case["published_reduced_energy_j_cm2"],
        "arc_flash_boundary_full_case_mm": case["published_afb_mm"],
        "arc_flash_boundary_reduced_case_mm": case["published_reduced_afb_mm"],
        "variation_correction_factor": case["published_variation_correction_factor"],
        "enclosure_size_correction_factor": case["published_enclosure_size_correction_factor"],
    }


ANNEX_D = "IEEE 1584-2018 Annex D"
SYNTHETIC = "تركيبة اختبارية داخل نطاق صلاحية المعيار (ليست مثالاً من المعيار)"
OUT_OF_RANGE = "خارج نطاق صلاحية المعيار عمداً: ترفضها المنصة ولا تُقارن"


def _synthetic(case_id: str, description: str, **inputs: Any) -> dict[str, Any]:
    return {"case_id": case_id, "source": SYNTHETIC, "description": description, "inputs": inputs, "published": {}}


#: case id, source, description, inputs, published values of the standard
CASES: tuple[dict[str, Any], ...] = (
    {
        "case_id": "D.1",
        "source": ANNEX_D,
        "description": "ملحق D.1: لوحة جهد متوسط 4.16 kV، أقطاب VCB، تيار 15 kA",
        "inputs": {
            "voltage_kv": 4.16,
            "bolted_fault_current_ka": 15.0,
            "electrode_config": "VCB",
            "arc_gap_mm": 104.0,
            "working_distance_mm": 914.4,
            "enclosure_type": "box",
            "enclosure_width_mm": 762.0,
            "enclosure_height_mm": 1143.0,
            "enclosure_depth_mm": 508.0,
            "arc_duration_sec": 0.197,
            "clearing_time_reduced_s": 0.223,
        },
        "published": _published("D.1"),
    },
    {
        "case_id": "D.2",
        "source": ANNEX_D,
        "description": "ملحق D.2: مركز تحكم محركات 0.48 kV، أقطاب VCB، تيار 45 kA",
        "inputs": {
            "voltage_kv": 0.48,
            "bolted_fault_current_ka": 45.0,
            "electrode_config": "VCB",
            "arc_gap_mm": 32.0,
            "working_distance_mm": 609.6,
            "enclosure_type": "box",
            "enclosure_width_mm": 610.0,
            "enclosure_height_mm": 610.0,
            "enclosure_depth_mm": 254.0,
            "arc_duration_sec": 0.0613,
            "clearing_time_reduced_s": 0.319,
        },
        "published": _published("D.2"),
    },
    _synthetic(
        "V-01", "جهد منخفض، أقطاب VCBB، صندوق 508×508×508",
        voltage_kv=0.48, bolted_fault_current_ka=20.0, electrode_config="VCBB", arc_gap_mm=32.0,
        working_distance_mm=457.0, enclosure_type="box", enclosure_width_mm=508.0, enclosure_height_mm=508.0,
        enclosure_depth_mm=508.0, arc_duration_sec=0.1, clearing_time_reduced_s=0.2,
    ),
    _synthetic(
        "V-02", "جهد منخفض، تيار 40 kA، فجوة 25.4 mm",
        voltage_kv=0.48, bolted_fault_current_ka=40.0, electrode_config="VCB", arc_gap_mm=25.4,
        working_distance_mm=457.0, enclosure_type="box", enclosure_width_mm=610.0, enclosure_height_mm=610.0,
        enclosure_depth_mm=508.0, arc_duration_sec=0.05, clearing_time_reduced_s=0.1,
    ),
    _synthetic(
        "V-03", "0.6 kV، أقطاب HCB داخل صندوق",
        voltage_kv=0.6, bolted_fault_current_ka=30.0, electrode_config="HCB", arc_gap_mm=32.0,
        working_distance_mm=500.0, enclosure_type="box", enclosure_width_mm=700.0, enclosure_height_mm=700.0,
        enclosure_depth_mm=500.0, arc_duration_sec=0.08, clearing_time_reduced_s=0.16,
    ),
    _synthetic(
        "V-04", "جهد متوسط 4.16 kV، تيار 25 kA، صندوق صغير",
        voltage_kv=4.16, bolted_fault_current_ka=25.0, electrode_config="VCB", arc_gap_mm=104.0,
        working_distance_mm=914.0, enclosure_type="box", enclosure_width_mm=508.0, enclosure_height_mm=508.0,
        enclosure_depth_mm=508.0, arc_duration_sec=0.15, clearing_time_reduced_s=0.3,
    ),
    _synthetic(
        "V-05", "جهد متوسط 4.16 kV، تيار 12 kA، أقطاب VCBB",
        voltage_kv=4.16, bolted_fault_current_ka=12.0, electrode_config="VCBB", arc_gap_mm=104.0,
        working_distance_mm=900.0, enclosure_type="box", enclosure_width_mm=762.0, enclosure_height_mm=1143.0,
        enclosure_depth_mm=508.0, arc_duration_sec=0.2, clearing_time_reduced_s=0.4,
    ),
    _synthetic(
        "V-06", "جهد عالٍ 13.8 kV، أقطاب HCB، فجوة 152.4 mm",
        voltage_kv=13.8, bolted_fault_current_ka=20.0, electrode_config="HCB", arc_gap_mm=152.4,
        working_distance_mm=914.0, enclosure_type="box", enclosure_width_mm=660.0, enclosure_height_mm=660.0,
        enclosure_depth_mm=660.0, arc_duration_sec=0.1, clearing_time_reduced_s=0.2,
    ),
    _synthetic(
        "V-07", "جهد عالٍ 13.8 kV، أقطاب VCB، صندوق كبير",
        voltage_kv=13.8, bolted_fault_current_ka=20.0, electrode_config="VCB", arc_gap_mm=152.4,
        working_distance_mm=1000.0, enclosure_type="box", enclosure_width_mm=900.0, enclosure_height_mm=900.0,
        enclosure_depth_mm=600.0, arc_duration_sec=0.083, clearing_time_reduced_s=0.166,
    ),
    _synthetic(
        "V-08", "جهد منخفض في الهواء الطلق، أقطاب VOA",
        voltage_kv=0.48, bolted_fault_current_ka=15.0, electrode_config="VOA", arc_gap_mm=25.0,
        working_distance_mm=457.0, enclosure_type="open_air", arc_duration_sec=0.2, clearing_time_reduced_s=0.4,
    ),
    _synthetic(
        "V-09", "جهد منخفض في الهواء الطلق، تيار 35 kA، أقطاب HOA",
        voltage_kv=0.48, bolted_fault_current_ka=35.0, electrode_config="HOA", arc_gap_mm=32.0,
        working_distance_mm=610.0, enclosure_type="open_air", arc_duration_sec=0.1, clearing_time_reduced_s=0.2,
    ),
    _synthetic(
        "V-10", "0.69 kV، أقطاب VCBB، صندوق 600×600×500",
        voltage_kv=0.69, bolted_fault_current_ka=25.0, electrode_config="VCBB", arc_gap_mm=32.0,
        working_distance_mm=457.0, enclosure_type="box", enclosure_width_mm=600.0, enclosure_height_mm=600.0,
        enclosure_depth_mm=500.0, arc_duration_sec=0.12, clearing_time_reduced_s=0.24,
    ),
    {
        "case_id": "R-01",
        "source": OUT_OF_RANGE,
        "description": "عرض الصندوق 508 mm أصغر من أربعة أمثال الفجوة (4 × 152.4 = 609.6 mm)",
        "inputs": {
            "voltage_kv": 13.8,
            "bolted_fault_current_ka": 20.0,
            "electrode_config": "HCB",
            "arc_gap_mm": 152.4,
            "working_distance_mm": 914.0,
            "enclosure_type": "box",
            "enclosure_width_mm": 508.0,
            "enclosure_height_mm": 508.0,
            "enclosure_depth_mm": 508.0,
            "arc_duration_sec": 0.1,
            "clearing_time_reduced_s": 0.2,
        },
        "published": {},
    },
)

#: The platform's values of a case (name in the package -> name in the reference result).
OUTPUT_KEYS: tuple[tuple[str, str], ...] = (
    ("arc_current_ka", "arc_current_ka"),
    ("reduced_arc_current_ka", "reduced_arc_current_ka"),
    ("incident_energy_at_full_arc_current_cal_cm2", "incident_energy_at_full_arc_current"),
    ("incident_energy_at_reduced_arc_current_cal_cm2", "incident_energy_at_reduced_arc_current"),
    ("incident_energy_governing_cal_cm2", "incident_energy_cal_cm2"),
    ("governing_case", "governing_case"),
    ("clearing_time_full_ms", "clearing_time_full_ms"),
    ("clearing_time_reduced_ms", "clearing_time_reduced_ms"),
    ("clearing_time_governing_ms", "clearing_time_governing_ms"),
    ("arc_flash_boundary_mm", "arc_flash_boundary_mm"),
    ("variation_correction_factor", "variation_correction_factor"),
    ("enclosure_size_correction_factor", "enclosure_size_correction_factor"),
    ("equivalent_enclosure_size_in", "equivalent_enclosure_size_in"),
)


def build() -> Dict[str, Any]:
    """Compute every case with the reference path of the repository."""
    cases: List[Dict[str, Any]] = []
    for case in CASES:
        entry: Dict[str, Any] = {
            "case_id": case["case_id"],
            "source": case["source"],
            "description": case["description"],
            "inputs": case["inputs"],
            "inputs_with_units": [
                {"name": name, "unit": unit, "value": case["inputs"].get(name)} for name, unit in INPUT_KEYS
            ],
            "published": case["published"],
        }
        try:
            result = calculate_reference_arc_flash(case["inputs"])
        except ArcFlashInputError as exc:
            entry["platform"] = None
            entry["platform_refusal"] = str(exc)
        else:
            entry["platform"] = {name: result[key] for name, key in OUTPUT_KEYS}
            entry["platform_refusal"] = None
        cases.append(entry)
    return {
        "package": "arc_flash_etap_comparison",
        "purpose": "مقارنة قيم المنصة المرجعية (IEEE 1584-2018) بقيم ETAP حالة بحالة — ليست سجل اعتماد",
        "not_an_approval": True,
        "standard": "IEEE 1584-2018",
        "reference": {"source": REFERENCE_SOURCE, "commit": REFERENCE_COMMIT},
        "units": {
            "incident_energy": "cal/cm² (المنصة تحسب J/cm² وتعرض cal/cm² = J/cm² ÷ 4.184)",
            "arc_flash_boundary": "mm",
            "current": "kA",
            "clearing_time": "ms",
        },
        "comparable_cases": sum(1 for c in cases if c["platform"] is not None),
        "cases": cases,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="verify the file on disk is current")
    args = parser.parse_args()
    data = build()
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.check:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print(f"{OUT.relative_to(ROOT)} is not current — run scripts/arc_flash_etap_package.py")
            return 1
        print(f"{OUT.relative_to(ROOT)} is current ({data['comparable_cases']} comparable cases)")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} ({data['comparable_cases']} comparable cases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
