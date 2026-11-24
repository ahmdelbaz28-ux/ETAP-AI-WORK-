"""cad_bim/autocad/sld_translator.py — Translates study results into CAD layout.

Converts mathematical network data (nodes, branches, transformers, voltages, fault currents)
into structured CAD entities with automatic hierarchical coordinate positioning.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from cad_bim.cad_models import (
    BranchCadElement,
    BreakerCadElement,
    BusCadElement,
    SLDExportRequest,
    TitleBlockMetadata,
    TransformerCadElement,
)

logger = logging.getLogger(__name__)


class SldTranslator:
    """Translates electrical study data to Single-Line Diagram CAD entities."""

    @staticmethod
    def translate_study_to_sld(
        study_run_id: str,
        study_data: dict[str, Any],
        project_name: str = "AhmedETAP Substation",
        client_name: str = "Industrial Utility",
        solver_type: str = "Newton-Raphson (IEEE 3002.7)",
        designed_by: str = "AhmedETAP Engineer",
    ) -> SLDExportRequest:
        """Translate study results dictionary into structured SLD export request.

        Supports standard load flow and short circuit study result payloads.
        """
        raw_buses = study_data.get("buses") or study_data.get("nodes") or []
        raw_branches = study_data.get("branches") or study_data.get("lines") or []
        raw_transformers = study_data.get("transformers") or []

        # 1. Coordinate layout engine: MV level at Y=120, LV level at Y=40
        buses: list[BusCadElement] = []
        mv_buses = []
        lv_buses = []

        # Parse and classify buses
        for idx, b in enumerate(raw_buses):
            if isinstance(b, dict):
                bus_id = str(b.get("id") or b.get("bus_id") or f"BUS-{idx+1}")
                name = str(b.get("name") or bus_id)
                v_kv = float(b.get("voltage_kv") or b.get("base_kv") or 11.0)
                v_pu = float(b.get("voltage_pu") or b.get("v_mag") or 1.0)
                angle = float(b.get("angle_deg") or b.get("v_ang") or 0.0)
            else:
                bus_id = f"BUS-{idx+1}"
                name = bus_id
                v_kv = 11.0
                v_pu = 1.0
                angle = 0.0

            if v_kv >= 1.0:
                mv_buses.append((bus_id, name, v_kv, v_pu, angle))
            else:
                lv_buses.append((bus_id, name, v_kv, v_pu, angle))

        # Position MV buses
        x_spacing = 60.0
        start_x = 40.0
        bus_coords: dict[str, tuple[float, float]] = {}

        for i, (b_id, name, v_kv, v_pu, angle) in enumerate(mv_buses):
            x = start_x + (i * x_spacing)
            y = 120.0
            bus_coords[b_id] = (x, y)
            buses.append(
                BusCadElement(
                    bus_id=b_id,
                    name=name,
                    voltage_kv=v_kv,
                    voltage_pu=round(v_pu, 4),
                    angle_deg=round(angle, 2),
                    x=x,
                    y=y,
                    length=35.0,
                )
            )

        # Position LV buses
        for i, (b_id, name, v_kv, v_pu, angle) in enumerate(lv_buses):
            x = start_x + (i * x_spacing)
            y = 40.0
            bus_coords[b_id] = (x, y)
            buses.append(
                BusCadElement(
                    bus_id=b_id,
                    name=name,
                    voltage_kv=v_kv,
                    voltage_pu=round(v_pu, 4),
                    angle_deg=round(angle, 2),
                    x=x,
                    y=y,
                    length=35.0,
                )
            )

        # Fallback if no buses were categorized
        if not buses:
            # Default standard 2-bus feeder template
            b1 = BusCadElement(bus_id="BUS-11KV", name="11kV Main Bus", voltage_kv=11.0, voltage_pu=1.0, x=50.0, y=120.0, length=40.0)
            b2 = BusCadElement(bus_id="BUS-0.4KV", name="0.4kV LV Switchgear", voltage_kv=0.4, voltage_pu=0.985, x=50.0, y=40.0, length=40.0)
            buses = [b1, b2]
            bus_coords["BUS-11KV"] = (50.0, 120.0)
            bus_coords["BUS-0.4KV"] = (50.0, 40.0)

        # 2. Parse Transformers
        transformers: list[TransformerCadElement] = []
        for idx, t in enumerate(raw_transformers):
            if isinstance(t, dict):
                t_id = str(t.get("id") or t.get("transformer_id") or f"TX-{idx+1}")
                name = str(t.get("name") or t_id)
                f_bus = str(t.get("from_bus") or buses[0].bus_id)
                t_bus = str(t.get("to_bus") or (buses[1].bus_id if len(buses) > 1 else buses[0].bus_id))
                mva = float(t.get("rating_mva") or 1.5)
                p_kv = float(t.get("primary_kv") or 11.0)
                s_kv = float(t.get("secondary_kv") or 0.4)
                load = float(t.get("loading_pct") or 68.5)
                transformers.append(
                    TransformerCadElement(
                        transformer_id=t_id,
                        name=name,
                        from_bus=f_bus,
                        to_bus=t_bus,
                        rating_mva=mva,
                        primary_kv=p_kv,
                        secondary_kv=s_kv,
                        loading_pct=round(load, 1),
                    )
                )

        if not transformers and len(buses) >= 2:
            # Auto-generate standard interconnecting transformer between MV and LV
            transformers.append(
                TransformerCadElement(
                    transformer_id="TX-01",
                    name="Step-Down Transformer 1.5 MVA",
                    from_bus=buses[0].bus_id,
                    to_bus=buses[1].bus_id,
                    rating_mva=1.5,
                    primary_kv=buses[0].voltage_kv,
                    secondary_kv=buses[1].voltage_kv,
                    loading_pct=65.2,
                )
            )

        # 3. Parse Branches / Lines
        branches: list[BranchCadElement] = []
        for idx, br in enumerate(raw_branches):
            if isinstance(br, dict):
                br_id = str(br.get("id") or br.get("branch_id") or f"FEEDER-{idx+1}")
                f_bus = str(br.get("from_bus") or buses[0].bus_id)
                t_bus = str(br.get("to_bus") or buses[-1].bus_id)
                current = float(br.get("current_ka") or 0.25)
                length = float(br.get("length_km") or 1.2)
                branches.append(
                    BranchCadElement(
                        branch_id=br_id,
                        from_bus=f_bus,
                        to_bus=t_bus,
                        length_km=length,
                        current_ka=round(current, 3),
                    )
                )

        # 4. Breakers
        breakers: list[BreakerCadElement] = []
        for b in buses:
            breakers.append(
                BreakerCadElement(
                    breaker_id=f"CB-{b.bus_id}",
                    bus_id=b.bus_id,
                    rating_ka=25.0 if b.voltage_kv >= 1.0 else 50.0,
                    status="closed",
                )
            )

        title_block = TitleBlockMetadata(
            project_name=project_name,
            client_name=client_name,
            study_run_id=study_run_id,
            solver_type=solver_type,
            designed_by=designed_by,
        )

        return SLDExportRequest(
            study_run_id=study_run_id,
            title_block=title_block,
            buses=buses,
            transformers=transformers,
            branches=branches,
            breakers=breakers,
        )
