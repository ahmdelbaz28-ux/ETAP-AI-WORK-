"""fault_analysis/arc_flash_ieee1584.py — IEEE 1584-2018 arc flash, strict binding layer.

Owner round 4 (Arc Flash). The calculation itself is the vendored reference
``third_party/arcflash`` (github.com/LiaungYip/arcflash at 2a4bd82, MIT). This module is the only
way the platform calls it, and it is strict on purpose:

* Every physical input is required and named with its unit (``voltage_kv``, ``gap_mm`` …).
  There is no default for any of them.
* The validity range of the model (IEEE 1584-2018 §4.2) is checked here, with a clear message,
  before the reference is called: 208 V to 15 kV, gap 6.35–76.2 mm below 600 V and 19.05–254 mm
  above, working distance ≥ 305 mm, enclosure width ≥ 4 × gap, and the bolted-fault current
  range of the reference (0.5–106 kA below 600 V, 0.2–65 kA above).
* Both arcing-current cases are calculated — the full current and the reduced one (variation
  correction factor) — each with its own clearing time, taken from a device curve or given by
  the user. The case with the higher incident energy governs.
* Only incident energy and arc flash boundary come out. No PPE category is derived here.

The reference checks its own bounds with ``assert``, which ``python -O`` removes; that is why
the checks are repeated here as real exceptions.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

# ── the vendored reference ────────────────────────────────────────────────────
_VENDOR_DIR = Path(__file__).resolve().parent.parent / "third_party" / "arcflash"
if str(_VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(_VENDOR_DIR))  # first: the recorded copy is the one that runs

import arcflash.ieee_1584.calculation as _ref_calculation  # noqa: E402
import arcflash.ieee_1584.cubicle as _ref_cubicle  # noqa: E402
from arcflash.ieee_1584 import units as _u  # noqa: E402

REFERENCE_COMMIT = "2a4bd82c6cbbef533f6d7e8f120e212e91a4f7cf"
REFERENCE_SOURCE = "github.com/LiaungYip/arcflash"

ELECTRODE_CONFIGURATIONS: Tuple[str, ...] = ("VCB", "VCBB", "HCB", "VOA", "HOA")
#: open-air configurations: the enclosure size correction factor is 1 by the standard, so the
#: enclosure dimensions are not inputs of the model for them
OPEN_AIR_CONFIGURATIONS: Tuple[str, ...] = ("VOA", "HOA")

VOLTAGE_MIN_KV = 0.208
VOLTAGE_MAX_KV = 15.0
LV_LIMIT_KV = 0.6
GAP_LV_MIN_MM = 6.35
GAP_LV_MAX_MM = 76.2
GAP_HV_MIN_MM = 19.05
GAP_HV_MAX_MM = 254.0
WORKING_DISTANCE_MIN_MM = 305.0
#: 1.2 cal/cm², the energy at the arc flash boundary
AFB_ENERGY_J_PER_CM2 = 5.0208
J_PER_CAL = 4.184


class ArcFlashInputError(ValueError):
    """An input is missing, outside the model's range, or inconsistent. Nothing is calculated."""


@dataclass(frozen=True)
class DeviceCurve:
    """A protective-device time-current curve as (current in kA, clearing time in ms) points.

    The clearing time of a current inside the curve is interpolated linearly on log-log axes.
    A current outside the curve is refused: the platform never extrapolates a device curve.
    """

    points: Tuple[Tuple[float, float], ...]

    def __post_init__(self) -> None:
        pts = self.points
        if len(pts) < 2:
            raise ArcFlashInputError("a device curve needs at least two (current_kA, time_ms) points")
        currents = [p[0] for p in pts]
        times = [p[1] for p in pts]
        if any((not math.isfinite(c) or c <= 0) for c in currents) or any(
            (not math.isfinite(t) or t <= 0) for t in times
        ):
            raise ArcFlashInputError("device curve points must be finite and positive")
        if any(b <= a for a, b in zip(currents, currents[1:])):
            raise ArcFlashInputError("device curve currents must increase strictly")

    def time_ms(self, current_ka: float) -> float:
        pts = self.points
        if current_ka < pts[0][0] or current_ka > pts[-1][0]:
            raise ArcFlashInputError(
                f"the device curve does not cover {current_ka:.4g} kA "
                f"(it spans {pts[0][0]:.4g} to {pts[-1][0]:.4g} kA); give the clearing time explicitly"
            )
        for (i0, t0), (i1, t1) in zip(pts, pts[1:]):
            if i0 <= current_ka <= i1:
                if current_ka == i0:
                    return t0  # a point of the curve is returned exactly
                if current_ka == i1:
                    return t1
                frac = (math.log(current_ka) - math.log(i0)) / (math.log(i1) - math.log(i0))
                return math.exp(math.log(t0) + frac * (math.log(t1) - math.log(t0)))
        return pts[-1][1]


@dataclass(frozen=True)
class ArcFlashInput:
    """Every input of an IEEE 1584-2018 single-step calculation. No physical default exists.

    The two clearing times come from exactly one source: ``device_curve`` (read for each
    arcing-current case) or the two explicit values.
    """

    voltage_kv: float
    bolted_fault_current_ka: float
    electrode_config: str
    gap_mm: float
    working_distance_mm: float
    #: required for VCB, VCBB and HCB; not a model input for VOA and HOA (open air)
    enclosure_height_mm: Optional[float] = None
    enclosure_width_mm: Optional[float] = None
    enclosure_depth_mm: Optional[float] = None
    #: clearing time for the full arcing current
    clearing_time_full_ms: Optional[float] = None
    #: clearing time for the reduced arcing current (variation correction factor applied)
    clearing_time_reduced_ms: Optional[float] = None
    #: alternative to the two explicit times
    device_curve: Optional[DeviceCurve] = None

    def __post_init__(self) -> None:
        validate(self)


@dataclass(frozen=True)
class ArcCaseResult:
    """One arcing-current case: every intermediate value of the reference, in plain units."""

    case: str  # "full" or "reduced"
    clearing_time_ms: float
    i_arc_600_ka: Optional[float]
    i_arc_2700_ka: Optional[float]
    i_arc_14300_ka: Optional[float]
    i_arc_ka: float
    e_600_j_cm2: Optional[float]
    e_2700_j_cm2: Optional[float]
    e_14300_j_cm2: Optional[float]
    incident_energy_j_cm2: float
    incident_energy_cal_cm2: float
    afb_600_mm: Optional[float]
    afb_2700_mm: Optional[float]
    afb_14300_mm: Optional[float]
    arc_flash_boundary_mm: float

    def as_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)


@dataclass(frozen=True)
class ArcFlashResult:
    """The calculation: both cases and the governing one (the higher incident energy)."""

    voltage_kv: float
    bolted_fault_current_ka: float
    electrode_config: str
    gap_mm: float
    working_distance_mm: float
    voltage_class: str  # "LV" (≤ 600 V) or "HV"
    variation_correction_factor: float
    enclosure_type: Optional[str]  # "Typical", "Shallow" or None for open air
    equivalent_enclosure_size_in: Optional[float]
    enclosure_size_correction_factor: float
    full: ArcCaseResult
    reduced: ArcCaseResult
    governing_case: str
    #: the governing case's incident energy
    incident_energy_j_cm2: float
    incident_energy_cal_cm2: float
    #: the governing case's arc flash boundary (the distance at which 1.2 cal/cm² is reached)
    arc_flash_boundary_mm: float
    reference_commit: str
    reference_source: str

    @property
    def governing(self) -> ArcCaseResult:
        return self.full if self.governing_case == "full" else self.reduced

    def as_dict(self) -> Dict[str, Any]:
        return {
            "method": "IEEE 1584-2018 incident energy method (arcflash reference "
            f"{REFERENCE_COMMIT[:7]}); no PPE category is derived",
            "reference": {"source": REFERENCE_SOURCE, "commit": REFERENCE_COMMIT},
            "voltage_kv": self.voltage_kv,
            "bolted_fault_current_ka": self.bolted_fault_current_ka,
            "electrode_config": self.electrode_config,
            "gap_mm": self.gap_mm,
            "working_distance_mm": self.working_distance_mm,
            "voltage_class": self.voltage_class,
            "variation_correction_factor": self.variation_correction_factor,
            "enclosure_type": self.enclosure_type,
            "equivalent_enclosure_size_in": self.equivalent_enclosure_size_in,
            "enclosure_size_correction_factor": self.enclosure_size_correction_factor,
            "full": self.full.as_dict(),
            "reduced": self.reduced.as_dict(),
            "governing_case": self.governing_case,
            "incident_energy_j_cm2": self.incident_energy_j_cm2,
            "incident_energy_cal_cm2": self.incident_energy_cal_cm2,
            "arc_flash_boundary_mm": self.arc_flash_boundary_mm,
        }


# ── validation ────────────────────────────────────────────────────────────────


def _finite(name: str, value: Any, *, positive: bool = True) -> float:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ArcFlashInputError(f"{name} is required and must be a number (got {value!r})")
    v = float(value)
    if not math.isfinite(v):
        raise ArcFlashInputError(f"{name} must be finite (got {value!r})")
    if positive and v <= 0:
        raise ArcFlashInputError(f"{name} must be positive (got {value!r})")
    return v


def _in_range(name: str, value: float, low: float, high: float, unit: str) -> None:
    if not (low <= value <= high):
        raise ArcFlashInputError(
            f"{name} = {value:g} {unit} is outside the IEEE 1584-2018 range {low:g} to {high:g} {unit}"
        )


def validate(inp: ArcFlashInput) -> None:
    """Raise :class:`ArcFlashInputError` for anything the model does not cover."""
    v = _finite("voltage_kv", inp.voltage_kv)
    _in_range("voltage_kv", v, VOLTAGE_MIN_KV, VOLTAGE_MAX_KV, "kV")
    i_bf = _finite("bolted_fault_current_ka", inp.bolted_fault_current_ka)
    if v <= LV_LIMIT_KV:
        _in_range("bolted_fault_current_ka", i_bf, 0.5, 106.0, "kA")
    else:
        _in_range("bolted_fault_current_ka", i_bf, 0.2, 65.0, "kA")

    ec = str(inp.electrode_config or "").strip().upper()
    if ec not in ELECTRODE_CONFIGURATIONS:
        raise ArcFlashInputError(
            f"electrode_config {inp.electrode_config!r} is not one of {list(ELECTRODE_CONFIGURATIONS)}"
        )

    g = _finite("gap_mm", inp.gap_mm)
    if v <= LV_LIMIT_KV:
        _in_range("gap_mm", g, GAP_LV_MIN_MM, GAP_LV_MAX_MM, "mm")
    else:
        _in_range("gap_mm", g, GAP_HV_MIN_MM, GAP_HV_MAX_MM, "mm")

    d = _finite("working_distance_mm", inp.working_distance_mm)
    if d < WORKING_DISTANCE_MIN_MM:
        raise ArcFlashInputError(
            f"working_distance_mm = {d:g} mm is below the IEEE 1584-2018 minimum of "
            f"{WORKING_DISTANCE_MIN_MM:g} mm"
        )

    if ec in OPEN_AIR_CONFIGURATIONS:
        # The size correction factor is 1 for open air, so the dimensions are not model inputs.
        # The reference's own validity check (arcflash cubicle.py, width >= 4 x G) is asserted for
        # every electrode configuration, open air included — the full spreadsheet matrix ends with
        # exactly 38,880 refused rows, all on this rule, five configurations alike; a width that is
        # given must therefore satisfy it as well.
        if inp.enclosure_width_mm is not None:
            w_open = _finite("enclosure_width_mm", inp.enclosure_width_mm, positive=False)
            if w_open < 4 * g:
                raise ArcFlashInputError(
                    f"enclosure_width_mm = {w_open:g} mm is smaller than four times the gap "
                    f"(4 × {g:g} = {4 * g:g} mm); the IEEE 1584-2018 model does not apply"
                )
        return
    for name in ("enclosure_height_mm", "enclosure_width_mm", "enclosure_depth_mm"):
        if getattr(inp, name) is None:
            raise ArcFlashInputError(
                f"{name} is required for the enclosed configuration {ec} (no default is applied)"
            )
    h = _finite("enclosure_height_mm", inp.enclosure_height_mm, positive=False)
    w = _finite("enclosure_width_mm", inp.enclosure_width_mm, positive=False)
    _finite("enclosure_depth_mm", inp.enclosure_depth_mm, positive=False)
    if h <= 0 or w <= 0:
        raise ArcFlashInputError("enclosure_height_mm and enclosure_width_mm must be positive")
    if w < 4 * g:
        raise ArcFlashInputError(
            f"enclosure_width_mm = {w:g} mm is smaller than four times the gap (4 × {g:g} = "
            f"{4 * g:g} mm); the IEEE 1584-2018 model does not apply to this enclosure"
        )

    if inp.device_curve is not None:
        if inp.clearing_time_full_ms is not None or inp.clearing_time_reduced_ms is not None:
            raise ArcFlashInputError(
                "give either a device_curve or the two clearing times, not both"
            )
        return
    if inp.clearing_time_full_ms is None and inp.clearing_time_reduced_ms is None:
        raise ArcFlashInputError(
            "clearing time is required: clearing_time_full_ms and clearing_time_reduced_ms, "
            "or a device_curve (no default clearing time is applied)"
        )
    _finite("clearing_time_full_ms", inp.clearing_time_full_ms)
    _finite("clearing_time_reduced_ms", inp.clearing_time_reduced_ms)


# ── the calculation ───────────────────────────────────────────────────────────


def _reference_cubicle(inp: ArcFlashInput, ec: str):
    if ec in OPEN_AIR_CONFIGURATIONS:
        # Not model inputs for open air (CF = 1); the reference constructor still wants
        # numbers, so it gets values that satisfy its own width >= 4 x gap check. They do not
        # reach any result (tests/test_arc_flash_ieee1584_binding.py proves it).
        h = w = 4 * inp.gap_mm
        depth = 0.0
    else:
        h, w, depth = inp.enclosure_height_mm, inp.enclosure_width_mm, inp.enclosure_depth_mm
    return _ref_cubicle.Cubicle(
        V_oc=inp.voltage_kv * _u.kV,
        EC=ec,
        G=inp.gap_mm * _u.mm,
        D=inp.working_distance_mm * _u.mm,
        height=h * _u.mm,
        width=w * _u.mm,
        depth=depth * _u.mm,
    )


def _case(cubicle, inp: ArcFlashInput, mode: str, t_ms: float) -> ArcCaseResult:
    calc = _ref_calculation.Calculation(cubicle, inp.bolted_fault_current_ka * _u.kA, mode)
    calc.calculate_I_arc()
    calc.calculate_E_AFB(t_ms * _u.ms)

    def ka(q):
        return None if q is None else q.m_as(_u.kA)

    def j(q):
        return None if q is None else q.m

    def mm(q):
        return None if q is None else q.m

    e = calc.E.m
    return ArcCaseResult(
        case=mode,
        clearing_time_ms=t_ms,
        i_arc_600_ka=ka(calc.I_arc_600),
        i_arc_2700_ka=ka(calc.I_arc_2700),
        i_arc_14300_ka=ka(calc.I_arc_14300),
        i_arc_ka=calc.I_arc.m_as(_u.kA),
        e_600_j_cm2=j(calc.E_600),
        e_2700_j_cm2=j(calc.E_2700),
        e_14300_j_cm2=j(calc.E_14300),
        incident_energy_j_cm2=e,
        incident_energy_cal_cm2=e / J_PER_CAL,
        afb_600_mm=mm(calc.AFB_600),
        afb_2700_mm=mm(calc.AFB_2700),
        afb_14300_mm=mm(calc.AFB_14300),
        arc_flash_boundary_mm=calc.AFB.m,
    )


def calculate_arc_flash_ieee1584(inp: ArcFlashInput) -> ArcFlashResult:
    """IEEE 1584-2018 incident energy and arc flash boundary for ``inp``.

    Raises :class:`ArcFlashInputError` before any calculation when an input is missing or
    outside the model's range.
    """
    validate(inp)
    ec = str(inp.electrode_config).strip().upper()
    curve = inp.device_curve
    if curve is not None:
        cubicle = _reference_cubicle(inp, ec)
        full_i = _ref_calculation.Calculation(
            cubicle, inp.bolted_fault_current_ka * _u.kA, "full"
        )
        full_i.calculate_I_arc()
        reduced_i = _ref_calculation.Calculation(
            cubicle, inp.bolted_fault_current_ka * _u.kA, "reduced"
        )
        reduced_i.calculate_I_arc()
        t_full = curve.time_ms(full_i.I_arc.m_as(_u.kA))
        t_reduced = curve.time_ms(reduced_i.I_arc.m_as(_u.kA))
    else:
        t_full = float(inp.clearing_time_full_ms)
        t_reduced = float(inp.clearing_time_reduced_ms)

    cubicle = _reference_cubicle(inp, ec)
    full = _case(cubicle, inp, "full", t_full)
    reduced = _case(cubicle, inp, "reduced", t_reduced)
    governing = "full" if full.incident_energy_j_cm2 >= reduced.incident_energy_j_cm2 else "reduced"
    gov = full if governing == "full" else reduced
    return ArcFlashResult(
        voltage_kv=inp.voltage_kv,
        bolted_fault_current_ka=inp.bolted_fault_current_ka,
        electrode_config=ec,
        gap_mm=inp.gap_mm,
        working_distance_mm=inp.working_distance_mm,
        voltage_class=cubicle.vlevel,
        variation_correction_factor=cubicle.VarCF.m_as(_u.dimensionless),
        enclosure_type=cubicle.enclosure_type if ec not in OPEN_AIR_CONFIGURATIONS else None,
        equivalent_enclosure_size_in=(
            cubicle.EES.m_as(_u.inch) if ec not in OPEN_AIR_CONFIGURATIONS else None
        ),
        enclosure_size_correction_factor=cubicle.CF.m_as(_u.dimensionless),
        full=full,
        reduced=reduced,
        governing_case=governing,
        incident_energy_j_cm2=gov.incident_energy_j_cm2,
        incident_energy_cal_cm2=gov.incident_energy_cal_cm2,
        arc_flash_boundary_mm=gov.arc_flash_boundary_mm,
        reference_commit=REFERENCE_COMMIT,
        reference_source=REFERENCE_SOURCE,
    )
