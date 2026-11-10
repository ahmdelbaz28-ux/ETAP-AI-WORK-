"""Regression tests for scripts/security_scan.py narrow schema documentation exception.

Verifies:
1. config/llm-provider-policy.json is scanned (not in EXCLUDED_PATHS).
2. The legitimate auth_scheme documentation in probe_semantics does not trigger a false positive.
3. A synthetic secret placed elsewhere in config/llm-provider-policy.json IS detected.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import security_scan


def test_llm_provider_policy_is_not_wholly_excluded():
    """Prove config/llm-provider-policy.json is not in EXCLUDED_PATHS."""
    assert "config/llm-provider-policy.json" not in security_scan.EXCLUDED_PATHS


def test_legitimate_schema_value_does_not_trigger_false_positive():
    """Prove the legitimate auth_scheme documentation line in config/llm-provider-policy.json passes."""
    policy_path = Path("config/llm-provider-policy.json")
    assert policy_path.exists(), "config/llm-provider-policy.json must exist"

    issues = security_scan.scan_file(str(policy_path))
    assert issues == [], f"Expected 0 issues in legitimate policy file, got: {issues}"


def test_synthetic_secret_inserted_in_policy_is_detected(tmp_path: Path):
    """Prove inserting a synthetic secret-like value elsewhere in the JSON is detected."""
    policy_path = Path("config/llm-provider-policy.json")
    with open(policy_path, encoding="utf-8") as f:
        doc = json.load(f)

    # Insert a synthetic secret into one of the provider definitions
    doc["providers"][0]["leak_test_secret"] = "sk-live1234567890abcdef1234567890"

    temp_policy = tmp_path / "tampered_policy.json"
    with open(temp_policy, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)

    issues = security_scan.scan_file(str(temp_policy))
    assert len(issues) >= 1, "Expected security scanner to detect synthetic secret in JSON"
    assert any("OpenAI-style key" in issue or "leak_test_secret" in issue for issue in issues), (
        f"Unexpected issue format: {issues}"
    )


def test_admin123_inside_blocklist_is_ignored(tmp_path: Path):
    """Verify that admin123 declared inside a rejected placeholders or blocklist set/list is ignored."""
    code = '''
known_placeholders = {
    "admin123",
    "password123",
}
'''
    temp_file = tmp_path / "blocklist_sample.py"
    temp_file.write_text(code, encoding="utf-8")

    issues = security_scan.scan_file(str(temp_file))
    assert issues == [], f"Expected no issues for admin123 inside blocklist, but got: {issues}"


def test_admin123_outside_blocklist_is_flagged(tmp_path: Path):
    """Verify that admin123 outside a blocklist is detected as a hardcoded secret."""
    code = '''
def authenticate():
    password = "admin123"
    return password
'''
    temp_file = tmp_path / "unprotected_sample.py"
    temp_file.write_text(code, encoding="utf-8")

    issues = security_scan.scan_file(str(temp_file))
    assert len(issues) >= 1, f"Expected issue for unprotected password, got: {issues}"
    assert any("Weak default password" in issue for issue in issues)

