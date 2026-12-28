class Motor:
    """Runtime motor / aggregated motor-group element (IEC 60909-0:2016 §3.8).

    Zero-sequence: motors have NO external zero-sequence path (delta or
    ungrounded-star windings) — they are intentionally absent from the
    zero-sequence Ybus (launch remediation P0-B/P0-C).

    reactance_pu is the locked-rotor reactance on the SYSTEM base:
        X_M = base_mva / (S_rM · (I_LR/I_rM))
    derived from Z_M = (1/(I_LR/I_rM))·(U_rM²/S_rM) with the machine at the
    bus's nominal voltage (voltage ratios cancel on the common base).
    """

    __slots__ = (
        "motor_id",
        "bus",
        "rating_mva",
        "locked_rotor_ratio",
        "reactance_pu",
        "kv",
    )

    def __init__(self, motor_id, bus, rating_mva, locked_rotor_ratio, reactance_pu, kv=None):
        self.motor_id = motor_id
        self.bus = bus
        self.rating_mva = rating_mva
        self.locked_rotor_ratio = locked_rotor_ratio
        self.reactance_pu = reactance_pu
        self.kv = kv

    def __repr__(self):
        return (
            f"Motor({self.motor_id}): bus {self.bus.bus_id}, S_rM={self.rating_mva} MVA, "
            f"I_LR/I_rM={self.locked_rotor_ratio}, X_M={self.reactance_pu:.4f} pu"
        )
