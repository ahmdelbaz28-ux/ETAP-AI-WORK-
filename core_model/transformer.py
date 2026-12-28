class Transformer:
    __slots__ = (
        "transformer_id",
        "from_bus",
        "to_bus",
        "z1",
        "z2",
        "z0",
        "yshunt1",
        "yshunt2",
        "yshunt0",
        "rating",
        "tap_ratio",
        "phase_shift",
        "vector_group",
        "neutral_grounding",
        "z0_explicit",
    )

    def __init__(
        self,
        transformer_id,
        from_bus,
        to_bus,
        z1=complex(0, 0),
        z2=None,
        z0=None,
        yshunt1=complex(0, 0),
        yshunt2=None,
        yshunt0=None,
        rating=None,
        tap_ratio=1.0,
        phase_shift=0.0,
        vector_group=None,
        neutral_grounding=None,
    ):
        """
        Initialize a Transformer object with sequence impedances.

        Parameters:
        transformer_id (int): Unique identifier for the transformer.
        from_bus (Bus): The bus at the primary side.
        to_bus (Bus): The bus at the secondary side.
        z1 (complex): Positive sequence impedance in per-unit.
        z2 (complex): Negative sequence impedance in per-unit (default: same as z1).
        z0 (complex): Zero sequence impedance in per-unit. When None AND no
            vector group / grounding path exists, the transformer provides NO
            zero-sequence external path (2026-12-28 launch remediation P0-C:
            the previous silent Z0=Z1 default is removed — fail-closed).
        yshunt1 (complex): Positive sequence shunt admittance in per-unit.
        yshunt2 (complex): Negative sequence shunt admittance (default: same as yshunt1).
        yshunt0 (complex): Zero sequence shunt admittance (default: same as yshunt1).
        rating (float): Power rating in per-unit (optional).
        tap_ratio (float): Tap ratio (secondary/primary) (default 1.0).
        phase_shift (float): Phase shift in radians (default 0.0).
        vector_group (str | None): IEC winding group (e.g. 'Dyn11', 'YNd1', 'Yyn0').
        neutral_grounding (str | None): explicit star-side grounding override
            ('solid' | 'impedance' | 'ungrounded').
        """
        self.transformer_id = transformer_id
        self.from_bus = from_bus
        self.to_bus = to_bus
        self.z1 = z1
        self.z2 = z2 if z2 is not None else z1
        # P0-C: keep z0 when EXPLICITLY provided; otherwise None means "no
        # declared zero-sequence path" (the System zero-sequence builder
        # derives the path from the vector group and warns on estimates).
        self.z0 = z0
        self.z0_explicit = z0 is not None
        self.yshunt1 = yshunt1
        self.yshunt2 = yshunt2 if yshunt2 is not None else yshunt1
        self.yshunt0 = yshunt0 if yshunt0 is not None else yshunt1
        self.rating = rating
        self.tap_ratio = tap_ratio
        self.phase_shift = phase_shift
        self.vector_group = str(vector_group).strip().upper() if vector_group else None
        self.neutral_grounding = str(neutral_grounding).strip().lower() if neutral_grounding else None

    # ── Zero-sequence topology (P0-C, IEC 60909 / classic symmetrical components) ──

    @staticmethod
    def _winding_grounding(winding: str, neutral_grounding: str | None) -> str:
        """Classify one winding's zero-sequence behavior.

        Returns 'grounded' (star with grounded neutral: external Z0 path),
        'delta' (delta blocks external Z0 — circulates I0 internally),
        or 'ungrounded' (star without neutral path / impedance-grounded star
        blocks the path unless Z0 is explicitly modeled, which callers may do
        via the explicit r0/x0 route).
        """
        letter = winding[0].upper() if winding else "Y"
        grounded = len(winding) > 1 and winding[1].upper() == "N"
        if letter == "D":
            return "delta"
        if letter == "Z":
            # Zigzag winding: zero-sequence path only (grounding transformer);
            # requires a neutral point — treat N as grounded.
            return "grounded" if grounded else "ungrounded"
        # Star winding
        if neutral_grounding == "ungrounded":
            return "ungrounded"
        if neutral_grounding == "impedance":
            # Impedance-grounded neutral still provides a Z0 path (through Z0
            # including the neutral impedance; explicit r0/x0 expected).
            return "grounded"
        return "grounded" if grounded else "ungrounded"

    @staticmethod
    def _parse_windings(vector_group: str) -> tuple[str, str]:
        """Split an IEC vector group into (primary, secondary) winding tokens.

        'Dyn11' → ('D', 'YN'); 'YNd1' → ('YN', 'D'); 'Yyn0' → ('Y', 'YN');
        'ZN' (grounding transformer) → ('ZN', '').
        """
        letters = "".join(ch for ch in vector_group if ch.isalpha())
        if not letters:
            return "", ""
        first = letters[0]
        rest = letters[1:]
        if rest[:1] == "N":
            first = letters[:2]
            rest = letters[2:]
        return first, rest

    def winding_grounding(self, side: str) -> str:
        """Zero-sequence behavior of one winding: side 'from' (primary) or 'to' (secondary).

        Returns 'grounded' | 'delta' | 'ungrounded'. A missing secondary winding
        token (single-winding grounding transformer) grounds the primary only.
        """
        if not self.vector_group:
            # Without a declared group, an EXPLICIT z0 implies a grounded path
            # (the caller asserted it); otherwise fail-closed: no path.
            return "grounded" if self.z0_explicit else "ungrounded"
        primary, secondary = self._parse_windings(self.vector_group)
        if side == "from":
            return self._winding_grounding(primary, self.neutral_grounding)
        if side == "to":
            if not secondary:
                return "ungrounded"
            return self._winding_grounding(secondary, self.neutral_grounding)
        raise ValueError(f"side must be 'from' or 'to', got {side!r}")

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
            # owns the topology-driven zero-sequence logic via winding_grounding()
            # and z0_explicit and never relies on this silent path.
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
        return f"Transformer({self.transformer_id}): {self.from_bus.bus_id} -> {self.to_bus.bus_id}, Z1={self.z1:.3f} pu, tap={self.tap_ratio:.3f}"
