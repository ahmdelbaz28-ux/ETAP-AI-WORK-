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
    "stg": "staging",
    # Production
    "production": "production",
    "prod": "production",
    "prd": "production",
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
    "stg": CATEGORY_STAGING,
    "production": CATEGORY_PROD,
    "prod": CATEGORY_PROD,
    "prd": CATEGORY_PROD,
}

DEV_ENVIRONMENTS = frozenset({"development", "dev", "local", "test", "testing", "ci"})
_PROD_ENVIRONMENTS = frozenset({"production", "prod", "prd", "staging", "stage", "stg"})
_STAGING_ENVIRONMENTS = frozenset({"staging", "stage", "stg"})
_STRICT_PROD_ENVIRONMENTS = frozenset({"production", "prod", "prd"})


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


def resolve_environment(
    default: str = "development",
    strict: bool = False,
    require_explicit: bool = False,
    allow_dev_test_mixed: bool = False,
) -> str:
    """Resolve the authoritative deployment environment name with full cross-variable conflict detection.

    Canonical precedence order:
    1. ENVIRONMENT (canonical deployment variable)
    2. ENV
    3. APP_ENV
    4. default (defaults to 'development')

    Fail-closed guard:
    Checks for mutual contradictions and unrecognized environments between ANY configured
    variables across: (ENVIRONMENT, ENV, APP_ENV).
    Contradictions include:
    - Any unknown environment combined with another configured environment (never silently ignored)
    - In strict mode: any unknown environment variable immediately raises RuntimeError
    - In require_explicit mode: missing explicit environment configuration raises RuntimeError
    - Development vs Production
    - Development vs Staging
    - Staging vs Production
    - Mixed Development and Test categories (unless allowed by policy or ALLOW_DEV_TEST_MIXED=true)
    Raises RuntimeError on any contradiction or unrecognized environment.
    """
    env_keys = ("ENVIRONMENT", "ENV", "APP_ENV")
    specified: dict[str, str] = {}
    categories: dict[str, str] = {}
    unknown_specified: dict[str, str] = {}

    for k in env_keys:
        raw = os.getenv(k)
        if raw is not None and raw.strip():
            clean = raw.strip().lower()
            canonical = ENV_ALIASES.get(clean)
            if canonical is None:
                unknown_specified[k] = raw
                if strict:
                    raise RuntimeError(
                        f"Unknown environment '{raw}' specified in {k}. "
                        f"Approved environments: {sorted(ENV_ALIASES.keys())}. Fail closed."
                    )
            cat = ENV_CATEGORY.get(clean, "unknown")
            specified[k] = canonical or clean
            categories[k] = cat

    if not specified:
        if require_explicit:
            raise RuntimeError(
                "Explicit environment configuration (ENVIRONMENT, ENV, or APP_ENV) is required for deployment-sensitive execution. Fail closed."
            )
        norm_default = ENV_ALIASES.get(default.strip().lower(), default.strip().lower())
        return norm_default

    # Rule 1: Unknown environment variables must NEVER be allowed or silently ignored.
    # Fail closed on any unknown environment variable (singleton or combined).
    if unknown_specified:
        if len(specified) > 1:
            raise RuntimeError(
                f"Contradictory environment configuration detected across variables: unrecognized environment "
                f"{unknown_specified} conflicts with configured environments: {specified}. Fail closed."
            )
        first_k = next(iter(unknown_specified))
        raw_val = unknown_specified[first_k]
        raise RuntimeError(
            f"Unknown or unapproved environment '{raw_val}' specified in {first_k}. "
            f"Approved environments: {sorted(ENV_ALIASES.keys())}. Fail closed."
        )

    # Rule 2: Cross-category contradiction check
    distinct_categories = set(categories.values())
    if len(distinct_categories) > 1:
        has_prod = CATEGORY_PROD in distinct_categories
        has_staging = CATEGORY_STAGING in distinct_categories
        has_dev = CATEGORY_DEV in distinct_categories
        has_test = CATEGORY_TEST in distinct_categories
        has_unknown = "unknown" in distinct_categories

        if (
            (has_prod and has_staging)
            or (has_prod and (has_dev or has_test))
            or (has_staging and (has_dev or has_test))
            or (has_unknown and (has_prod or has_staging or has_dev or has_test))
        ):
            raise RuntimeError(
                f"Contradictory environment configuration detected across variables: {specified} "
                f"(categories: {categories}). Conflicting environments cannot be specified simultaneously. Fail closed."
            )

        # Mixed Development and Test policy check
        if has_dev and has_test:
            primary_specified = {k: v for k, v in specified.items() if k in ("ENVIRONMENT", "ENV")}
            primary_categories = {categories[k] for k in primary_specified}

            is_subordinate_test = (
                len(primary_categories) <= 1
                and categories.get("APP_ENV") == CATEGORY_TEST
                and primary_categories <= {CATEGORY_DEV}
            )

            policy_allowed = (
                allow_dev_test_mixed
                or os.getenv("ALLOW_DEV_TEST_MIXED", "").strip().lower() in ("1", "true", "yes")
                or os.getenv("ALLOW_MIXED_DEV_TEST", "").strip().lower() in ("1", "true", "yes")
                or is_subordinate_test
            )
            if not policy_allowed:
                raise RuntimeError(
                    f"Contradictory environment configuration detected across variables: mixed development "
                    f"and test environments across variables: {specified} (categories: {categories}). "
                    f"Mixed development and test configurations are not permitted without explicit compatibility policy. Fail closed."
                )

    # Precedence: ENVIRONMENT -> ENV -> APP_ENV -> default
    for k in env_keys:
        if k in specified:
            return specified[k]

    return default.strip().lower()


def get_environment(
    default: str = "development",
    strict: bool = False,
    require_explicit: bool = False,
) -> str:
    """Return the normalized environment name (default: ``development``)."""
    return resolve_environment(
        default=default,
        strict=strict,
        require_explicit=require_explicit,
    )


def is_dev_environment() -> bool:
    """True only inside the explicit development/test allow-list. Fails closed (False) on contradiction."""
    try:
        env = get_environment()
        return env in DEV_ENVIRONMENTS
    except Exception:
        return False


def is_hf_deployment() -> bool:
    """Return True if running inside a Hugging Face Space deployment."""
    return bool(os.getenv("SPACE_ID") or os.getenv("HF_SPACE_ID"))


def precheck_deployment_environment() -> str:
    """Establish deployment environment precheck before importing database or ORM engines.

    1. In Hugging Face Spaces (SPACE_ID/HF_SPACE_ID detected), an explicit, valid environment
       (e.g., ENVIRONMENT=staging or production) is mandatory. Missing environment variables
       fail closed immediately (no silent fallback to development/SQLite).
    2. Unknown singleton variables and contradictory environment configurations abort startup.
    3. If resolved environment is Staging or Production, executes production config validation
       before database engine construction, ensuring dedicated Staging PostgreSQL and rejecting
       production database references in Staging.
    4. Preserves local development and test behavior when not in a deployment.
    """
    is_hf = is_hf_deployment()
    env = resolve_environment(
        default="development",
        strict=True,
        require_explicit=is_hf,
    )
    if is_hf and env not in ("production", "staging", "prod", "prd", "stg", "stage"):
        allow_dev = os.getenv("ALLOW_DEV_ON_HF_SPACE", "").strip().lower() in ("1", "true", "yes")
        if not allow_dev:
            raise RuntimeError(
                f"Environment '{env}' is not permitted in Hugging Face Space deployment. "
                "Explicit Staging or Production environment is required. Fail closed."
            )
    if env in ("production", "staging", "prod", "prd", "stg", "stage"):
        from api.config_prod import validate_production_config

        validate_production_config(require_auth_keys=False, default_environment=env)
    return env


def is_production_environment() -> bool:
    """True inside the explicit production/staging allow-list. Fails closed (True) on contradiction."""
    try:
        env = get_environment()
        return env in _PROD_ENVIRONMENTS
    except Exception:
        return True


def is_staging_environment() -> bool:
    """True inside explicit staging environment."""
    try:
        env = get_environment()
        return env in _STAGING_ENVIRONMENTS
    except Exception:
        return False


def is_strict_production_environment() -> bool:
    """True ONLY inside strict production environment (excludes staging)."""
    try:
        env = get_environment()
        return env in _STRICT_PROD_ENVIRONMENTS
    except Exception:
        return True


def resolve_docs_url_policy() -> tuple[str | None, str | None, str | None]:
    """Return unified ``(docs_url, redoc_url, openapi_url)`` policy across all entrypoints.

    - Strict production (production/prod/prd): always disabled ``(None, None, None)``.
    - Staging (staging/stage/stg): controlled by ``ENABLE_API_DOCS_STAGING`` (default ``false``
      — fail-closed per audit 2026-12; the live staging Space exposed Swagger publicly).
    - Development / Testing: controlled by ``ENABLE_DOCS`` (default ``true``).
    """
    if is_strict_production_environment():
        return None, None, None
    if is_staging_environment():
        raw = os.environ.get("ENABLE_API_DOCS_STAGING")
        if raw is None:
            # SECURITY (audit 2026-12): staging /docs used to default to OPEN —
            # the live staging Space exposed the full Swagger surface publicly.
            # Default is now DISABLED (fail-closed); operators may still opt in
            # explicitly by setting ENABLE_API_DOCS_STAGING=true.
            raw = os.environ.get("ENABLE_DOCS", "false")
        enabled = raw.strip().lower() in ("1", "true", "yes", "on")
    else:
        enabled = os.environ.get("ENABLE_DOCS", "true").strip().lower() in ("1", "true", "yes", "on")
    if not enabled:
        return None, None, None
    return "/docs", "/redoc", "/openapi.json"


def auth_disabled_allowed() -> bool:
    """Whether the ``ENGINEERING_SERVICE_AUTH_DISABLED`` or ``AUTH_DISABLED`` bypass may be honoured.

    Strict Fail-Closed Invariants:
    1. Returns False if neither ENGINEERING_SERVICE_AUTH_DISABLED nor AUTH_DISABLED is explicitly truthy ("1", "true", "yes").
    2. Returns False if NO environment variable (ENVIRONMENT, ENV, APP_ENV) is explicitly set
       (never allows implicit default development bypass).
    3. Returns False if ANY configured variable is unknown or not in DEV_ENVIRONMENTS allow-list.
    4. Returns False if resolve_environment raises an error (e.g. cross-variable contradiction).
    5. Returns False if resolved environment is in production/staging (production, prod, prd, staging, stage, stg).
    6. Returns True ONLY if all configured variables strictly resolve to approved DEV_ENVIRONMENTS.
    """
    flag_1 = os.environ.get("ENGINEERING_SERVICE_AUTH_DISABLED", "").strip().lower()
    flag_2 = os.environ.get("AUTH_DISABLED", "").strip().lower()
    if flag_1 not in ("1", "true", "yes") and flag_2 not in ("1", "true", "yes"):
        return False

    env_keys = ("ENVIRONMENT", "ENV", "APP_ENV")
    specified_keys = [k for k in env_keys if os.environ.get(k) and os.environ.get(k, "").strip()]
    if not specified_keys:
        return False

    # Every single specified environment variable must be recognized and in DEV_ENVIRONMENTS
    for k in specified_keys:
        clean = os.environ[k].strip().lower()
        canonical = ENV_ALIASES.get(clean)
        if canonical is None or canonical not in DEV_ENVIRONMENTS:
            return False

    try:
        resolved = resolve_environment(strict=True, require_explicit=True, allow_dev_test_mixed=True)
    except Exception:
        return False

    if resolved in _PROD_ENVIRONMENTS or resolved in ("production", "staging", "prod", "stage", "prd", "stg"):
        return False

    return resolved in DEV_ENVIRONMENTS


def get_allowed_cors_origins(env: str | None = None) -> list[str]:
    """Return explicit, environment-isolated CORS origins.

    Staging and Production origins are strictly separated:
    - Staging NEVER implicitly includes Production origins.
    - Production NEVER includes Staging origins.
    - Localhost is strictly forbidden in Staging and Production.
    - Wildcard origins ('*') are rejected.
    """
    from urllib.parse import urlparse

    if env is None:
        try:
            target_env = get_environment()
        except Exception:
            target_env = "production"
    else:
        target_env = ENV_ALIASES.get(env.strip().lower(), env.strip().lower())

    origins: list[str] = []

    if target_env in ("staging", "stage", "stg"):
        origins.extend([
            "https://etap-ai-work-staging.vercel.app",
            "https://bazahmedux-ahmedetap.hf.space",
            "https://ahmedetap-staging-proxy.ahmedetap.workers.dev",
            "https://huggingface.co",
        ])
    elif target_env in ("production", "prod", "prd"):
        origins.extend([
            "https://etap-ai-work.vercel.app",
            "https://ahmdelbaz28-ahmedetap-platform.hf.space",
            "https://huggingface.co",
        ])
    else:
        # Development / Test
        origins.extend([
            "http://localhost:3000",
            "http://localhost:5173",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:5173",
            "https://etap-ai-work-staging.vercel.app",
            "https://bazahmedux-ahmedetap.hf.space",
            "https://huggingface.co",
        ])

    # Validate and merge extra origins from environment
    extra_sources = [
        os.getenv("EXTRA_CORS_ORIGINS", ""),
        os.getenv("ENGINEERING_SERVICE_CORS_ORIGINS", ""),
        os.getenv("CORS_ALLOWED_ORIGINS", ""),
    ]
    for source in extra_sources:
        for raw in source.split(","):
            cleaned = raw.strip()
            if not cleaned or cleaned == "*":
                continue
            parsed = urlparse(cleaned)
            # Must be valid http/https URL with host
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                continue
            # Localhost is never permitted in staging/production via extra origins
            if target_env in _PROD_ENVIRONMENTS:
                hostname = parsed.hostname or ""
                if hostname in ("localhost", "127.0.0.1") or hostname.endswith(".localhost"):
                    continue
            norm_origin = f"{parsed.scheme}://{parsed.netloc}"
            if norm_origin not in origins:
                origins.append(norm_origin)

    return origins
