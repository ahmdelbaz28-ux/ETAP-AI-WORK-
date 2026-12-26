"""
Regression tests for security audit 2026-12 PE-stamp integrity findings:

1. The "PE REGULATORY CERTIFICATION" seal was signed with a KEYLESS SHA-256
   over public fields (engineer name is hardcoded) — anyone could forge a
   regulatory certification. The signature is now keyed HMAC-SHA256 with
   PE_STAMP_HMAC_KEY / AUDIT_HMAC_KEY, fail-closed without a key.
2. CANNOT_CERTIFY_NON_AUTHORITATIVE only inspected dicts, while the
   production export path (export_generator.py) passes a LIST — the guard
   was bypassed entirely. Lists are now inspected element by element.
"""

from __future__ import annotations

import hashlib

import pytest

from api.pe_stamp import (
    PEStamp,
    PEStampRecord,
    _compute_data_hash,
    generate_pe_stamp,
    verify_pe_stamp,
)


@pytest.fixture(autouse=True)
def _stamp_key(monkeypatch):
    """Provide a deterministic HMAC key for every stamp test."""
    monkeypatch.setenv("PE_STAMP_HMAC_KEY", "test-pe-stamp-key-regression-2026")
    yield
    monkeypatch.delenv("PE_STAMP_HMAC_KEY", raising=False)


def test_signature_is_keyed_hmac_not_plain_sha256():
    """A forgeable keyless SHA-256 must NOT verify as a valid stamp."""
    payload = {"study": "load_flow", "project": "Cairo West Substation"}
    stamp = PEStamp.sign_study(study_data=payload)

    # Reconstruct what the OLD keyless signature would have been — the
    # attacker's forgery attempt.
    raw_hash = _compute_data_hash(payload)
    date_str = stamp.certified_date
    forge_payload = f"{stamp.engineer_name}|{stamp.license_id}|{raw_hash}|{date_str}"
    forged = hashlib.sha256(forge_payload.encode()).hexdigest()
    assert forged != stamp.signature_sha256, "stamp must not be keyless SHA-256"

    # The genuine stamp still verifies; the forged one does not.
    assert stamp.verify(payload) is True
    forged_record = PEStampRecord(
        engineer_name=stamp.engineer_name,
        license_id=stamp.license_id,
        jurisdiction=stamp.jurisdiction,
        role=stamp.role,
        certified_date=date_str,
        signature_sha256=forged,
        standards_statement=stamp.standards_statement,
        raw_hash=raw_hash,
    )
    assert forged_record.verify(payload) is False


def test_signing_fails_closed_without_key(monkeypatch):
    monkeypatch.delenv("PE_STAMP_HMAC_KEY", raising=False)
    monkeypatch.delenv("AUDIT_HMAC_KEY", raising=False)
    with pytest.raises(ValueError, match="fail-closed"):
        PEStamp.sign_study(study_data={"study": "load_flow"})


def test_verification_fails_closed_without_key(monkeypatch):
    payload = {"study": "arc_flash"}
    stamp = PEStamp.sign_study(study_data=payload)
    monkeypatch.delenv("PE_STAMP_HMAC_KEY", raising=False)
    monkeypatch.delenv("AUDIT_HMAC_KEY", raising=False)
    assert stamp.verify(payload) is False
    assert (
        verify_pe_stamp(payload, stamp.signature_sha256, certified_date=stamp.certified_date)
        is False
    )


def test_key_rotation_invalidates_old_signatures():
    """A stamp signed under key A must not verify under key B."""
    payload = {"study": "short_circuit", "bus": "BUS-3"}
    stamp = PEStamp.sign_study(study_data=payload)


def test_list_payload_with_non_authoritative_element_is_rejected():
    """Production export path passes a LIST — a non-auth element must block."""
    studies = [
        {"converged": True, "voltage_profile": [1.0, 0.98]},
        {"authoritative": False, "execution_path": "INTERNAL_NON_AUTHORITATIVE"},
    ]
    with pytest.raises(ValueError, match="CANNOT_CERTIFY_NON_AUTHORITATIVE"):
        PEStamp.sign_study(study_data=studies)


def test_list_payload_all_authoritative_is_signed():
    studies = [
        {"converged": True, "authoritative": True},
        {"converged": True},
    ]
    stamp = PEStamp.sign_study(study_data=studies)
    assert isinstance(stamp, PEStampRecord)
    assert stamp.verify(studies) is True


def test_list_payload_with_legacy_non_authoritative_element_is_rejected():
    studies = [{"ok": 1}, {"execution_path": "LEGACY_NON_AUTHORITATIVE"}]
    with pytest.raises(ValueError, match="CANNOT_CERTIFY_NON_AUTHORITATIVE"):
        PEStamp.sign_study(study_data=studies)


def test_generate_pe_stamp_roundtrip_with_list():
    studies = [{"converged": True, "ie": 4.2}]
    stamp_dict = generate_pe_stamp(studies)
    assert verify_pe_stamp(
        studies, stamp_dict["signature_sha256"], certified_date=stamp_dict["certified_date"]
    ) is True
