"""cad_bim/revit/bim_sync_service.py — 3D electrical BIM payload synthesizer.

Translates verified electrical study results (buses, feeders, transformers)
into spatial 3D BIM elements (conduit runs, equipment switchgear, transformers)
with automated conduit sizing per IEC 60364-5-52 and deterministic AhmedEtap_ElementIds.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from cad_bim.cad_models import (
    BimElementItem,
    BimSyncPayload,
    CableSizingItem,
    ConduitSizingRequest,
)
from cad_bim.revit.conduit_sizer_iec import ConduitSizerIEC
from cad_bim.revit.element_registry import element_registry

logger = logging.getLogger(__name__)

# Gate T-A2: Module-level TruthMaintenanceTracker registry keyed by study_run_id
_TRUTH_TRACKERS: dict[str, Any] = {}


class BimSyncService:
    """Orchestrates BIM payload generation from electrical studies."""

    @classmethod
    def translate_study_to_bim(
        cls,
        study_run_id: str,
        study_data: dict[str, Any],
        project_name: str = "AhmedETAP Substation",
        standard: str = "IEC",
    ) -> BimSyncPayload:
        """Construct a complete 3D BIM synchronization payload."""
        from cad_bim.autocad.sld_translator import compute_verification_stamp
        from cad_bim.truth import TruthMaintenanceTracker

        data_gaps: list[str] = []
        derived_valid = True
        invalidated_reasons: list[str] = []

        existing_tracker = _TRUTH_TRACKERS.get(study_run_id)
        if existing_tracker is None:
            _TRUTH_TRACKERS[study_run_id] = TruthMaintenanceTracker.from_inputs(study_data)
        else:
            still_valid = existing_tracker.check_mutation(
                study_data,
                changed_fields=["bus_voltage_kv", "voltage_kv", "base_kv", "z_pct", "relay_setting"],
            )
            if not still_valid:
                derived_valid = False
                invalidated_reasons = list(existing_tracker.invalidated_reasons)
                data_gaps.append("REQUIRES_RECOMPUTATION")

        elements: list[BimElementItem] = []

        buses = study_data.get("buses") or study_data.get("bus_results") or []
        transformers = study_data.get("transformers") or study_data.get("transformer_results") or []
        branches = study_data.get("branches") or study_data.get("line_results") or []

        # Bus coordinate map for spatial conduit routing (in meters: X, Y, Z)
        bus_coords: dict[str, list[float]] = {}
        bus_idx = 0

        # 1. Synthesize Switchgear / Bus Elements (no silent 11.0 kV fallback)
        for bus in buses:
            b_id = str(bus.get("bus_id") or bus.get("id") or f"BUS-{bus_idx+1}")
            b_name = str(bus.get("name") or b_id)
            raw_v = bus.get("voltage_kv") if bus.get("voltage_kv") is not None else bus.get("base_kv")
            if raw_v is None:
                logger.warning("Skipping bus %s in BIM sync: INSUFFICIENT_DATA:voltage_kv", b_id)
                continue
            v_kv = float(raw_v)

            # Spatial layout: arrange along X-axis with 5m spacing, 1.2m elevation
            x_m = float(bus.get("x") or (bus_idx * 6.0))
            y_m = float(bus.get("y") or 0.0)
            z_m = 1.2  # Switchgear mounting height

            coords = [x_m, y_m, z_m]
            bus_coords[b_id] = coords

            ahmed_id = element_registry.make_element_id("SWITCHGEAR", b_id)

            elements.append(
                BimElementItem(
                    element_id=b_id,
                    ahmedetap_element_id=ahmed_id,
                    category="ElectricalEquipment",
                    name=f"Switchgear {b_name} ({v_kv}kV)",
                    parameters={
                        "Voltage_kV": v_kv,
                        "Type": "MV_Switchgear" if v_kv > 1.0 else "LV_Switchgear",
                        "StudyRunId": study_run_id,
                    },
                    coordinates_start=coords,
                )
            )
            bus_idx += 1

        # 2. Synthesize Transformers (no silent 2.5 MVA fallback)
        for idx, tx in enumerate(transformers):
            tx_id = str(tx.get("transformer_id") or tx.get("id") or f"TX-{idx+1}")
            from_b = str(tx.get("from_bus") or tx.get("bus1") or "")
            to_b = str(tx.get("to_bus") or tx.get("bus2") or "")
            raw_mva = tx.get("rating_mva")
            if raw_mva is None or not from_b or not to_b:
                logger.warning("Skipping transformer %s in BIM sync: INSUFFICIENT_DATA", tx_id)
                continue
            mva = float(raw_mva)

            # Position transformer between buses if known, else offset
            start_coord = bus_coords.get(from_b, [idx * 8.0, 4.0, 0.0])
            tx_coord = [start_coord[0] + 2.0, start_coord[1] + 3.0, 0.0]

            ahmed_id = element_registry.make_element_id("TRANSFORMER", tx_id)

            elements.append(
                BimElementItem(
                    element_id=tx_id,
                    ahmedetap_element_id=ahmed_id,
                    category="ElectricalEquipment",
                    name=f"Transformer {tx_id} ({mva} MVA)",
                    parameters={
                        "Rating_MVA": mva,
                        "FromBus": from_b,
                        "ToBus": to_b,
                        "StudyRunId": study_run_id,
                    },
                    coordinates_start=tx_coord,
                )
            )

        # 3. Synthesize Branch Feeder Conduits with Automated Sizing (no silent 120.0 A fallback)
        for idx, br in enumerate(branches):
            br_id = str(br.get("branch_id") or br.get("id") or f"FEEDER-{idx+1}")
            from_b = str(br.get("from_bus") or br.get("from") or "")
            to_b = str(br.get("to_bus") or br.get("to") or "")
            raw_cur = br.get("current_a") if br.get("current_a") is not None else br.get("loading_a")
            if raw_cur is None or not from_b or not to_b:
                logger.warning("Skipping branch %s in BIM sync: INSUFFICIENT_DATA", br_id)
                continue
            current_a = float(raw_cur)

            start_pt = bus_coords.get(from_b, [0.0, 0.0, 1.2])
            end_pt = bus_coords.get(to_b, [10.0, 0.0, 1.2])

            # Determine typical cable size based on current (simplified engineering rule of thumb)
            # In live ETAP, this is retrieved from cable library or sizing module
            if current_a < 32:
                cable_od = 12.0
                cable_mm2 = 6.0
            elif current_a < 63:
                cable_od = 16.0
                cable_mm2 = 16.0
            elif current_a < 125:
                cable_od = 22.0
                cable_mm2 = 50.0
            elif current_a < 250:
                cable_od = 30.0
                cable_mm2 = 120.0
            else:
                cable_od = 42.0
                cable_mm2 = 240.0

            # Default 3-phase 4-wire circuit (3 Phase + 1 Neutral)
            cable_items = [
                CableSizingItem(
                    cable_id=f"CBL-{br_id}-PHASE",
                    cross_section_mm2=cable_mm2,
                    outer_diameter_mm=cable_od,
                    quantity=3,
                    cores=1,
                ),
                CableSizingItem(
                    cable_id=f"CBL-{br_id}-NEUTRAL",
                    cross_section_mm2=cable_mm2,
                    outer_diameter_mm=cable_od,
                    quantity=1,
                    cores=1,
                ),
            ]

            # Calculate conduit size per IEC 60364-5-52
            sizing_req = ConduitSizingRequest(
                cables=cable_items,
                conduit_type="PVC_RIGID",
                standard=standard,
            )
            sizing_res = ConduitSizerIEC.size_conduit(sizing_req)

            ahmed_id = element_registry.make_element_id("CONDUIT", br_id)

            elements.append(
                BimElementItem(
                    element_id=br_id,
                    ahmedetap_element_id=ahmed_id,
                    category="Conduit",
                    name=f"Conduit Feeder {br_id} ({sizing_res.recommended_nominal_mm}mm)",
                    parameters={
                        "FromBus": from_b,
                        "ToBus": to_b,
                        "Current_A": current_a,
                        "Conduit_Nominal_mm": sizing_res.recommended_nominal_mm,
                        "Conduit_Inner_mm": sizing_res.inner_diameter_mm,
                        "Fill_Percentage": sizing_res.fill_percentage,
                        "Grouping_Factor": sizing_res.grouping_derating_factor,
                        "Standard": standard,
                        "StudyRunId": study_run_id,
                    },
                    coordinates_start=start_pt,
                    coordinates_end=end_pt,
                    sizing_info=sizing_res.model_dump(),
                )
            )

        stamp = compute_verification_stamp(data_gaps=data_gaps, assumptions=[])
        payload = BimSyncPayload(
            study_run_id=study_run_id,
            project_name=project_name,
            elements=elements,
            data_gaps=data_gaps,
            verification_stamp=stamp,
            metadata={
                "derived_valid": derived_valid,
                "invalidated_reasons": invalidated_reasons,
            },
        )

        logger.info(
            "Synthesized BIM payload for study %s with %d elements (IEC 60364-5-52)",
            study_run_id,
            len(elements),
        )
        return payload


# Global singleton instance
bim_sync_service = BimSyncService()
