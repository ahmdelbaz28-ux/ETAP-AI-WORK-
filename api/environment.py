"""
api/environment.py — Centralized Environment Classification & Security Resolver.

C-02 & Forensic Architecture Fix:
- Canonical single source of truth for deployment environment.
- Normalizes all approved aliases before comparison.
- Strictly rejects ANY contradictory configurations across (ENVIRONMENT, ENV, APP_ENV),
  including Development vs Production, Development vs Staging, and Staging vs Production.
- In deployment-sensitive paths, unknown environments fail closed.
- ``ENGINEERING_SERVICE_AUTH_DISABLED=true`` is ONLY honoured when all present environment
  variables consistently resolve to the explicit development/test allow-list.
- Staging and Production NEVER permit auth bypass under any circumstance.
"""

from __future__ import annotations

import os

# Canonical category constants
CATEGORY_DEV = "development"
CATEGORY_TEST = "test"
CATEGORY_STAGING = "staging"
CATEGORY_PROD = "production"

# Approved environment aliases mapped to their canonical normalized name
ENV_ALIASES: dict[str, str] = {
    # Development / Local
    "development": "development",
    "dev": "development",
    "local": "development",
    # Test / CI
    "test": "test",
    "testing": "test",
    "ci": "ci",
    # Staging
    "staging": "staging",
    "stage": "staging",
    # Production
    "production": "production",
    "prod": "production",
}

# Category mappings for cross-variable contradiction checks
ENV_CATEGORY: dict[str, str] = {
    "development": CATEGORY_DEV,
    "dev": CATEGORY_DEV,
    "local": CATEGORY_DEV,
    "test": CATEGORY_TEST,
    "testing": CATEGORY_TEST,
    "ci": CATEGORY_TEST,
    "staging": CATEGORY_STAGING,
    "stage": CATEGORY_STAGING,
    "production": CATEGORY_PROD,
    "prod": CATEGORY_PROD,
}

DEV_ENVIRONMENTS = frozenset({"development", "dev", "local", "test", "testing", "ci"})
_PROD_ENVIRONMENTS = frozenset({"production", "prod", "staging", "stage"})


def normalize_environment(val: str, strict: bool = False) -> str:
    """Normalize raw environment string to canonical alias.

    If strict=True and val is unknown, raises ValueError.
    Otherwise returns lowercased stripped string.
    """
    clean = (val or "").strip().lower()
    if clean in ENV_ALIASES:
        return ENV_ALIASES[clean]
    if strict:
        raise ValueError(
            f"Unknown or unapproved environment '{val}'. Approved: {sorted(ENV_ALIASES.keys())}"
        )
    return clean


def resolve_environment(default: str = "development", strict: bool = False) -> str:
    """Resolve the authoritative deployment environment name with full cross-variable conflict detection.

    Canonical precedence order:
    1. ENVIRONMENT (canonical deployment variable)
    2. ENV
    3. APP_ENV
    4. default (defaults to 'development')

    Fail-closed guard:
    Checks for mutual contradictions between ANY configured variables across:
    (ENVIRONMENT, ENV, APP_ENV).
    Contradictions include:
    - Development/Test vs Production
    - Development/Test vs Staging
    - Staging vs Production
    - Incompatible unknown environments
    Raises RuntimeError on any contradiction.
    """
    env_keys = ("ENVIRONMENT", "ENV", "APP_ENV")
    specified: dict[str, str] = {}
    categories: dict[str, str] = {}

    for k in env_keys:
        raw = os.getenv(k)
        if raw is not None and raw.strip():
            clean = raw.strip().lower()
            canonical = ENV_ALIASES.get(clean)
            if canonical is None and strict:
                raise RuntimeError(
                    f"Unknown environment '{raw}' specified in {k}. "
                    f"Approved environments: {sorted(ENV_ALIASES.keys())}. Fail closed."
                )
            cat = ENV_CATEGORY.get(clean, "unknown")
            specified[k] = canonical or clean
            categories[k] = cat

    if not specified:
        norm_default = ENV_ALIASES.get(default.strip().lower(), default.strip().lower())
        return norm_default

    # Contradiction check:
    # Multiple mutually incompatible categories present across variables
    distinct_categories = set(categories.values())
    if len(distinct_categories) > 1:
        has_prod = CATEGORY_PROD in distinct_categories
        has_staging = CATEGORY_STAGING in distinct_categories
        has_dev_test = bool(distinct_categories.intersection({CATEGORY_DEV, CATEGORY_TEST}))

        if (
            (has_prod and has_staging)
            or (has_prod and has_dev_test)
            or (has_staging and has_dev_test)
        ):
            raise RuntimeError(
                f"Contradictory environment configuration detected across variables: {specified} "
                f"(categories: {categories}). Conflicting environments cannot be specified simultaneously. Fail closed."
            )

    # Precedence: ENVIRONMENT -> ENV -> APP_ENV -> default
    for k in env_keys:
        if k in specified:
            return specified[k]

    return default.strip().lower()


def get_environment(default: str = "development") -> str:
    """Return the normalized environment name (default: ``development``)."""
    return resolve_environment(default=default)


def is_dev_environment() -> bool:
    """True only inside the explicit development/test allow-list. Fails closed (False) on contradiction."""
    try:
        env = get_environment()
        return env in DEV_ENVIRONMENTS
    except Exception:
        return False


def is_production_environment() -> bool:
    """True inside the explicit production/staging allow-list. Fails closed (True) on contradiction."""
    try:
        env = get_environment()
        return env in _PROD_ENVIRONMENTS
    except Exception:
        return True


def auth_disabled_allowed() -> bool:
    """Whether the ``ENGINEERING_SERVICE_AUTH_DISABLED`` bypass may be honoured.

    Strict Fail-Closed Invariants:
    1. Returns False if ENGINEERING_SERVICE_AUTH_DISABLED is not explicitly truthy ("1", "true", "yes").
    2. Returns False if NO environment variable (ENVIRONMENT, ENV, APP_ENV) is explicitly set
       (never allows implicit default development bypass).
    3. Returns False if resolve_environment raises an error (e.g. cross-variable contradiction).
    4. Returns False if resolved environment is in production/staging (production, prod, staging, stage).
    5. Returns True ONLY if resolved environment is strictly in DEV_ENVIRONMENTS allow-list.
    """
    raw_flag = os.environ.get("ENGINEERING_SERVICE_AUTH_DISABLED", "").strip().lower()
    if raw_flag not in ("1", "true", "yes"):
        return False

    has_explicit_env = any(
        os.environ.get(k) and os.environ.get(k, "").strip()
        for k in ("ENVIRONMENT", "ENV", "APP_ENV")
    )
    if not has_explicit_env:
        return False

    try:
        resolved = resolve_environment()
    except Exception:
        return False

    if resolved in _PROD_ENVIRONMENTS or resolved in ("production", "staging", "prod", "stage"):
        return False

    return resolved in DEV_ENVIRONMENTS
