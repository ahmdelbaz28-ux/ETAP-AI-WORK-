"""cad_bim/revit/conduit_sizer_iec.py — Conduit fill and sizing engine per IEC 60364-5-52.

Implements conduit sizing and cable fill calculations strictly conforming to
IEC 60364-5-52 (Low-voltage electrical installations - Selection and erection
of electrical equipment - Wiring systems) with optional NEC Chapter 9 compliance.

Standards:
- IEC 60364-5-52:2009 / AMD1:2014 Table B.52.17 (Grouping derating factors)
- IEC 61386 (Conduit systems for cable management - standard metric sizes)
- NEC 2022 Chapter 9 (Tables 1, 4, 5 for secondary American code mode)
"""

from __future__ import annotations

import math
from typing import Any, Optional

from cad_bim.cad_models import (
    CableSizingItem,
    ConduitSizingRequest,
    ConduitSizingResult,
)


class ConduitSizerIEC:
    """Calculates cable cross-sections, conduit fill percentage, and recommended trade sizes."""

    # IEC 61386 Standard Metric Conduits (Outer Diameter mm, Inner Diameter mm, Material)
    # Inner diameters typical for medium/heavy rigid conduit (e.g. rigid PVC or Steel)
    IEC_METRIC_SIZES: list[dict[str, Any]] = [
        {"nominal_mm": 16.0, "inner_diameter_mm": 13.0, "type": "PVC_RIGID"},
        {"nominal_mm": 20.0, "inner_diameter_mm": 16.8, "type": "PVC_RIGID"},
        {"nominal_mm": 25.0, "inner_diameter_mm": 21.5, "type": "PVC_RIGID"},
        {"nominal_mm": 32.0, "inner_diameter_mm": 28.0, "type": "PVC_RIGID"},
        {"nominal_mm": 40.0, "inner_diameter_mm": 35.5, "type": "PVC_RIGID"},
        {"nominal_mm": 50.0, "inner_diameter_mm": 45.0, "type": "PVC_RIGID"},
        {"nominal_mm": 63.0, "inner_diameter_mm": 57.0, "type": "PVC_RIGID"},
        {"nominal_mm": 75.0, "inner_diameter_mm": 68.0, "type": "PVC_RIGID"},
        {"nominal_mm": 90.0, "inner_diameter_mm": 82.0, "type": "PVC_RIGID"},
        {"nominal_mm": 110.0, "inner_diameter_mm": 100.0, "type": "PVC_RIGID"},
    ]

    # NEC Chapter 9, Table 4 (Trade Size in inches converted to nominal metric & inner mm)
    # Trade sizes: 1/2" (16mm), 3/4" (21mm), 1" (27mm), 1-1/4" (35mm), 1-1/2" (41mm), 2" (53mm), 2-1/2" (63mm), 3" (78mm), 4" (103mm)
    NEC_TRADE_SIZES: list[dict[str, Any]] = [
        {"nominal_mm": 16.0, "trade_size": "1/2 inch", "inner_diameter_mm": 15.8, "type": "EMT"},
        {"nominal_mm": 21.0, "trade_size": "3/4 inch", "inner_diameter_mm": 20.9, "type": "EMT"},
        {"nominal_mm": 27.0, "trade_size": "1 inch", "inner_diameter_mm": 26.6, "type": "EMT"},
        {"nominal_mm": 35.0, "trade_size": "1-1/4 inch", "inner_diameter_mm": 35.1, "type": "EMT"},
        {"nominal_mm": 41.0, "trade_size": "1-1/2 inch", "inner_diameter_mm": 40.9, "type": "EMT"},
        {"nominal_mm": 53.0, "trade_size": "2 inch", "inner_diameter_mm": 52.5, "type": "EMT"},
        {"nominal_mm": 63.0, "trade_size": "2-1/2 inch", "inner_diameter_mm": 69.4, "type": "EMT"},
        {"nominal_mm": 78.0, "trade_size": "3 inch", "inner_diameter_mm": 88.4, "type": "EMT"},
        {"nominal_mm": 103.0, "trade_size": "4 inch", "inner_diameter_mm": 114.3, "type": "EMT"},
    ]

    # IEC 60364-5-52 Table B.52.17: Grouping derating factor based on number of circuits
    IEC_GROUPING_FACTORS: dict[int, float] = {
        1: 1.00,
        2: 0.80,
        3: 0.70,
        4: 0.65,
        5: 0.60,
        6: 0.57,
        7: 0.54,
        8: 0.52,
        9: 0.50,
        12: 0.45,
        16: 0.41,
        20: 0.38,
    }

    @classmethod
    def calculate_max_fill_pct(cls, total_conductors: int) -> float:
        """Maximum permitted fill percentage according to IEC / NEC standards.

        - 1 cable: max 53%
        - 2 cables: max 31%
        - 3+ cables: max 40% (Standard space factor)
        """
        if total_conductors <= 1:
            return 53.0
        if total_conductors == 2:
            return 31.0
        return 40.0

    @classmethod
    def get_grouping_factor(cls, circuit_count: int) -> float:
        """Derating factor per IEC 60364-5-52 Table B.52.17 for cables in conduit."""
        if circuit_count <= 1:
            return 1.00
        if circuit_count in cls.IEC_GROUPING_FACTORS:
            return cls.IEC_GROUPING_FACTORS[circuit_count]
        # Interpolate or pick nearest safe lower value
        keys = sorted(cls.IEC_GROUPING_FACTORS.keys())
        for k in keys:
            if circuit_count <= k:
                return cls.IEC_GROUPING_FACTORS[k]
        return 0.38  # Upper bound cap for >20 circuits

    @classmethod
    def size_conduit(cls, request: ConduitSizingRequest) -> ConduitSizingResult:
        """Compute total cable area, fill ratio, and select smallest compliant conduit."""
        notes: list[str] = []
        is_nec = request.standard.upper() == "NEC"
        candidate_sizes = cls.NEC_TRADE_SIZES if is_nec else cls.IEC_METRIC_SIZES

        # 1. Total conductors & total cable cross-sectional area
        total_conductors = 0
        total_cable_area_mm2 = 0.0

        for item in request.cables:
            count = item.quantity
            total_conductors += count
            # Area of single cable based on outer diameter (pi * r^2)
            radius = item.outer_diameter_mm / 2.0
            single_cable_area = math.pi * (radius**2)
            total_cable_area_mm2 += single_cable_area * count

        # 2. Maximum allowed fill percentage
        if request.max_fill_override_pct is not None:
            max_fill_pct = request.max_fill_override_pct
            notes.append(f"Custom fill override applied: {max_fill_pct:.1f}%")
        else:
            max_fill_pct = cls.calculate_max_fill_pct(total_conductors)

        grouping_factor = cls.get_grouping_factor(total_conductors)
        notes.append(
            f"Evaluated {total_conductors} conductor(s) | Max fill limit: {max_fill_pct:.1f}% | "
            f"Grouping derating factor (IEC Table B.52.17): {grouping_factor:.2f}"
        )

        # 3. Evaluate candidate sizes
        evaluated: list[dict[str, Any]] = []
        recommended_size: Optional[dict[str, Any]] = None

        for size in candidate_sizes:
            inner_d = size["inner_diameter_mm"]
            inner_radius = inner_d / 2.0
            conduit_area = math.pi * (inner_radius**2)
            fill_pct = (total_cable_area_mm2 / conduit_area) * 100.0 if conduit_area > 0 else 999.0

            is_ok = fill_pct <= max_fill_pct
            entry = {
                "nominal_mm": size["nominal_mm"],
                "inner_diameter_mm": inner_d,
                "internal_area_mm2": round(conduit_area, 2),
                "fill_percentage": round(fill_pct, 2),
                "compliant": is_ok,
            }
            if "trade_size" in size:
                entry["trade_size"] = size["trade_size"]
            evaluated.append(entry)

            if is_ok and recommended_size is None:
                recommended_size = size

        if recommended_size is None:
            # All standard sizes exceeded; take largest and flag non-compliant
            largest = candidate_sizes[-1]
            inner_d = largest["inner_diameter_mm"]
            conduit_area = math.pi * ((inner_d / 2.0) ** 2)
            fill_pct = (total_cable_area_mm2 / conduit_area) * 100.0
            notes.append("WARNING: Cable bundle exceeds standard conduit sizes; split into parallel runs or use cable tray.")

            return ConduitSizingResult(
                recommended_nominal_mm=largest["nominal_mm"],
                inner_diameter_mm=inner_d,
                total_cable_area_mm2=round(total_cable_area_mm2, 2),
                conduit_internal_area_mm2=round(conduit_area, 2),
                fill_percentage=round(fill_pct, 2),
                max_allowed_fill_percentage=max_fill_pct,
                grouping_derating_factor=grouping_factor,
                standard_applied=request.standard,
                is_compliant=False,
                available_sizes_evaluated=evaluated,
                notes=notes,
            )

        # Compliant size found
        rec_inner_d = recommended_size["inner_diameter_mm"]
        rec_conduit_area = math.pi * ((rec_inner_d / 2.0) ** 2)
        rec_fill_pct = (total_cable_area_mm2 / rec_conduit_area) * 100.0

        return ConduitSizingResult(
            recommended_nominal_mm=recommended_size["nominal_mm"],
            inner_diameter_mm=rec_inner_d,
            total_cable_area_mm2=round(total_cable_area_mm2, 2),
            conduit_internal_area_mm2=round(rec_conduit_area, 2),
            fill_percentage=round(rec_fill_pct, 2),
            max_allowed_fill_percentage=max_fill_pct,
            grouping_derating_factor=grouping_factor,
            standard_applied=request.standard,
            is_compliant=True,
            available_sizes_evaluated=evaluated,
            notes=notes,
        )
