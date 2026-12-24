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
        "loads",
        "Ybus_seq",
        "_include_gen_impedance_pos",
        "_fault_gen_kg",
    )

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
        self.loads = []  # list of Load
        self.Ybus_seq = {}  # NOSONAR IEEE/IEC notation for sequence-component Y-bus matrix  # sequence -> Ybus matrix
        self._include_gen_impedance_pos = False  # True for fault analysis, False for load flow
        # IEC 60909 clause 3.6 generator correction factor applied to the
        # positive-sequence generator impedance in FAULT mode only. Default 1.0
        # (no correction — deterministic when rated machine data is absent).
        self._fault_gen_kg = 1.0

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

        # Add contributions from lines
        for line in self.lines:
            i = bus_index[line.from_bus.bus_id]
            j = bus_index[line.to_bus.bus_id]
            z = line.get_impedance(seq)
            y = 1.0 / z if abs(z) > 1e-12 else 0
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
            z = xf.get_impedance(seq)
            y = 1.0 / z if abs(z) > 1e-12 else 0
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
