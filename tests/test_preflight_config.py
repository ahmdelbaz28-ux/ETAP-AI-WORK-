"""
tests/test_preflight_config.py — Regression tests for P1-5: Preflight config file assertion.

Verifies that check_required_config_files in scripts/production_cutover_preflight.py
fails closed when config/llm-provider-policy.json is absent.
"""

from pathlib import Path

from scripts.production_cutover_preflight import REPO_ROOT, check_required_config_files


def test_preflight_passes_with_existing_config():
    """Preflight check passes when config/llm-provider-policy.json exists."""
    errors = check_required_config_files(REPO_ROOT)
    assert errors == [], f"Expected no errors, got: {errors}"


def test_preflight_fails_when_config_missing(tmp_path: Path):
    """Preflight check fails closed when config/llm-provider-policy.json is absent."""
    # Run against a clean temporary directory with no config/
    errors = check_required_config_files(tmp_path)
    assert len(errors) > 0
    assert any("config/llm-provider-policy.json" in err for err in errors)
