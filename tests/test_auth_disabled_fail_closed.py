"""
Regression tests for C-02: ENGINEERING_SERVICE_AUTH_DISABLED fail-closed.

The bypass may only be honoured in explicit dev/test environments. Any other
value (``qa``, ``live``, typo, or unset ENVIRONMENT) must fail closed — at
startup (non-zero exit) and at request time (denied).
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from api.environment import auth_disabled_allowed, is_dev_environment

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.parametrize("env_value", ["development", "dev", "local", "test", "testing", "ci"])
def test_auth_disabled_allowed_in_dev_allowlist(monkeypatch, env_value: str) -> None:
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", env_value)
    assert auth_disabled_allowed() is True
    assert is_dev_environment() is True


@pytest.mark.parametrize("env_value", ["qa", "live", "preview", "staging-eu", "prod", "production"])
def test_auth_disabled_rejected_outside_dev_allowlist(monkeypatch, env_value: str) -> None:
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", env_value)
    assert auth_disabled_allowed() is False
    assert is_dev_environment() is False


def test_auth_disabled_rejected_when_environment_unset(monkeypatch) -> None:
    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "true")
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    assert auth_disabled_allowed() is False


def test_auth_disabled_var_unset_is_false(monkeypatch) -> None:
    monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert auth_disabled_allowed() is False


def test_startup_exits_nonzero_when_auth_disabled_in_qa() -> None:
    """Importing api.routes with AUTH_DISABLED=true ENVIRONMENT=qa must exit(1)."""
    code = (
        "import os\n"
        'os.environ["ENGINEERING_SERVICE_AUTH_DISABLED"] = "true"\n'
        'os.environ["ENVIRONMENT"] = "qa"\n'
        "import api.routes\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode != 0, (
        f"expected non-zero exit, got {result.returncode}: {result.stderr}"
    )
    assert "NOT allowed" in result.stderr


def test_startup_accepts_auth_disabled_in_development() -> None:
    code = (
        "import os\n"
        'os.environ["ENGINEERING_SERVICE_AUTH_DISABLED"] = "true"\n'
        'os.environ["ENVIRONMENT"] = "development"\n'
        "import api.routes\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, f"expected success in development: {result.stderr}"


@pytest.mark.parametrize(
    "env_vars",
    [
        {"ENVIRONMENT": "development", "ENV": "production"},
        {"ENVIRONMENT": "dev", "APP_ENV": "prod"},
        {"ENVIRONMENT": "staging", "ENV": "dev"},
        {"ENVIRONMENT": "production", "ENV": "staging"},
        {"ENVIRONMENT": "test", "APP_ENV": "production"},
        {"ENV": "ci", "APP_ENV": "staging"},
    ],
)
def test_cross_variable_contradictions_fail_closed(monkeypatch, env_vars: dict[str, str]) -> None:
    """Contradictory environment configurations across ENVIRONMENT, ENV, APP_ENV must raise RuntimeError and fail closed."""
    from api.environment import is_production_environment, resolve_environment

    monkeypatch.setenv("ENGINEERING_SERVICE_AUTH_DISABLED", "true")
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)

    for k, v in env_vars.items():
        monkeypatch.setenv(k, v)

    with pytest.raises(RuntimeError, match="Contradictory environment configuration"):
        resolve_environment()

    # Security invariant: Contradiction must fail-closed on auth gating
    assert auth_disabled_allowed() is False
    assert is_dev_environment() is False
    assert is_production_environment() is True


def test_consistent_environment_aliases_across_variables(monkeypatch) -> None:
    """Consistent synonyms across variables must agree and resolve without error."""
    from api.environment import resolve_environment

    monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("APP_ENV", "local")

    resolved = resolve_environment()
    assert resolved == "development"
    assert is_dev_environment() is True
    assert auth_disabled_allowed() is False  # disabled flag not set


def test_environment_precedence_order(monkeypatch) -> None:
    """Canonical precedence ENVIRONMENT -> ENV -> APP_ENV within consistent categories."""
    from api.environment import resolve_environment

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)

    # 1. APP_ENV only
    monkeypatch.setenv("APP_ENV", "testing")
    assert resolve_environment() == "test"

    # 2. ENV overrides APP_ENV
    monkeypatch.setenv("ENV", "test")
    assert resolve_environment() == "test"

    # 3. ENVIRONMENT overrides both
    monkeypatch.setenv("ENVIRONMENT", "ci")
    assert resolve_environment() == "ci"

