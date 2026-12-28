"""
Shared Pydantic spec models for power-system studies.

These are the canonical request/response schemas for study execution.
Both `api/studies.py` (HTTP API layer) and `services/study_service.py`
(service layer) import from here to avoid duplicating model definitions
(SonarCloud duplicated_lines_density / S4144).

Note: `StudyRequest.validate_study_type` differs between the API and the
service layer (the API allows more study types incl. ETAP GUI agent).
To keep one canonical definition here, we accept the SUPERSET of allowed
study types (the API's larger set). The service layer can apply tighter
runtime filtering if needed.
"""

from __future__ import annotations

import os
from typing import Any

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class _BaseSpecModel(BaseModel):
    """Base for all Spec classes — disables extra fields by default."""

    model_config = ConfigDict(extra="ignore")


class PhysicalOperatingBounds(_BaseSpecModel):
    """Physical operating envelope bounds for power system studies."""

    v_min_pu: float = Field(
        default=0.90,
        ge=0.5,
        le=1.0,
        description="Minimum acceptable bus voltage magnitude in pu",
    )
    v_max_pu: float = Field(
        default=1.10,
        ge=1.0,
        le=1.5,
        description="Maximum acceptable bus voltage magnitude in pu",
    )
    pf_min: float = Field(
        default=0.70,
        ge=0.0,
        le=1.0,
        description="Minimum acceptable power factor",
    )


# ─── BusSpec ─────────────────────────────────────────────────────────────────


class BusSpec(_BaseSpecModel):
    """Bus specification for power-system studies."""

    bus_id: int
    voltage_magnitude: float = Field(
        default=1.0,
        validation_alias=AliasChoices("voltage_magnitude", "vm"),
    )
    voltage_angle: float = Field(default=0.0, validation_alias=AliasChoices("voltage_angle", "va"))
    load_power_real: float = Field(
        default=0.0,
        validation_alias=AliasChoices("load_power_real", "p_load", "pd"),
    )
    load_power_imag: float = Field(
        default=0.0,
        validation_alias=AliasChoices("load_power_imag", "load_power_reactive", "q_load", "qd"),
    )
    generation_power_real: float = Field(
        default=0.0,
        validation_alias=AliasChoices("generation_power_real", "power_real", "pg"),
    )
    generation_power_imag: float = Field(
        default=0.0,
        validation_alias=AliasChoices("generation_power_imag", "power_reactive", "qg"),
    )
    bus_type: str = "pq"
    base_kv: float | None = None
    q_min: float = Field(
        default=-999.0,
        validation_alias=AliasChoices("q_min", "min_power_reactive", "min_q"),
    )
    q_max: float = Field(
        default=999.0,
        validation_alias=AliasChoices("q_max", "max_power_reactive", "max_q"),
    )
    area: int | None = None
    zone: int | None = None
    voltage_setpoint: float | None = Field(
        default=None,
        validation_alias=AliasChoices("voltage_setpoint", "voltage_magnitude_setpoint"),
    )

    @field_validator("bus_type")
    @classmethod
    def validate_bus_type(cls, v: str) -> str:
        """Normalize and validate a bus type string (slack/pv/pq)."""
        v = v.lower().strip()
        if v not in ("slack", "pv", "pq"):
            raise ValueError("bus_type must be slack, pv, or pq")
        return v

    @field_validator("voltage_magnitude")
    @classmethod
    def validate_voltage_magnitude(cls, v: float) -> float:
        """Voltage magnitude must be reasonable (0.5–2.0 pu)."""
        if v < 0.5 or v > 2.0:
            raise ValueError(f"voltage_magnitude must be between 0.5 and 2.0 pu, got {v}")
        return v

    @field_validator("voltage_angle")
    @classmethod
    def validate_voltage_angle(cls, v: float) -> float:
        """Voltage angle must be within -360 to +360 degrees."""
        if v < -360.0 or v > 360.0:
            raise ValueError(f"voltage_angle must be between -360 and 360 degrees, got {v}")
        return v

    @field_validator("q_min", "q_max")
    @classmethod
    def validate_reactive_limits(cls, v: float, info: Any) -> float:
        """Reactive power limits must be within a reasonable range."""
        if v < -9999.0 or v > 9999.0:
            raise ValueError(
                f"Reactive power limit out of reasonable range (-9999 to 9999), got {v}",
            )
        return v


# ─── LineSpec ────────────────────────────────────────────────────────────────


class LineSpec(_BaseSpecModel):
    """Transmission line specification."""

    line_id: int = Field(validation_alias=AliasChoices("line_id", "branch_id", "id"))
    from_bus_id: int = Field(validation_alias=AliasChoices("from_bus_id", "from_bus", "from"))
    to_bus_id: int = Field(validation_alias=AliasChoices("to_bus_id", "to_bus", "to"))
    r1: float = Field(default=0.01, validation_alias=AliasChoices("r1", "resistance", "r"))
    x1: float = Field(default=0.05, validation_alias=AliasChoices("x1", "reactance", "x"))
    r0: float | None = None
    x0: float | None = None
    bshunt1: float = Field(
        default=0.02,
        validation_alias=AliasChoices("bshunt1", "b1", "bshunt", "susceptance", "b"),
    )
    bshunt0: float | None = Field(default=None, validation_alias=AliasChoices("bshunt0", "b0"))
    rating_mva: float | None = None

    @field_validator("r1", "x1", "r0", "x0")
    @classmethod
    def validate_impedance_values(cls, v: float | None, info: Any) -> float | None:
        """Impedance values must be non-negative."""
        if v is not None and v < 0:
            raise ValueError(f"{info.field_name} must be non-negative, got {v}")
        return v

    @field_validator("rating_mva")
    @classmethod
    def validate_rating(cls, v: float | None) -> float | None:
        """Line rating must be positive if provided."""
        if v is not None and v <= 0:
            raise ValueError(f"rating_mva must be positive, got {v}")
        return v

    @model_validator(mode="after")
    def validate_no_self_loop(self) -> LineSpec:
        """Line cannot connect a bus to itself (self-loop matrix singularity)."""
        if self.from_bus_id == self.to_bus_id:
            raise ValueError(
                f"Line {self.line_id} cannot have self-loop (from_bus_id == to_bus_id == {self.from_bus_id})"
            )
        return self


# ─── TransformerSpec ─────────────────────────────────────────────────────────


class TransformerSpec(_BaseSpecModel):
    """Transformer specification.

    2026-12-28 (launch remediation P0-C): optional zero-sequence / vector-group
    model. Backward compatible — every new field is optional and defaults to
    None. When no vector group is given the transformer provides NO zero-sequence
    external path (fail-closed, replacing the previous silent Z0=Z1 default);
    callers that legitimately need a Z0 path must declare the vector group or
    explicit r0/x0.
    """

    transformer_id: int
    from_bus_id: int
    to_bus_id: int
    r1: float = 0.0
    x1: float = 0.05
    tap_ratio: float = Field(default=1.0, validation_alias=AliasChoices("tap_ratio", "tap"))
    phase_shift_deg: float = Field(
        default=0.0,
        validation_alias=AliasChoices("phase_shift_deg", "phase_shift"),
    )
    vector_group: str | None = Field(
        default=None,
        validation_alias=AliasChoices("vector_group", "vector"),
        description="IEC winding group, e.g. Dyn11, YNd1, Yyn0, Yd1, ZNyn11. "
        "Letter case-insensitive; digit index optional.",
    )
    neutral_grounding: str | None = Field(
        default=None,
        validation_alias=AliasChoices("neutral_grounding", "grounding"),
        description="Explicit neutral grounding override for the star winding: "
        "'solid' | 'impedance' | 'ungrounded'. Takes precedence over the vector "
        "group's N/n suffix when provided.",
    )
    r0: float | None = Field(default=None, description="Explicit zero-sequence resistance (pu).")
    x0: float | None = Field(default=None, description="Explicit zero-sequence reactance (pu).")

    @field_validator("vector_group")
    @classmethod
    def validate_vector_group(cls, v: str | None) -> str | None:
        """Vector group must match IEC winding-letter syntax (e.g. Dyn11, YNd1)."""
        import re as _re

        if v is None:
            return v
        cleaned = str(v).strip().upper()
        if not _re.fullmatch(
            r"(?:Y|D|Z)N?(?:Y|D|Z)N?\d{0,2}|ZN\d{0,2}", cleaned
        ):
            raise ValueError(
                f"vector_group {v!r} is not a valid IEC winding group "
                "(expected e.g. Dyn11, YNd1, Yyn0, Yd1, ZNyn11)"
            )
        return cleaned

    @field_validator("neutral_grounding")
    @classmethod
    def validate_neutral_grounding(cls, v: str | None) -> str | None:
        if v is None:
            return v
        cleaned = str(v).strip().lower()
        if cleaned not in ("solid", "impedance", "ungrounded"):
            raise ValueError(
                f"neutral_grounding must be one of solid|impedance|ungrounded, got {v!r}"
            )
        return cleaned

    @field_validator("x1")
    @classmethod
    def validate_reactance_positive(cls, v: float) -> float:
        """Transformer reactance must be strictly positive."""
        if v <= 0:
            raise ValueError(f"x1 must be positive, got {v}")
        return v

    @field_validator("tap_ratio")
    @classmethod
    def validate_tap_ratio(cls, v: float) -> float:
        """Transformer tap ratio must be reasonable (0.5–2.0 pu)."""
        if v < 0.5 or v > 2.0:
            raise ValueError(f"tap_ratio must be between 0.5 and 2.0 pu, got {v}")
        return v

    @field_validator("phase_shift_deg")
    @classmethod
    def validate_phase_shift(cls, v: float) -> float:
        """Phase shift must be within -180 to +180 degrees."""
        if v < -180.0 or v > 180.0:
            raise ValueError(f"phase_shift_deg must be between -180 and 180, got {v}")
        return v

    @model_validator(mode="after")
    def validate_no_self_loop(self) -> TransformerSpec:
        """Transformer cannot connect a bus to itself."""
        if self.from_bus_id == self.to_bus_id:
            raise ValueError(
                f"from_bus_id and to_bus_id cannot be the same (got {self.from_bus_id})"
            )
        return self


# ─── GeneratorSpec ───────────────────────────────────────────────────────────


class GeneratorSpec(_BaseSpecModel):
    """Generator specification."""

    # 2026-12-24 (benchmark remediation P1): generator_id is optional.
    # Official case-file formats (MATPOWER mpc.gen, OpenDSS, CIGRE tables) carry
    # NO generator identifier — the deterministic mapping (assumptions.md §A3)
    # emits generators without ids. SystemSpec auto-assigns sequential ids for
    # any generator left with None (documented normalization, input order).
    generator_id: int | None = None
    bus_id: int
    r1: float = 0.0
    x1: float = Field(default=0.2, validation_alias=AliasChoices("x1", "xd_pu", "xdash"))
    r2: float | None = None
    x2: float | None = None
    r0: float | None = None
    x0: float | None = None
    internal_voltage_mag: float = Field(
        default=1.05,
        validation_alias=AliasChoices("internal_voltage_mag", "voltage_setpoint", "v_setpoint"),
    )
    internal_voltage_ang_deg: float = Field(
        default=0.0,
        validation_alias=AliasChoices("internal_voltage_ang_deg", "voltage_angle"),
    )
    power_real: float | None = Field(
        default=None,
        validation_alias=AliasChoices("power_real", "pg"),
    )
    power_reactive: float | None = Field(
        default=None,
        validation_alias=AliasChoices("power_reactive", "qg"),
    )
    max_power_reactive: float | None = Field(
        default=None,
        validation_alias=AliasChoices("max_power_reactive", "q_max"),
    )
    min_power_reactive: float | None = Field(
        default=None,
        validation_alias=AliasChoices("min_power_reactive", "q_min"),
    )

    @field_validator("x1")
    @classmethod
    def validate_reactance_positive(cls, v: float) -> float:
        """Generator reactance must be strictly positive."""
        if v <= 0:
            raise ValueError(f"x1 must be positive, got {v}")
        return v

    @field_validator("internal_voltage_mag")
    @classmethod
    def validate_voltage_magnitude(cls, v: float) -> float:
        """Voltage magnitude must be within physical bounds (0.5–1.5 pu)."""
        if v < 0.5 or v > 1.5:
            raise ValueError(f"internal_voltage_mag must be between 0.5 and 1.5 pu, got {v}")
        return v


# ─── LoadSpec ────────────────────────────────────────────────────────────────


class LoadSpec(_BaseSpecModel):
    """Load specification."""

    load_id: int
    bus_id: int
    p_mw: float = Field(
        default=0.0,
        validation_alias=AliasChoices("p_mw", "power_real", "load_power_real"),
    )
    q_mvar: float = Field(
        default=0.0,
        validation_alias=AliasChoices("q_mvar", "power_reactive", "load_power_reactive"),
    )
    constant_impedance: bool = False

    @field_validator("p_mw", "q_mvar")
    @classmethod
    def validate_power_finite_and_bounded(cls, v: float, info: Any) -> float:
        """Load power must be finite and within reasonable physical bounds."""
        import math

        if math.isnan(v) or math.isinf(v):
            raise ValueError(f"{info.field_name} must be a finite number, got {v}")
        if abs(v) > 1e6:
            raise ValueError(f"{info.field_name} is unreasonably large ({v}), max is 1e6 MW/MVAR")
        return v


# ─── MotorSpec ───────────────────────────────────────────────────────────────


class MotorSpec(_BaseSpecModel):
    """Motor (or aggregated MV/LV motor group) specification — IEC 60909-0:2016 §3.8.

    Motors contribute to the positive- and negative-sequence short-circuit
    networks only (Ik″, ip, id). They have NO zero-sequence external path
    (delta or ungrounded-star windings) — modeled accordingly in System.

    The locked-rotor ratio I_LR/I_rM defaults to 5.0 — the IEC §3.8 average for
    aggregated MV motor groups (individual machines may override with their
    nameplate ratio). Z_M = (1/(I_LR/I_rM))·(U_rM²/S_rM); in per-unit on the
    system base with the motor at the bus's nominal voltage: X_M = base_mva/(S_rM·ratio).
    """

    motor_id: int
    bus_id: int
    rating_mva: float = Field(
        validation_alias=AliasChoices("rating_mva", "s_mva", "rated_mva", "mva"),
        description="Aggregate machine (or group) rating S_rM in MVA.",
    )
    kv: float | None = Field(
        default=None,
        description="Rated voltage kV. Defaults to the bus nominal voltage.",
    )
    locked_rotor_ratio: float = Field(
        default=5.0,
        validation_alias=AliasChoices("locked_rotor_ratio", "i_lr_over_i_r", "ilr_ratio"),
        description="I_LR/I_rM locked-rotor ratio (IEC §3.8; MV group average 5.0).",
    )

    @field_validator("rating_mva")
    @classmethod
    def validate_rating(cls, v: float) -> float:
        if v <= 0:
            raise ValueError(f"rating_mva must be positive, got {v}")
        if v > 1e5:
            raise ValueError(f"rating_mva is unreasonably large ({v}), max 1e5 MVA")
        return v

    @field_validator("locked_rotor_ratio")
    @classmethod
    def validate_locked_rotor(cls, v: float) -> float:
        if not (1.0 <= v <= 10.0):
            raise ValueError(
                f"locked_rotor_ratio must be within [1, 10] (IEC §3.8 machine range), got {v}"
            )
        return v


# ─── SystemSpec ──────────────────────────────────────────────────────────────


class SystemSpec(_BaseSpecModel):
    """Complete power-system specification for a study."""

    base_mva: float = Field(
        default=100.0,
        validation_alias=AliasChoices("base_mva", "sbase", "base_mva"),
    )
    buses: list[BusSpec] = Field(default_factory=list)
    lines: list[LineSpec] = Field(
        default_factory=list,
        validation_alias=AliasChoices("lines", "branches"),
    )
    transformers: list[TransformerSpec] = Field(default_factory=list)
    generators: list[GeneratorSpec] = Field(default_factory=list)
    loads: list[LoadSpec] = Field(default_factory=list)
    motors: list[MotorSpec] = Field(
        default_factory=list,
        description="Motor / aggregated motor-group elements (IEC 60909 §3.8 short-circuit contribution).",
    )

    @field_validator("buses")
    @classmethod
    def validate_buses_count(cls, v: list[BusSpec]) -> list[BusSpec]:
        """Limit maximum number of buses to prevent memory exhaustion."""
        if len(v) > 10000:
            raise ValueError(f"Too many buses ({len(v)}), maximum allowed is 10000")
        return v

    @field_validator("base_mva")
    @classmethod
    def validate_base_mva(cls, v: float) -> float:
        """Base MVA must be positive and within a reasonable range (1–10000)."""
        if v <= 0:
            raise ValueError(f"base_mva must be positive, got {v}")
        if v > 10000:
            raise ValueError(f"base_mva is unreasonably large ({v}), max is 10000")
        return v

    def validate_references(self) -> None:
        """Reject system if any line, transformer, generator, or load references a nonexistent bus."""
        known_bus_ids = {b.bus_id for b in self.buses}
        for l in self.lines:
            if l.from_bus_id not in known_bus_ids:
                raise ValueError(
                    f"Line {l.line_id} references unknown bus {l.from_bus_id} (from_bus_id)"
                )
            if l.to_bus_id not in known_bus_ids:
                raise ValueError(
                    f"Line {l.line_id} references unknown bus {l.to_bus_id} (to_bus_id)"
                )
        for t in self.transformers:
            if t.from_bus_id not in known_bus_ids:
                raise ValueError(
                    f"Transformer {t.transformer_id} references unknown bus {t.from_bus_id} (from_bus_id)"
                )
            if t.to_bus_id not in known_bus_ids:
                raise ValueError(
                    f"Transformer {t.transformer_id} references unknown bus {t.to_bus_id} (to_bus_id)"
                )
        for g in self.generators:
            if g.bus_id not in known_bus_ids:
                raise ValueError(f"Generator {g.generator_id} references unknown bus {g.bus_id}")
        for ld in self.loads:
            if ld.bus_id not in known_bus_ids:
                raise ValueError(f"Load {ld.load_id} references unknown bus {ld.bus_id}")
        for m in self.motors:
            if m.bus_id not in known_bus_ids:
                raise ValueError(f"Motor {m.motor_id} references unknown bus {m.bus_id}")

    @model_validator(mode="after")
    def _assign_missing_generator_ids(self) -> SystemSpec:
        """Deterministically auto-assign ids to generators that arrive without one.

        Official case files (MATPOWER mpc.gen, CIGRE tables) have no generator
        ids. Assignment is sequential (1..N) over input order, skipping ids
        already present, so the normalization is fully deterministic (R6).
        """
        used = {g.generator_id for g in self.generators if g.generator_id is not None}
        next_id = max(used) if used else 0
        for g in self.generators:
            if g.generator_id is None:
                next_id += 1
                while next_id in used:
                    next_id += 1
                g.generator_id = next_id
                used.add(next_id)
        return self

    @model_validator(mode="after")
    def validate_no_duplicate_loads(self) -> SystemSpec:
        """Validate bus-field vs loads-array load definitions.

        2026-12-24 (benchmark remediation P1/P2):
        * ``constant_impedance=True`` LoadSpec entries are SHUNT elements (mapped
          from MATPOWER bus Gs/Bs columns per assumptions.md §A8) — they are a
          different physical element from the constant-power bus loads and are
          always accepted alongside them.
        * A constant-power LoadSpec on a bus that already carries bus-field load
          is accepted ONLY when the values are identical (idempotent duplicate —
          counted once); conflicting values remain rejected as ambiguous.
        """
        bus_loads: dict[int, tuple[float, float]] = {}
        for b in self.buses:
            p = float(getattr(b, "load_power_real", 0.0) or 0.0)
            q = float(getattr(b, "load_power_imag", 0.0) or 0.0)
            if p != 0.0 or q != 0.0:
                bus_loads[b.bus_id] = (p, q)

        for ld in self.loads:
            if ld.bus_id not in bus_loads:
                continue
            if ld.constant_impedance:
                # Shunt element (mapped Gs/Bs) — coexists with constant-power
                # bus loads by definition (frozen assumption A8).
                continue
            p_field, q_field = bus_loads[ld.bus_id]
            tol = 1e-9 * max(1.0, abs(p_field), abs(q_field))
            same = abs(float(ld.p_mw) - p_field) <= tol and abs(float(ld.q_mvar) - q_field) <= tol
            if not same:
                raise ValueError(
                    f"Bus {ld.bus_id} has conflicting load definitions: bus fields "
                    f"({p_field}, {q_field}) vs loads array (load_id {ld.load_id}: "
                    f"{ld.p_mw}, {ld.q_mvar}). Ambiguous duplicate load definition is rejected."
                )
        return self


# ─── StudyRequest ────────────────────────────────────────────────────────────


# Full superset of allowed study types (API layer accepts all of these; the
# service layer may narrow the set at runtime based on USE_ETAP).
_ALLOWED_STUDY_TYPES: frozenset[str] = frozenset(
    {
        "load_flow",
        "short_circuit",
        "fault",
        "arc_flash",
        "protection_coordination",
        "coordination",
        "motor_starting",
        "harmonic_analysis",
        "optimal_power_flow",
        "transient_stability",
        "cable_sizing",
        "earth_grid",
        "renewable_integration",
        "battery_storage",
        "scada",
        "digital_twin",
        "generative_design",
        "ahmed_etap_orchestration",
        "ahmed_etap",
        "breaker_duty",
        "etap_load_flow",
        "etap_short_circuit",
        "etap_arc_flash",
        "etap_harmonic_analysis",
        "etap_optimal_power_flow",
        "etap_motor_starting",
        "etap_protection_coordination",
        # ETAP Expert skill — 6-step workflow with Format A/B/C/D responses
        "etap_expert",
        # ETAP GUI Agent — Computer Use Agent for desktop apps (ETAP, Revit, AutoCAD, etc.)
        "etap_gui",
        # Optimization Specialist Agent (M3.5)
        "optimization",
    }
)


class StudyRequest(_BaseSpecModel):
    """Request to run a power-system study."""

    study_type: str = Field(..., description="Type of study to run")
    system: SystemSpec | None = Field(
        default=None,
        validation_alias=AliasChoices("system", "system_spec"),
    )
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("parameters", "params"),
        description="Engineering parameters for the study execution",
    )
    dry_run: bool = Field(
        default=False,
        description="If True, validates schema, system model, and preconditions without executing engineering solver",
    )
    task_id: str | None = None
    use_etap: bool = Field(
        default=False,
        description="If True, route to ETAP provider instead of native engine",
    )
    etap_project_path: str | None = None
    pe_stamp: dict[str, Any] | None = Field(
        default=None,
        description="Professional Engineer (PE) stamp for regulated studies",
    )
    project_id: str | None = Field(
        default=None,
        description="Associated customer project ID for persistent model storage and audit binding",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Execution and lifecycle metadata (e.g., pilot_opt_in, execution_policy)",
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_study_request_input(cls, data: Any) -> Any:
        """Normalize legacy UI and API request shapes.

        - Aliases 'params' to 'parameters' if 'parameters' is not explicitly set.
        - If 'params' or 'parameters' contains an embedded 'system' and top-level 'system' is absent,
          lifts 'system' to the top level.
        - Preserves all valid non-default engineering inputs without silent dropping.
        """
        if isinstance(data, dict):
            # Normalization of params -> parameters
            raw_params = data.get("parameters")
            if raw_params is None and "params" in data:
                raw_params = data.get("params")
                data["parameters"] = raw_params
            elif isinstance(raw_params, dict) and not raw_params and data.get("params"):
                data["parameters"] = data.get("params")
                raw_params = data["parameters"]

            # If embedded system in parameters/params
            if isinstance(raw_params, dict) and "system" in raw_params:
                if "system" not in data and "system_spec" not in data:
                    data["system"] = raw_params.get("system")

            # dry_run boolean normalization
            if "dry_run" in data and not isinstance(data["dry_run"], bool):
                data["dry_run"] = str(data["dry_run"]).lower() in ("true", "1", "yes")

        return data

    @field_validator("parameters")
    @classmethod
    def validate_parameters_count(cls, v: dict[str, Any]) -> dict[str, Any]:
        """Limit parameter keys count to prevent OOM."""
        if len(v) > 100:
            raise ValueError(f"Too many parameter keys ({len(v)}), maximum is 100")
        return v

    @field_validator("etap_project_path")
    @classmethod
    def validate_etap_project_path(cls, v: str | None) -> str | None:
        """Validate ETAP project path to prevent directory traversal or invalid paths."""
        if v is None:
            return v
        if ".." in v:
            raise ValueError("etap_project_path cannot contain path traversal ('..')")
        if v.startswith("/"):
            raise ValueError(
                "etap_project_path cannot start with '/' (must be Windows path or relative)"
            )
        return v

    @field_validator("study_type")
    @classmethod
    def validate_study_type(cls, v: str) -> str:
        """Normalize and validate a study type string (load_flow/short_circuit/etc).

        Accepts the full superset of allowed types. If USE_ETAP=false at
        runtime, callers that want to reject ETAP-prefixed types should
        do so explicitly after validation.
        """
        v = v.lower().strip()
        if v == "ahmed_etap":
            v = "ahmed_etap_orchestration"
        if v not in _ALLOWED_STUDY_TYPES:
            raise ValueError(f"study_type must be one of {sorted(_ALLOWED_STUDY_TYPES)}")
        return v

    @model_validator(mode="after")
    def validate_study_request_parameters(self) -> StudyRequest:
        """Validate study-specific parameters fail-closed."""
        st = self.study_type.lower().replace("-", "_").strip()
        if st in ("short_circuit", "fault", "fault_analysis"):
            if self.system is not None:
                bus_ids = {b.bus_id for b in self.system.buses}
                bid = self.parameters.get("bus_id")
                if bid is not None:
                    try:
                        bid_int = int(bid)
                        if bid_int not in bus_ids:
                            raise ValueError(
                                f"bus_id {bid} specified in parameters not found in system buses {sorted(bus_ids)}"
                            )
                    except (ValueError, TypeError) as e:
                        if "not found in system buses" in str(e):
                            raise
                        raise ValueError(f"Invalid bus_id '{bid}' in parameters") from e
                elif not bus_ids:
                    raise ValueError("System must contain at least one bus for short_circuit study")
                ft = self.parameters.get("fault_type")
                if ft is not None:
                    allowed_ft = {
                        "three_phase",
                        "line_to_ground",
                        "line_to_line",
                        "double_line_to_ground",
                        "slg",
                        "ll",
                        "llg",
                    }
                    if str(ft).lower().strip() not in allowed_ft:
                        raise ValueError(
                            f"Invalid fault_type '{ft}'. Allowed types: {sorted(allowed_ft)}"
                        )
        return self


# ─── StudyResult / CanonicalExecutionResult ─────────────────────────────────


def _normalize_compliance_status(value: Any) -> str | None:
    """Normalize compliance_status scalars or per-bus boolean maps to a summary string."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if not value:
            return None
        return "COMPLIANT" if all(bool(v) for v in value.values()) else "NON_COMPLIANT"
    return str(value)


class StudyResult(_BaseSpecModel):
    """Canonical unified execution result for all engineering studies (Phase 12).

    Unifies native, agent, ETAP, and external solver outputs into a single
    governed result contract with provenance, validation state, and risk scoring.
    """

    # Core Execution & Identity
    execution_id: str | None = None
    request_id: str | None = None
    tenant_id: str | None = None
    capability_id: str = ""
    capability_version: str = "1.0.0"

    # Status & Provider
    status: str = "completed"  # "completed", "failed", "invalid"
    success: bool = True
    provider: str = "native"
    executor_kind: str = "native"  # "native", "agent", "etap", "external_service", "composite"
    solver: str = ""
    engine_version: str = "2.1.0"

    # Hashes & Identity
    input_snapshot_hash: str = ""
    system_snapshot_hash: str = ""
    parameter_hash: str = ""

    # Primary Payload (Unified)
    result: dict[str, Any] = Field(default_factory=dict)
    data: dict[str, Any] = Field(default_factory=dict)
    results: dict[str, Any] = Field(default_factory=dict)

    # Validation & Risk (Phase 13 Authority)
    validation_status: bool = True
    validation_report: dict[str, Any] = Field(default_factory=dict)
    risk_class: str = "low"
    risk_score: float = 0.0

    # Diagnostics & Messages
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    # Provenance & Audit
    provenance: dict[str, Any] = Field(default_factory=dict)
    trace_id: str = ""
    task_id: str | None = None
    result_id: str | None = Field(
        default=None,
        description="P5 ResultStore id — returned after a completed study is persisted",
        # M2 wire contract: the public HTTP JSON exposes this field as
        # ``resultId`` (camelCase) to match the TypeScript client
        # (``EngineeringServiceResult.resultId``). FastAPI serialises
        # response models with ``by_alias=True``, so the HTTP body carries
        # ``resultId`` while internal Python code keeps using
        # ``result.result_id`` (``model_dump()`` without ``by_alias``).
        serialization_alias="resultId",
    )
    created_at: float | str = 0.0
    completed_at: float | str = 0.0
    approval_state: dict[str, Any] | None = None

    # Legacy fields
    execution_time_sec: float = 0.0
    study_type: str = ""
    pe_stamp: dict[str, Any] | None = Field(
        default=None,
        description="Professional Engineer (PE) stamp for regulated studies",
    )
    compliance_status: str | None = None
    compliance_disclaimer: str | None = None
    disclaimer: str | None = None

    @field_validator("compliance_status", mode="before")
    @classmethod
    def _coerce_compliance_status(cls, v: Any) -> str | None:
        return _normalize_compliance_status(v)

    @model_validator(mode="before")
    @classmethod
    def sync_data_and_results(cls, data: Any) -> Any:
        """Pydantic validator: coerce arbitrary data into JSON-safe form and synchronize canonical result fields."""
        if isinstance(data, dict):
            # Sync payload across result, data, and results
            payload = data.get("result") or data.get("data") or data.get("results") or {}
            if "data" not in data or not data["data"]:
                data["data"] = payload
            if "results" not in data or not data["results"]:
                data["results"] = payload
            if "result" not in data or not data["result"]:
                data["result"] = payload

            # Sync compliance metadata
            if isinstance(payload, dict):
                comp_status = payload.get("compliance_status") or payload.get("compliance")
                if comp_status and not data.get("compliance_status"):
                    data["compliance_status"] = _normalize_compliance_status(comp_status)
                comp_disc = payload.get("compliance_disclaimer") or payload.get("safety_warning")
                if comp_disc and not data.get("compliance_disclaimer"):
                    data["compliance_disclaimer"] = comp_disc

            # Sync study_type and capability_id
            if data.get("study_type") and not data.get("capability_id"):
                data["capability_id"] = data["study_type"]
            elif data.get("capability_id") and not data.get("study_type"):
                data["study_type"] = data["capability_id"]

            # Sync success and status
            if "status" in data and data["status"]:
                st = str(data["status"]).lower()
                if "success" not in data:
                    data["success"] = st in ("completed", "success", "ok")
            elif "success" in data:
                data["status"] = "completed" if data["success"] else "failed"

            # Sync task_id and execution_id
            if data.get("task_id") and not data.get("execution_id"):
                data["execution_id"] = data["task_id"]
            elif data.get("execution_id") and not data.get("task_id"):
                data["task_id"] = data["execution_id"]

        return data

    def to_canonical_dict(self) -> dict[str, Any]:
        """Convert result into standard CanonicalExecutionResult dictionary."""
        return self.model_dump()


# Canonical alias for Phase 12 contract
CanonicalExecutionResult = StudyResult

__all__ = [
    "BusSpec",
    "LineSpec",
    "TransformerSpec",
    "GeneratorSpec",
    "LoadSpec",
    "SystemSpec",
    "PhysicalOperatingBounds",
    "StudyRequest",
    "StudyResult",
    "CanonicalExecutionResult",
]


# Silence flake8/ruff "imported but unused" for `os` if it's only used inside
# a docstring reference above. Currently unused; kept for future ETAP-gating.
_ = os
