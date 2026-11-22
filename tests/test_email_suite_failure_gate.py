import pytest


def check_email_provider_gate(email_prov: str, allow_email_degraded: bool) -> bool:
    """Replicates the verification suite pre-flight gate logic for email provider health."""
    if email_prov in ("invalid_key", "error"):
        if not allow_email_degraded:
            return False  # Gate triggered, suite fails / exits non-zero
        return True  # Allowed degraded
    return True  # OK / disabled


def check_otp_response_gate(status_code: int, response_json: dict, allow_email_degraded: bool) -> bool:
    """Replicates the verification suite OTP response check logic."""
    if status_code == 502 and allow_email_degraded:
        return True  # Allowed degraded
    if status_code == 200 and response_json.get("success") is True:
        return True
    return False


def test_gate_fails_on_invalid_key_without_flag():
    """Assertion that suite blocks when email provider reports invalid_key."""
    passed = check_email_provider_gate("invalid_key", allow_email_degraded=False)
    assert passed is False, "Gate must block on invalid_key when --allow-email-degraded is not set"


def test_gate_fails_on_error_without_flag():
    """Assertion that suite blocks when email provider reports error."""
    passed = check_email_provider_gate("error", allow_email_degraded=False)
    assert passed is False, "Gate must block on error when --allow-email-degraded is not set"


def test_gate_permits_invalid_key_with_explicit_flag():
    """Assertion that suite permits degraded email only with explicit --allow-email-degraded."""
    passed = check_email_provider_gate("invalid_key", allow_email_degraded=True)
    assert passed is True, "Gate should permit degraded state when flag is explicitly provided"


def test_gate_permits_healthy_provider():
    """Assertion that suite permits healthy provider."""
    passed = check_email_provider_gate("ok", allow_email_degraded=False)
    assert passed is True


def test_otp_fails_on_502_without_flag():
    """Assertion that OTP 502 fails the verification suite when --allow-email-degraded is not set."""
    passed = check_otp_response_gate(502, {"success": False, "error": "email_send_failed"}, allow_email_degraded=False)
    assert passed is False, "OTP 502 must fail the suite without allow_email_degraded"


def test_otp_permits_502_with_explicit_flag():
    """Assertion that OTP 502 is permitted only when --allow-email-degraded is set."""
    passed = check_otp_response_gate(502, {"success": False, "error": "email_send_failed"}, allow_email_degraded=True)
    assert passed is True


def test_otp_succeeds_on_200():
    """Assertion that OTP 200 with success=True passes."""
    passed = check_otp_response_gate(200, {"success": True, "message": "OTP sent successfully"}, allow_email_degraded=False)
    assert passed is True
