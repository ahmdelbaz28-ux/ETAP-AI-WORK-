"""cad_bim/truth/integrity_gate.py — SHA-256 Pre/Post Integrity Gate."""

from __future__ import annotations

import hashlib
import json
from typing import Any


class IntegrityViolationError(ValueError):
    """Raised fail-closed when pre/post artifact SHA-256 hashes mismatch."""


def compute_sha256(data: bytes | str | dict[str, Any]) -> str:
    if isinstance(data, dict):
        raw = json.dumps(data, sort_keys=True, default=str).encode("utf-8")
    elif isinstance(data, str):
        raw = data.encode("utf-8")
    else:
        raw = data
    return hashlib.sha256(raw).hexdigest()


def verify_artifact_integrity(expected_sha256: str, actual_data: bytes | str | dict[str, Any]) -> str:
    actual = compute_sha256(actual_data)
    if actual != expected_sha256:
        raise IntegrityViolationError(
            f"INTEGRITY_GATE_FAILED: expected SHA-256 {expected_sha256}, got {actual}"
        )
    return actual
