class Line:
    __slots__ = (
        "line_id",
        "from_bus",
        "to_bus",
        "z1",
        "z2",
        "z0",
        "z0_explicit",
        "yshunt1",
        "yshunt2",
        "yshunt0",
        "rating",
    )

    def __init__(
        self,
        line_id,
        from_bus,
        to_bus,
        z1=complex(0, 0),
        z2=None,
        z0=None,
        yshunt1=complex(0, 0),
        yshunt2=None,
        yshunt0=None,
        rating=None,
    ):
        """
        Initialize a Line object with sequence impedances.

        Parameters:
        line_id (int): Unique identifier for the line.
        from_bus (Bus): The bus at the sending end.
        to_bus (Bus): The bus at the receiving end.
        z1 (complex): Positive sequence impedance in per-unit.
        z2 (complex): Negative sequence impedance in per-unit (default: same as z1).
        z0 (complex): Zero sequence impedance in per-unit. When None, the
            zero-sequence Ybus builder applies the documented conservative
            default (Z0 = 3·Z1) WITH a warning — never a silent Z0=Z1
            (2026-12-28 launch remediation P0-C).
        yshunt1 (complex): Positive sequence shunt admittance in per-unit.
        yshunt2 (complex): Negative sequence shunt admittance (default: same as yshunt1).
        yshunt0 (complex): Zero sequence shunt admittance (default: same as yshunt1).
        rating (float): Current rating in per-unit (optional).
        """
        self.line_id = line_id
        self.from_bus = from_bus
        self.to_bus = to_bus
        self.z1 = z1
        self.z2 = z2 if z2 is not None else z1
        self.z0 = z0
        self.z0_explicit = z0 is not None
        self.yshunt1 = yshunt1
        self.yshunt2 = yshunt2 if yshunt2 is not None else yshunt1
        self.yshunt0 = yshunt0 if yshunt0 is not None else yshunt1
        self.rating = rating

    def get_impedance(self, seq="1"):
        """
        Get impedance for a given sequence.
        Parameters:
        seq (str): '1', '2', or '0' for positive, negative, zero sequence.
        Returns:
        complex: Impedance in per-unit.
        """
        if seq == "1":
            return self.z1
        elif seq == "2":
            return self.z2
        elif seq == "0":
            # Defensive legacy fallback for direct callers: System.build_ybus("0")
            # owns the documented conservative-default + warning logic via
            # z0_explicit and never relies on this silent path.
            return self.z0 if self.z0 is not None else self.z1
        else:
            raise ValueError("Sequence must be '1', '2', or '0'")

    def get_shunt_admittance(self, seq="1"):
        """
        Get shunt admittance for a given sequence.
        Parameters:
        seq (str): '1', '2', or '0' for positive, negative, zero sequence.
        Returns:
        complex: Shunt admittance in per-unit.
        """
        if seq == "1":
            return self.yshunt1
        elif seq == "2":
            return self.yshunt2
        elif seq == "0":
            return self.yshunt0
        else:
            raise ValueError("Sequence must be '1', '2', or '0'")

    def __repr__(self):
        return f"Line({self.line_id}): {self.from_bus.bus_id} -> {self.to_bus.bus_id}, Z1={self.z1:.3f} pu"
