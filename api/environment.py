"""
Environment classification helpers for authentication gating.

C-02 fix: ``ENGINEERING_SERVICE_AUTH_DISABLED=true`` must ONLY be honoured
in explicit development/test environments. Every request-time bypass re-checks
the environment through :func:`auth_disabled_allowed` (defense-in-depth), so a
misconfigured deployment (e.g. ``ENVIRONMENT=qa`` or an empty value) fails
closed instead of silently disabling authentication.
"""

from __future__ import annotations

import os

DEV_ENVIRONMENTS = frozenset({"development", "dev", "local", "test", "testing", "ci"})

_PROD_ENVIRONMENTS = frozenset({"production", "prod", "staging"})


def resolve_environment(default: str = "development") -> str:
    """Resolve the authoritative deployment environment name.

    Canonical precedence order:
    1. ENVIRONMENT (canonical deployment variable)
    2. ENV
    3. APP_ENV
    4. default (defaults to 'development')

    Fail-closed guard:
    If contradictory environments (e.g. staging and production) are simultaneously
    specified across (ENVIRONMENT, ENV, APP_ENV), raises RuntimeError to prevent
    hazardous split-brain execution or environment cross-talk.
    """
    raw_environment = os.getenv("ENVIRONMENT")
    raw_env = os.getenv("ENV")
    raw_app_env = os.getenv("APP_ENV")

    specified: dict[str, str] = {}
    if raw_environment and raw_environment.strip():
        specified["ENVIRONMENT"] = raw_environment.strip().lower()
    if raw_env and raw_env.strip():
        specified["ENV"] = raw_env.strip().lower()
    if raw_app_env and raw_app_env.strip():
        specified["APP_ENV"] = raw_app_env.strip().lower()

    if not specified:
        return default.strip().lower()

    # Contradiction check: Fail closed if both production and staging are present
    has_prod = any(v in ("production", "prod") for v in specified.values())
    has_staging = any(v == "staging" for v in specified.values())
    if has_prod and has_staging:
        raise RuntimeError(
            f"Contradictory environment configuration detected: {specified}. "
            "Both production and staging are specified simultaneously. Fail closed."
        )

    # Canonical precedence: ENVIRONMENT -> ENV -> APP_ENV -> default
    if "ENVIRONMENT" in specified:
        return specified["ENVIRONMENT"]
    if "ENV" in specified:
        return specified["ENV"]
    if "APP_ENV" in specified:
        return specified["APP_ENV"]

    return default.strip().lower()


def get_environment(default: str = "development") -> str:
    """Return the normalized environment name (default: ``development``)."""
    return resolve_environment(default=default)


def is_dev_environment() -> bool:
    """True only inside the explicit development/test allow-list."""
    return get_environment() in DEV_ENVIRONMENTS


def is_production_environment() -> bool:
    """True inside the explicit production allow-list."""
    return get_environment() in _PROD_ENVIRONMENTS


def auth_disabled_allowed() -> bool:
    """Whether the ``ENGINEERING_SERVICE_AUTH_DISABLED`` bypass may be honoured.

    Returns ``False`` when the variable is unset, OR when ``ENVIRONMENT``/``ENV``
    is missing (no implicit ``development`` default for the bypass), OR when the
    explicitly configured environment is not in the development allow-list.
    This is the fail-closed gate for C-02.
    """
    disabled = os.environ.get("ENGINEERING_SERVICE_AUTH_DISABLED", "").lower() in (
        "1",
        "true",
        "yes",
    )
    if not disabled:
        return False
    env = os.environ.get("ENVIRONMENT") or os.environ.get("ENV")
    if not env:
        return False
    return env.lower() in DEV_ENVIRONMENTS
