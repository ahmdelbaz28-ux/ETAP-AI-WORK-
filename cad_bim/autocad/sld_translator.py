"""cad_bim/autocad/sld_translator.py — Translates study results into CAD layout.

Strict no-guessing policy (F-PA-3):
- Essential elements (bus, transformer, breaker, branch) are created ONLY from
  explicit study inputs; missing required fields record ``INSUFFICIENT_DATA:<field>``
  and never synthesize fallback ratings (e.g. 11.0 kV, 1.5 MVA, 25/50 kA).
- Empty studies emit zero fabricated elements and carry ``EMPTY_STUDY_NO_ELEMENTS``.
- Approved display assumptions (e.g. missing voltage_pu/angle_deg/loading_pct) are
  explicitly tagged ``ASSUMPTION:<value>;source=<source>`` and rendered on the drawing.
- Verification stamp is a pure function of validation state.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from cad_bim.cad_models import (
    STAMP_INCOMPLETE,
    STAMP_PRELIMINARY,
    STAMP_VERIFIED,
    BranchCadElement,
    BreakerCadElement,
    BusCadElement,
    SLDExportRequest,
    TitleBlockMetadata,
    TransformerCadElement,
)

logger = logging.getLogger(__name__)


def compute_verification_stamp(data_gaps: list[str], assumptions: list[str]) -> str:
    """Compute the honest verification stamp from validation state."""
    if data_gaps:
        return STAMP_INCOMPLETE
    if assumptions:
        return STAMP_PRELIMINARY
    return STAMP_VERIFIED


def _opt_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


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
        """Translate study results dictionary into structured SLD export request."""
        raw_buses = study_data.get("buses") or study_data.get("nodes") or []
        raw_branches = study_data.get("branches") or study_data.get("lines") or []
        raw_transformers = study_data.get("transformers") or []
        raw_breakers = study_data.get("breakers") or []

        data_gaps: list[str] = []
        assumptions: list[str] = []

        if not raw_buses and not raw_branches and not raw_transformers and not raw_breakers:
            data_gaps.append("EMPTY_STUDY_NO_ELEMENTS")
            title_block = TitleBlockMetadata(
                project_name=project_name,
                client_name=client_name,
                study_run_id=study_run_id,
                solver_type=solver_type,
                designed_by=designed_by,
                verification_stamp=compute_verification_stamp(data_gaps, assumptions),
            )
            return SLDExportRequest(
                study_run_id=study_run_id,
                title_block=title_block,
                buses=[],
                transformers=[],
                branches=[],
                breakers=[],
                is_empty_study=True,
                data_gaps=data_gaps,
                assumptions=assumptions,
            )

        # 1. Parse and validate buses — no silent 11.0 kV fallback
        mv_buses: list[tuple[str, str, float, Optional[float], Optional[float], list[str]]] = []
        lv_buses: list[tuple[str, str, float, Optional[float], Optional[float], list[str]]] = []

        for idx, b in enumerate(raw_buses):
            if not isinstance(b, dict):
                data_gaps.append(f"BUS[{idx}]:INSUFFICIENT_DATA:bus_object")
                continue
            bus_id = str(b.get("id") or b.get("bus_id") or "").strip()
            if not bus_id:
                data_gaps.append(f"BUS[{idx}]:INSUFFICIENT_DATA:bus_id")
                continue
            v_kv = _opt_float(b.get("voltage_kv") if b.get("voltage_kv") is not None else b.get("base_kv"))
            if v_kv is None or v_kv <= 0:
                data_gaps.append(f"{bus_id}:INSUFFICIENT_DATA:voltage_kv")
                continue

            name = str(b.get("name") or bus_id)
            v_pu = _opt_float(b.get("voltage_pu") if b.get("voltage_pu") is not None else b.get("v_mag"))
            angle = _opt_float(b.get("angle_deg") if b.get("angle_deg") is not None else b.get("v_ang"))
            bus_assumptions: list[str] = []
            if v_pu is None:
                v_pu = 1.0
                tag = f"{bus_id}:ASSUMPTION:voltage_pu=1.0;source=nominal_flat_start"
                bus_assumptions.append(tag)
                assumptions.append(tag)
            if angle is None:
                angle = 0.0
                tag = f"{bus_id}:ASSUMPTION:angle_deg=0.0;source=nominal_flat_start"
                bus_assumptions.append(tag)
                assumptions.append(tag)

            entry = (bus_id, name, v_kv, round(v_pu, 4), round(angle, 2), bus_assumptions)
            if v_kv >= 1.0:
                mv_buses.append(entry)
            else:
                lv_buses.append(entry)

        buses: list[BusCadElement] = []
        x_spacing = 60.0
        start_x = 40.0
        bus_coords: dict[str, tuple[float, float]] = {}

        for i, (b_id, name, v_kv, v_pu, angle, b_assump) in enumerate(mv_buses):
            x = start_x + (i * x_spacing)
            y = 120.0
            bus_coords[b_id] = (x, y)
            buses.append(
                BusCadElement(
                    bus_id=b_id,
                    name=name,
                    voltage_kv=v_kv,
                    voltage_pu=v_pu,
                    angle_deg=angle,
                    x=x,
                    y=y,
                    length=35.0,
                    assumptions=b_assump,
                )
            )

        for i, (b_id, name, v_kv, v_pu, angle, b_assump) in enumerate(lv_buses):
            x = start_x + (i * x_spacing)
            y = 40.0
            bus_coords[b_id] = (x, y)
            buses.append(
                BusCadElement(
                    bus_id=b_id,
                    name=name,
                    voltage_kv=v_kv,
                    voltage_pu=v_pu,
                    angle_deg=angle,
                    x=x,
                    y=y,
                    length=35.0,
                    assumptions=b_assump,
                )
            )

        # 2. Parse Transformers — no silent 1.5 MVA / 68.5% / phantom TX-01 fabrication
        transformers: list[TransformerCadElement] = []
        for idx, t in enumerate(raw_transformers):
            if not isinstance(t, dict):
                data_gaps.append(f"TX[{idx}]:INSUFFICIENT_DATA:transformer_object")
                continue
            t_id = str(t.get("id") or t.get("transformer_id") or "").strip() or f"TX-{idx+1}"
            f_bus = str(t.get("from_bus") or "").strip()
            t_bus = str(t.get("to_bus") or "").strip()
            mva = _opt_float(t.get("rating_mva"))
            p_kv = _opt_float(t.get("primary_kv"))
            s_kv = _opt_float(t.get("secondary_kv"))

            missing = []
            if not f_bus:
                missing.append("from_bus")
            if not t_bus:
                missing.append("to_bus")
            if mva is None or mva <= 0:
                missing.append("rating_mva")
            if p_kv is None or p_kv <= 0:
                missing.append("primary_kv")
            if s_kv is None or s_kv <= 0:
                missing.append("secondary_kv")
            if missing:
                for field in missing:
                    data_gaps.append(f"{t_id}:INSUFFICIENT_DATA:{field}")
                continue

            load = _opt_float(t.get("loading_pct"))
            tx_assumptions: list[str] = []
            if load is None:
                data_gaps.append(f"{t_id}:INSUFFICIENT_DATA:loading_pct")
                continue

            transformers.append(
                TransformerCadElement(
                    transformer_id=t_id,
                    name=str(t.get("name") or t_id),
                    from_bus=f_bus,
                    to_bus=t_bus,
                    rating_mva=mva,
                    primary_kv=p_kv,
                    secondary_kv=s_kv,
                    loading_pct=round(load, 1),
                    assumptions=tx_assumptions,
                )
            )

        # 3. Parse Branches / Feeders — require explicit endpoints
        branches: list[BranchCadElement] = []
        for idx, br in enumerate(raw_branches):
            if not isinstance(br, dict):
                data_gaps.append(f"FEEDER[{idx}]:INSUFFICIENT_DATA:branch_object")
                continue
            br_id = str(br.get("id") or br.get("branch_id") or f"FEEDER-{idx+1}").strip()
            f_bus = str(br.get("from_bus") or "").strip()
            t_bus = str(br.get("to_bus") or "").strip()
            if not f_bus:
                data_gaps.append(f"{br_id}:INSUFFICIENT_DATA:from_bus")
                continue
            if not t_bus:
                data_gaps.append(f"{br_id}:INSUFFICIENT_DATA:to_bus")
                continue

            current = _opt_float(br.get("current_ka"))
            length = _opt_float(br.get("length_km"))
            br_assumptions: list[str] = []
            if current is None:
                data_gaps.append(f"{br_id}:INSUFFICIENT_DATA:current_ka")
                continue
            if length is None:
                data_gaps.append(f"{br_id}:INSUFFICIENT_DATA:length_km")
                continue

            branches.append(
                BranchCadElement(
                    branch_id=br_id,
                    from_bus=f_bus,
                    to_bus=t_bus,
                    length_km=length,
                    current_ka=round(current, 3),
                    assumptions=br_assumptions,
                )
            )

        # 4. Breakers — only from explicit input (never auto-invent 25/50 kA)
        breakers: list[BreakerCadElement] = []
        for idx, cb in enumerate(raw_breakers):
            if not isinstance(cb, dict):
                data_gaps.append(f"CB[{idx}]:INSUFFICIENT_DATA:breaker_object")
                continue
            cb_id = str(cb.get("breaker_id") or cb.get("id") or f"CB-{idx+1}").strip()
            bus_id = str(cb.get("bus_id") or "").strip()
            rating_ka = _opt_float(cb.get("rating_ka"))
            if not bus_id:
                data_gaps.append(f"{cb_id}:INSUFFICIENT_DATA:bus_id")
                continue
            if rating_ka is None or rating_ka <= 0:
                data_gaps.append(f"{cb_id}:INSUFFICIENT_DATA:rating_ka")
                continue
            breakers.append(
                BreakerCadElement(
                    breaker_id=cb_id,
                    bus_id=bus_id,
                    rating_ka=rating_ka,
                    status=str(cb.get("status") or "closed"),
                )
            )

        stamp = compute_verification_stamp(data_gaps, assumptions)
        title_block = TitleBlockMetadata(
            project_name=project_name,
            client_name=client_name,
            study_run_id=study_run_id,
            solver_type=solver_type,
            designed_by=designed_by,
            verification_stamp=stamp,
        )

        return SLDExportRequest(
            study_run_id=study_run_id,
            title_block=title_block,
            buses=buses,
            transformers=transformers,
            branches=branches,
            breakers=breakers,
            is_empty_study=False,
            data_gaps=data_gaps,
            assumptions=assumptions,
        )
