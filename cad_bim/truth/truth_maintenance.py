"""cad_bim/truth/truth_maintenance.py — Derived Result Invalidation on Parameter Mutation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from cad_bim.truth.integrity_gate import compute_sha256

_SENSITIVE_KEYS = frozenset(
    {
        "bus_voltage_kv",
        "voltage_kv",
        "base_kv",
        "transformer_impedance_pct",
        "z_pct",
        "relay_setting",
        "pickup_amps",
        "tms",
    }
)


@dataclass
class TruthMaintenanceTracker:
    """Tracks engineering input state and invalidates derived results on mutation."""

    baseline_hash: str
    derived_valid: bool = True
    invalidated_reasons: list[str] = field(default_factory=list)

    @classmethod
    def from_inputs(cls, inputs: dict[str, Any]) -> TruthMaintenanceTracker:
        return cls(baseline_hash=compute_sha256(inputs), derived_valid=True)

    def check_mutation(self, updated_inputs: dict[str, Any], changed_fields: list[str] | None = None) -> bool:
        new_hash = compute_sha256(updated_inputs)
        if new_hash == self.baseline_hash:
            return self.derived_valid

        self.derived_valid = False
        reasons = [f for f in (changed_fields or []) if f in _SENSITIVE_KEYS]
        if not reasons:
            reasons = ["engineering_inputs_mutated_recalculation_required"]
        self.invalidated_reasons.extend(reasons)
        return False
