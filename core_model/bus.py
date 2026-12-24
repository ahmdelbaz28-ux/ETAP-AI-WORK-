import math

import numpy as np


class Bus:
    __slots__ = (
        "bus_id",
        "voltage_magnitude",
        "voltage_angle",
        "load_power",
        "generation_power",
        "base_kv",
        "bus_type",
        "q_min",
        "q_max",
        "voltage_magnitude_scheduled",
        "zip_model",
    )

    def __init__(
        self,
        bus_id,
        voltage_magnitude=1.0,
        voltage_angle=0.0,
        load_power=0 + 0j,
        generation_power=0 + 0j,
        base_kv=None,
        bus_type="pq",
        q_min=None,
        q_max=None,
    ):
        """
        Initialize a Bus object.

        Parameters:
        bus_id (int): Unique identifier for the bus.
        voltage_magnitude (float): Voltage magnitude in per-unit (default 1.0).
        voltage_angle (float): Voltage angle in radians (default 0.0).
        load_power (complex): Load power in per-unit (default 0+0j).
        generation_power (complex): Generation power in per-unit (default 0+0j).
        base_kv (float): Base voltage in kV for this bus (optional).
        bus_type (str): Type of bus: 'slack', 'pv', or 'pq' (default 'pq').
        """
        self.bus_id = bus_id
        self.voltage_magnitude = voltage_magnitude
        self.voltage_angle = voltage_angle
        self.load_power = load_power
        self.generation_power = generation_power
        if base_kv is not None:
            if (
                not isinstance(base_kv, (int, float))
                or not math.isfinite(float(base_kv))
                or base_kv < 0
            ):
                raise ValueError(f"Bus base_kv must be a non-negative finite float, got {base_kv}")
            if float(base_kv) == 0.0:
                # 2026-12-24 (benchmark remediation P1): official case files
                # (MATPOWER mpc.bus baseKV column) commonly carry 0 when the
                # per-unit data is complete. Treat 0 as "unknown nominal kV"
                # instead of crashing: per-unit calculations are unaffected and
                # kV-based quantities remain fail-closed where they need base_kv.
                self.base_kv = None
            else:
                self.base_kv = float(base_kv)
        else:
            self.base_kv = None
        self.bus_type = bus_type  # 'slack', 'pv', 'pq'
        # Reactive power limits for PV buses
        self.q_min = q_min
        self.q_max = q_max
        # Scheduled voltage magnitude for PV buses (used for PQ->PV restoration)
        self.voltage_magnitude_scheduled = voltage_magnitude if bus_type == "pv" else None
        # ZIP load model (optional)
        self.zip_model = None

    @property
    def voltage(self):
        """Complex voltage in per-unit."""
        return self.voltage_magnitude * np.exp(1j * self.voltage_angle)

    @voltage.setter
    def voltage(self, value):
        """Set voltage from complex value."""
        self.voltage_magnitude = np.abs(value)
        self.voltage_angle = np.angle(value)

    def __repr__(self):
        return f"Bus({self.bus_id}): V={self.voltage_magnitude:.3f}∠{np.degrees(self.voltage_angle):.1f}°, type={self.bus_type}"
