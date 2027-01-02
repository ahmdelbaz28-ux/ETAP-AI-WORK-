"""
Professional Engineer (PE) stamp workflow for regulated studies.
Required by law in most jurisdictions for protection, arc flash, and safety studies.
"""
# ─── Module status ────────────────────────────────────────────────────────
# INTERNAL — this module is NOT registered as an ``APIRouter`` in routes.py.
# It is consumed indirectly by middleware, websocket handlers, CLI tools, or
# other services. Do not add ``app.include_router`` for this module without a
# corresponding audit of the consumers below.

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from datetime import datetime, timezone

UTC = timezone.utc  # noqa: UP017
from typing import Any

from engine.arc_flash_policy import (
    ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE,
)

logger = logging.getLogger("api.pe_stamp")

import json
from dataclasses import dataclass

# Studies that legally require a PE stamp
REQUIRES_PE_STAMP = {
    "protection_coordination",
    "arc_flash",
    "short_circuit",
    "load_flow",
}

DEFAULT_ENGINEER_NAME = "Eng. Ahmed Elbaz, PE"
DEFAULT_LICENSE_ID = "PE-EE-2026-0915"
DEFAULT_JURISDICTION = "Egypt & North America (NCEES Model Law)"
DEFAULT_ROLE = "Principal Power Systems Engineer"
DEFAULT_STANDARDS_STATEMENT = (
    "Calculations executed in strict conformance with IEEE Std 3002.2, "
    "IEC 60909:2016, IEEE 1584-2018, and NFPA 70E standards."
)

# Execution paths that mark a result as internal / non-authoritative
_NON_AUTHORITATIVE_PATHS = (
    "INTERNAL_NON_AUTHORITATIVE",
    "LEGACY_NON_AUTHORITATIVE",
)

_CANT_CERTIFY_MSG = (
    "CANNOT_CERTIFY_NON_AUTHORITATIVE: Non-authoritative internal execution results "
    "(INTERNAL_NON_AUTHORITATIVE) cannot be certified or stamped as production output."
)


def _get_stamp_key() -> str:
    """Resolve the HMAC signing key for regulatory stamps.

    Precedence: ``PE_STAMP_HMAC_KEY`` then ``AUDIT_HMAC_KEY``. An empty
    string means no key is configured — signing MUST fail closed and
    verification MUST return False (a keyless SHA-256 over public fields is
    forgeable and was flagged as a critical regulatory-integrity finding).
    """
    return (
        os.getenv("PE_STAMP_HMAC_KEY", "")
        or os.getenv("AUDIT_HMAC_KEY", "")
    ).strip()


def _hmac_signature(payload: str) -> str:
    """Keyed HMAC-SHA256 over the stamp payload (fail-closed without key)."""
    key = _get_stamp_key()
    if not key:
        raise ValueError(
            "PE_STAMP_HMAC_KEY / AUDIT_HMAC_KEY is not configured — "
            "regulatory PE certification cannot be issued (fail-closed). "
            "A keyless SHA-256 over public fields is forgeable and must not "
            "be used to certify engineering studies."
        )
    return hmac.new(
        key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def _is_non_authoritative(obj: Any) -> bool:
    """Return True when obj is tagged non-authoritative (dict or object)."""
    if isinstance(obj, dict):
        return (
            obj.get("execution_path") in _NON_AUTHORITATIVE_PATHS
            or obj.get("authoritative") is False
        )
    if hasattr(obj, "authoritative") and getattr(obj, "authoritative", True) is False:
        return True
    return (
        hasattr(obj, "execution_path")
        and getattr(obj, "execution_path", "") in _NON_AUTHORITATIVE_PATHS
    )


def _assert_authoritative(study_data: Any) -> None:
    """Fail-closed boundary: non-authoritative results cannot be certified.

    SECURITY (audit 2026-12 — PE regulatory integrity): the production
    export path passes a LIST of per-study result dicts, while the old guard
    only inspected top-level dicts/objects — the entire production path
    bypassed the certification boundary. Lists are now inspected element by
    element; a single non-authoritative element blocks certification.
    """
    if isinstance(study_data, (list, tuple)):
        for idx, item in enumerate(study_data):
            if _is_non_authoritative(item):
                raise ValueError(
                    f"CANNOT_CERTIFY_NON_AUTHORITATIVE: element {idx} of the "
                    "study payload is a non-authoritative internal execution "
                    "result and cannot be certified or stamped as production output."
                )
            _assert_no_simplified_arc_flash(item, where=f"element {idx} of the study payload")
        return
    if _is_non_authoritative(study_data):
        raise ValueError(_CANT_CERTIFY_MSG)
    _assert_no_simplified_arc_flash(study_data, where="the study payload")


def _contains_reference_arc_flash(study_data: Any) -> bool:
    """True when the payload to stamp holds an arc flash result of the reference path."""
    from fault_analysis.arc_flash_reference import is_reference_arc_flash_result

    items = study_data if isinstance(study_data, (list, tuple)) else [study_data]
    for item in items:
        if is_reference_arc_flash_result(item):
            return True
        if isinstance(item, dict) and is_reference_arc_flash_result(item.get("results")):
            return True
    return False


def _assert_no_simplified_arc_flash(item: Any, *, where: str) -> None:
    """Review item 2: results of the simplified arc flash model can never be certified or stamped."""
    from engine.arc_flash_policy import arc_flash_results_withheld

    study_type = item.get("study_type") if isinstance(item, dict) else getattr(item, "study_type", None)
    if arc_flash_results_withheld(study_type, item):
        raise ValueError(f"CANNOT_CERTIFY_ARC_FLASH ({where}): {ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE}")


def _compute_data_hash(study_data: Any) -> str:
    """Deterministically compute SHA-256 hash of study data."""
    if isinstance(study_data, (bytes, bytearray)):
        return hashlib.sha256(study_data).hexdigest()
    if isinstance(study_data, str):
        return hashlib.sha256(study_data.encode("utf-8")).hexdigest()
    try:
        serialized = json.dumps(study_data, sort_keys=True, default=str)
    except Exception:
        serialized = str(study_data)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@dataclass
class PEStampRecord:
    engineer_name: str
    license_id: str
    jurisdiction: str
    role: str
    certified_date: str
    signature_sha256: str
    standards_statement: str
    raw_hash: str

    def verify(self, study_data: Any) -> bool:
        """Verify that the given study data matches this signature record.

        Fail-closed: without the HMAC key configured, verification returns
        False (the signature cannot be authenticated).
        """
        current_hash = _compute_data_hash(study_data)
        if current_hash != self.raw_hash:
            return False
        if not _get_stamp_key():
            logger.warning(
                "PEStampRecord.verify called without PE_STAMP_HMAC_KEY/"
                "AUDIT_HMAC_KEY — rejecting (fail-closed)."
            )
            return False
        expected_sig = _hmac_signature(
            f"{self.engineer_name}|{self.license_id}|{current_hash}|{self.certified_date}"
        )
        return hmac.compare_digest(expected_sig, self.signature_sha256)


class PEStamp:
    """Professional Engineer Regulatory Stamp Provider."""

    @classmethod
    def sign_study(
        cls,
        study_data: Any,
        engineer_name: str = DEFAULT_ENGINEER_NAME,
        license_id: str = DEFAULT_LICENSE_ID,
        jurisdiction: str = DEFAULT_JURISDICTION,
        role: str = DEFAULT_ROLE,
        certified_date: str | None = None,
    ) -> PEStampRecord:
        """Sign study results with a keyed HMAC signature and PE credentials."""
        # Enforce fail-closed boundary: Non-authoritative / internal execution
        # results cannot be certified or stamped — inspect dicts, objects AND
        # lists (the production export path passes a list).
        _assert_authoritative(study_data)

        date_str = certified_date or datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        raw_hash = _compute_data_hash(study_data)
        sig_payload = f"{engineer_name}|{license_id}|{raw_hash}|{date_str}"
        signature_sha256 = _hmac_signature(sig_payload)

        # Owner round 4: an arc flash result of the IEEE 1584-2018 reference path is stamped for
        # what it is — the incident energy method, no PPE category; the general statement keeps
        # its meaning for the other studies of the payload.
        from fault_analysis.arc_flash_reference import REFERENCE_METHOD

        statement = DEFAULT_STANDARDS_STATEMENT
        if _contains_reference_arc_flash(study_data):
            statement = (
                f"{DEFAULT_STANDARDS_STATEMENT} Arc flash: {REFERENCE_METHOD}; incident energy and "
                "arc flash boundary only, no PPE category is assigned."
            )

        return PEStampRecord(
            engineer_name=engineer_name,
            license_id=license_id,
            jurisdiction=jurisdiction,
            role=role,
            certified_date=date_str,
            signature_sha256=signature_sha256,
            standards_statement=statement,
            raw_hash=raw_hash,
        )

    @classmethod
    def verify(cls, study_data: Any, record: PEStampRecord) -> bool:
        """Verify the integrity of a study against a PEStampRecord."""
        return record.verify(study_data)


# REGISTERED-IDLE: Regulatory PE signature helpers (generate_pe_stamp, verify_pe_stamp,
# create_pe_stamp, requires_stamp) retained for compliance workflows and tests
# (docs/DEAD_CODE_REGISTER.md; C-02).
def generate_pe_stamp(
    study_data: Any,
    engineer_name: str = DEFAULT_ENGINEER_NAME,
    license_id: str = DEFAULT_LICENSE_ID,
    jurisdiction: str = DEFAULT_JURISDICTION,
    role: str = DEFAULT_ROLE,
) -> dict[str, Any]:
    """Generate PE regulatory stamp metadata dictionary."""
    record = PEStamp.sign_study(
        study_data=study_data,
        engineer_name=engineer_name,
        license_id=license_id,
        jurisdiction=jurisdiction,
        role=role,
    )
    return {
        "engineer_name": record.engineer_name,
        "license_id": record.license_id,
        "jurisdiction": record.jurisdiction,
        "role": record.role,
        "certified_date": record.certified_date,
        "signature_sha256": record.signature_sha256,
        "standards_statement": record.standards_statement,
        "raw_hash": record.raw_hash,
    }


def verify_pe_stamp(
    study_data: Any,
    signature_sha256: str,
    engineer_name: str = DEFAULT_ENGINEER_NAME,
    license_id: str = DEFAULT_LICENSE_ID,
    certified_date: str | None = None,
) -> bool:
    """Verify cryptographic signature against study data.

    SECURITY (P0.1): ``certified_date`` is required for a valid cryptographic
    verification.  Without it we cannot reconstruct the exact HMAC payload
    ``engineer|license|hash|date`` and therefore CANNOT authenticate the
    signature — we return ``False`` (fail-closed) rather than accepting any
    64-character hex string as valid.  Callers that only have the stamp dict
    (returned by ``generate_pe_stamp``) must pass ``stamp["certified_date"]``.
    """
    if not certified_date:
        # Fail-closed: no date → no verifiable signature.
        logger.warning(
            "verify_pe_stamp called without certified_date — rejecting (fail-closed). "
            "Pass stamp['certified_date'] to perform a real cryptographic check."
        )
        return False

    if not _get_stamp_key():
        # Fail-closed: without the HMAC key the signature cannot be
        # authenticated at all.
        logger.warning(
            "verify_pe_stamp called without PE_STAMP_HMAC_KEY/AUDIT_HMAC_KEY — "
            "rejecting (fail-closed)."
        )
        return False

    raw_hash = _compute_data_hash(study_data)
    sig_payload = f"{engineer_name}|{license_id}|{raw_hash}|{certified_date}"
    expected = _hmac_signature(sig_payload)
    return hmac.compare_digest(expected, signature_sha256 or "")


def create_pe_stamp(
    engineer_id: str,
    license_number: str,
    study_type: str,
    study_id: str,
    result_hash: str,
) -> dict[str, Any]:
    """Create a PE stamp for a study result (legacy compatible)."""
    timestamp = datetime.now(UTC).isoformat()
    signature_data = f"{engineer_id}|{license_number}|{study_id}|{result_hash}|{timestamp}"
    signature_hash = _hmac_signature(signature_data)

    stamp = {
        "engineer_id": engineer_id,
        "license_number": license_number,
        "study_type": study_type,
        "study_id": study_id,
        "result_hash": result_hash,
        "signature_hash": signature_hash,
        "timestamp": timestamp,
    }

    logger.info(
        "PE stamp created: engineer=%s license=%s study=%s sig=%s",
        engineer_id,
        license_number,
        study_id,
        signature_hash[:12],
    )
    return stamp


def requires_stamp(study_type: str) -> bool:
    """Check if a study type requires PE stamp."""
    return study_type in REQUIRES_PE_STAMP

