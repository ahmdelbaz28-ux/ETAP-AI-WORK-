"""cad_bim/truth — Engineering Truth, Integrity, Maintenance, and Fidelity Package (Gate N2.4 / T4.1)."""

from cad_bim.truth.export_fidelity import ExportFidelity, classify_export_fidelity
from cad_bim.truth.integrity_gate import (
    IntegrityViolationError,
    compute_sha256,
    verify_artifact_integrity,
)
from cad_bim.truth.truth_maintenance import TruthMaintenanceTracker

__all__ = [
    "ExportFidelity",
    "IntegrityViolationError",
    "TruthMaintenanceTracker",
    "classify_export_fidelity",
    "compute_sha256",
    "verify_artifact_integrity",
]
