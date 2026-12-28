import logging
import math

import numpy as np

logger = logging.getLogger(__name__)


class System:
    __slots__ = (
        "base_mva",
        "base_kv",
        "buses",
        "lines",
        "transformers",
        "generators",
        "motors",
        "loads",
        "Ybus_seq",
        "_include_gen_impedance_pos",
        "_fault_gen_kg",
        "zero_seq_warnings",
    )

    # 2026-12-28 (launch remediation P0-C): tiny stray-capacitance grounding
    # admittance added to every bus in the ZERO-sequence network only. It keeps
    # Ybus(0) invertible for islands with no grounding path (delta-separated or
    # ungrounded buses) and yields the physically-correct ≈0 SLG current there,
    # replacing the previous silent Z0=Z1 assumption.
    ZERO_SEQ_STRAY_ADMITTANCE = 1e-9

    def __init__(self, base_mva=100.0, base_kv=None):
        """
        Initialize a Power System object.

        Parameters:
        base_mva (float): Base MVA for per-unit system (default 100.0).
        base_kv (float): System-wide base voltage in kV (optional).
        """
        self.base_mva = base_mva
        self.base_kv = base_kv
        self.buses = {}  # bus_id -> Bus
        self.lines = []  # list of Line
        self.transformers = []  # list of Transformer
        self.generators = []  # NOSONAR
        self.motors = []  # list of Motor (IEC 60909 §3.8 short-circuit contribution)
        self.loads = []  # list of Load
        self.Ybus_seq = {}  # NOSONAR IEEE/IEC notation for sequence-component Y-bus matrix  # sequence -> Ybus matrix
        self._include_gen_impedance_pos = False  # True for fault analysis, False for load flow
        # IEC 60909 clause 3.6 generator correction factor applied to the
        # positive-sequence generator impedance in FAULT mode only. Default 1.0
        # (no correction — deterministic when rated machine data is absent).
        self._fault_gen_kg = 1.0
        # Modeling assumptions surfaced during zero-sequence construction
        # (estimated ZT0, conservative line Z0 default, blocked paths).
        self.zero_seq_warnings: list[str] = []

    def add_bus(self, bus):
        """Add a bus to the system and invalidate cached Ybus."""
        self.buses[bus.bus_id] = bus
        self.Ybus_seq.clear()

    def add_line(self, line):
        """Add a line to the system and invalidate cached Ybus.

        2026-12-24 (benchmark remediation P1): official case files legitimately
        contain fixed-ratio (ratio = 1.0) transformer connections between
        different nominal voltage levels that per-unit tooling emits as plain
        branches (impedances already on the system base — e.g. IEEE 118-bus
        345/138 kV ties). The per-unit branch model is valid there, so a
        base_kv mismatch across a line is a logged WARNING, not a rejection.
        The strict rejection remains available to ohms-based ingestion paths
        that actually need per-level conversion.
        """
        if line.from_bus.base_kv is not None and line.to_bus.base_kv is not None:
            if abs(line.from_bus.base_kv - line.to_bus.base_kv) > 1e-4:
                logger.warning(
                    "Line %s connects buses with different nominal voltages "
                    "(%s kV vs %s kV). Accepted as a per-unit branch (fixed-ratio "
                    "transformer equivalent); use a Transformer element for "
                    "variable-tap modeling.",
                    line.line_id,
                    line.from_bus.base_kv,
                    line.to_bus.base_kv,
                )
        self.lines.append(line)
        self.Ybus_seq.clear()

    def add_transformer(self, transformer):
        """Add a transformer to the system and invalidate cached Ybus."""
        self.transformers.append(transformer)
        self.Ybus_seq.clear()

    def add_generator(self, generator):
        """Add a generator to the system and invalidate cached Ybus."""
        self.generators.append(generator)
        self.Ybus_seq.clear()

    def add_motor(self, motor):
        """Add a motor / aggregated motor group (IEC 60909 §3.8) and invalidate cached Ybus."""
        self.motors.append(motor)
        self.Ybus_seq.clear()

    def add_load(self, load):
        """Add a load to the system and invalidate cached Ybus.

        Constant-power loads accumulate into their bus's scheduled load power.
        Constant-impedance (shunt) loads do NOT: they are admittance elements
        handled directly in build_ybus (voltage-dependent), so accumulating
        them as constant power would double-model the element.
        """
        self.loads.append(load)
        if not load.constant_impedance:
            load.bus.load_power += load.load_power
        self.Ybus_seq.clear()

    def convert_impedance_to_pu(self, z_ohms, bus_id):
        """Convert impedance in ohms to per-unit using the bus base_kv and system base_mva."""
        from network_solver.per_unit import impedance_to_per_unit

        bus = self.buses.get(bus_id)
        if bus is None or bus.base_kv is None or bus.base_kv <= 0:
            raise ValueError(
                f"Cannot convert ohms to per-unit: bus {bus_id} has invalid or missing base_kv."
            )
        return impedance_to_per_unit(z_ohms, bus.base_kv, self.base_mva)

    def build_ybus(self, seq="1"):  # NOSONAR cognitive complexity; refactoring sprint
        """
        Build the Ybus admittance matrix for the system for a given sequence.

        Parameters:
        seq (str): '1', '2', or '0' for positive, negative, zero sequence.

        Returns:
        numpy.ndarray: Complex admittance matrix (Ybus) of size (n x n).
        """
        # Create a mapping from bus_id to index
        bus_ids = sorted(self.buses.keys())
        n = len(bus_ids)
        bus_index = {bus_id: i for i, bus_id in enumerate(bus_ids)}
        # NOSONAR physics/engineering notation (I=current, V=voltage, P/Q=power, Ybus/Zbus matrices); snake_case would harm domain readability
        # Initialize Ybus as zero matrix
        ybus = np.zeros(
            (n, n), dtype=complex
        )  # NOSONAR physics notation (I/V/P/Q); snake_case harms readability
        if seq == "0":
            self.zero_seq_warnings = []

        def _series_admittance(element, z, kind):
            """Fail-closed series admittance (launch remediation P0-C-d): a
            near-zero impedance is a modeling error — never a silent open
            circuit and never a divide-by-zero."""
            if abs(z) <= 1e-12:
                raise ValueError(
                    f"{kind} {element} has near-zero impedance |z|={abs(z):.3e} pu. "
                    "An ideal (zero-impedance) connection is rejected fail-closed: "
                    "specify a small finite impedance (e.g. 1e-4 pu) or merge the buses."
                )
            return 1.0 / z

        # Add contributions from lines
        for line in self.lines:
            i = bus_index[line.from_bus.bus_id]
            j = bus_index[line.to_bus.bus_id]
            z = line.get_impedance(seq)
            if seq == "0" and not line.z0_explicit:
                # Documented conservative default (launch remediation P0-C-c):
                # overhead-line zero-sequence impedance is typically 2–3.5·Z1;
                # 3·Z1 is the conventional planning value. Surfaced as a warning
                # so the result payload states the assumption explicitly —
                # never a silent Z0=Z1.
                z = 3.0 * line.z1
                self.zero_seq_warnings.append(
                    f"Line {line.line_id} has no explicit zero-sequence impedance "
                    f"(r0/x0); using documented conservative default Z0 = 3·Z1 = "
                    f"{abs(z):.4f} pu."
                )
            y = _series_admittance(f"line {line.line_id}", z, "Line")
            # Shunt susceptance/2 at each end
            y_shunt = line.get_shunt_admittance(seq) / 2.0

            ybus[i, i] += y + y_shunt
            ybus[j, j] += y + y_shunt
            # Off-diagonal elements: Ybus[i,j] = Ybus[j,i] = -y (symmetric for real y)
            # For complex y (e.g., from complex impedance), both off-diagonals are -y
            ybus[i, j] -= y
            ybus[j, i] -= y

        # Add contributions from transformers
        for xf in self.transformers:
            i = bus_index[xf.from_bus.bus_id]
            j = bus_index[xf.to_bus.bus_id]

            if seq == "0":
                # ── Topology-driven zero-sequence network (launch remediation P0-C) ──
                g_from = xf.winding_grounding("from")
                g_to = xf.winding_grounding("to")
                if g_from == "delta" and g_to == "delta":
                    # Delta-delta: no external zero-sequence path at all.
                    continue
                if xf.z0_explicit:
                    z0 = xf.z0
                else:
                    # IEC 60909-0:2016 recommended estimate for transformers
                    # without declared Z0 data: ZT0 = 0.85–1.0·ZT. We take the
                    # conservative upper bound 1.0·ZT and WARN so the result
                    # payload states the assumption explicitly.
                    z0 = complex(xf.z1)
                    self.zero_seq_warnings.append(
                        f"Transformer {xf.transformer_id} ({xf.vector_group or 'no vector group declared'}): "
                        "zero-sequence impedance not provided — estimated ZT0 = 1.0·ZT "
                        "(IEC 60909 recommended range 0.85–1.0·ZT); declare explicit "
                        "r0/x0 for exact modeling."
                    )
                y0 = _series_admittance(f"transformer {xf.transformer_id} Z0", z0, "Transformer")

                if g_from == "grounded" and g_to == "grounded":
                    # Both star sides grounded (e.g. YNyn0): Z0 path through the
                    # transformer between the two buses.
                    tap = xf.tap_ratio
                    phase_shift = xf.phase_shift
                    if not math.isclose(tap, 1.0) or not math.isclose(phase_shift, 0.0):
                        a = tap * np.exp(1j * phase_shift)
                        ybus[i, i] += y0 / (abs(a) ** 2)
                        ybus[j, j] += y0
                        ybus[i, j] -= y0 / np.conj(a)
                        ybus[j, i] -= y0 / a
                    else:
                        ybus[i, i] += y0
                        ybus[j, j] += y0
                        ybus[i, j] -= y0
                        ybus[j, i] -= y0
                elif g_from == "grounded":
                    # Grounded star on the primary, delta/ungrounded secondary:
                    # Z0 shunt path on the primary only.
                    ybus[i, i] += y0
                elif g_to == "grounded":
                    # Grounded star on the secondary (classic Dyn11: delta HV
                    # blocks the source side; LV yn provides ZT0 to ground).
                    ybus[j, j] += y0
                # else: no grounding on either side → no Z0 path (the stray
                # capacitance added below keeps the matrix invertible).
                continue

            z = xf.get_impedance(seq)
            y = _series_admittance(f"transformer {xf.transformer_id}", z, "Transformer")
            # Transformer shunt admittance is split equally between the two
            # buses, consistent with the π-model (half on each side).
            y_shunt_half = xf.get_shunt_admittance(seq) / 2.0

            # Handle tap ratio and phase shift for transformers
            tap = xf.tap_ratio
            phase_shift = xf.phase_shift

            if not math.isclose(tap, 1.0) or not math.isclose(phase_shift, 0.0):
                # Off-nominal tap ratio transformer model
                # Complex tap ratio: a = tap * exp(j * phase_shift)
                a = tap * np.exp(1j * phase_shift)

                # Ybus entries for tap-changing transformer (standard formulation)
                # Shunt on tapped side (bus i) must be referred Union[through, a|²]
                ybus[i, i] += (y / (abs(a) ** 2)) + y_shunt_half / (abs(a) ** 2)
                ybus[j, j] += y + y_shunt_half
                ybus[i, j] -= y / np.conj(a)
                ybus[j, i] -= y / a
            else:
                # Standard transformer (tap = 1.0, no phase shift)
                ybus[i, i] += y + y_shunt_half
                ybus[j, j] += y + y_shunt_half
                ybus[i, j] -= y
                ybus[j, i] -= y

        # Add generator impedance contributions to Ybus diagonal
        # For positive sequence with include_gen_impedance=True (fault analysis),
        # generator impedance IS included (with the IEC 60909 clause 3.6
        # correction factor KG when one was configured).
        # For positive sequence with include_gen_impedance=False (load flow),
        # the generator is modeled as a voltage source, so impedance is NOT added.
        if seq != "1" or self._include_gen_impedance_pos:
            for gen in self.generators:
                i = bus_index[gen.bus.bus_id]
                zg = gen.get_impedance(seq)
                if seq == "1" and self._include_gen_impedance_pos and self._fault_gen_kg != 1.0:
                    zg = zg * self._fault_gen_kg
                if abs(zg) > 1e-12:
                    yg = 1.0 / zg
                    ybus[i, i] += yg

        # Add motor contributions (IEC 60909-0:2016 §3.8, launch remediation P0-B):
        # motors contribute to the positive sequence in FAULT mode (in load flow
        # they are modeled as scheduled power) and to the negative sequence.
        # They have NO zero-sequence external path (delta / ungrounded-star
        # windings) — omitted from seq "0" per the standard.
        if (seq == "1" and self._include_gen_impedance_pos) or seq == "2":
            for m in self.motors:
                i = bus_index[m.bus.bus_id]
                if abs(m.reactance_pu) > 1e-12:
                    ybus[i, i] += 1.0 / complex(0.0, m.reactance_pu)

        # Add load contributions to Ybus for constant-impedance loads.
        # 2026-12-24 (benchmark remediation P1): the frozen engineering convention
        # (assumptions.md §A8) is that a mapped constant-impedance element carries
        # its ADMITTANCE components directly: y_pu = (p_mw + j·q_mvar) / base_mva
        # — MATPOWER bus Gs/Bs semantics. Elements left with the open-circuit
        # default impedance dict follow that convention. Elements carrying an
        # explicit impedance dict keep the legacy 1/z modeling.
        for load in self.loads:
            if not load.constant_impedance:
                continue
            i = bus_index[load.bus.bus_id]
            z_load = load.get_impedance(seq)
            if abs(z_load) < 1e8:
                # Legacy path: explicit impedance dict → conventional admittance.
                if abs(z_load) > 1e-12:
                    ybus[i, i] += 1.0 / z_load
            else:
                # Frozen convention: (p + j·q)/base used directly as admittance.
                ybus[i, i] += complex(load.load_power)

        if seq == "0":
            # Stray-capacitance grounding on every bus (launch remediation P0-C):
            # keeps Ybus(0) invertible for zero-path islands (delta-separated /
            # ungrounded buses) and yields the physically-correct ≈0 SLG current
            # there instead of a silent Z0=Z1.
            diag = np.arange(n)
            ybus[diag, diag] += self.ZERO_SEQ_STRAY_ADMITTANCE

        self.Ybus_seq[seq] = ybus
        return ybus

    def get_ybus(self, seq="1"):
        """
        Get the Ybus matrix for a given sequence, building it if necessary.

        Parameters:
        seq (str): '1', '2', or '0' for positive, negative, zero sequence.

        Returns:
        numpy.ndarray: Complex admittance matrix (Ybus).
        """
        if seq not in self.Ybus_seq:
            return self.build_ybus(seq)
        return self.Ybus_seq[seq]

    def build_sequence_networks(self, for_fault=False):
        """
        Build Ybus for all three sequences (positive, negative, zero).

        Parameters:
        for_fault (bool): If True, include generator impedances in positive sequence
                         (needed for fault analysis). If False, exclude them
                         (needed for load flow).
        """
        self._include_gen_impedance_pos = for_fault
        # Clear cached Ybus to force rebuild with new settings
        self.Ybus_seq.clear()
        for seq in ["1", "2", "0"]:
            self.build_ybus(seq)

    def get_bus_voltages(self):
        """Return a list of complex voltages for each bus in order of bus_id."""
        bus_ids = sorted(self.buses.keys())
        return [self.buses[bid].voltage for bid in bus_ids]

    def set_bus_voltages(self, voltages):
        """Set bus voltages from a list of complex values in order of bus_id."""
        bus_ids = sorted(self.buses.keys())
        for bid, v in zip(bus_ids, voltages):
            self.buses[bid].voltage = v

    def __repr__(self):
        return f"System({len(self.buses)} buses, {len(self.lines)} lines, {len(self.transformers)} transformers)"
