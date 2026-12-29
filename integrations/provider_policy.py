"""
integrations/provider_policy.py — Single-point LLM provider policy loader (M4.5).

``config/llm-provider-policy.json`` is THE provider/model policy decision
point. This module is the only Python reader of that document and is
deliberately stdlib-only (``json`` + ``pathlib``) so light-weight consumers
such as ``api.chat_stream`` can import it without dragging in the OpenAI /
Langfuse stack.

Fail-closed contract
--------------------
Every read goes through :func:`load_provider_policy`, which validates the
document before returning it. A missing file, malformed JSON, duplicate
provider id, empty tier or unknown cascade tier raises
:class:`ProviderPolicyError` — consumers must surface the error, never
silently fall back to a hard-coded allow-list.

Consumers
---------
* ``integrations/model_router.py``  — re-exports ``get_provider_policy`` /
  ``resolve_model`` (the cascade decision point).
* ``api/chat_stream.py``            — provider allow-list + env mapping.
* ``src/core/providers.ts``         — same document, read at build time.
* ``src/mastra/lib/model-config.ts``— same document, read at build time.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Iterable

logger = logging.getLogger(__name__)

#: Repository-relative location of the single policy document.
DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "llm-provider-policy.json"
)

#: Environment override (used by tests and by deployments that vendor the file).
POLICY_PATH_ENV = "LLM_PROVIDER_POLICY_PATH"

#: Known surfaces a provider may be exposed on.
KNOWN_SURFACES = frozenset({"chat_stream", "edge_gateway", "mastra", "byok"})

#: Auth schemes a provider's ``probe`` block may declare.
KNOWN_PROBE_AUTH_SCHEMES = frozenset({"bearer", "x_api_key", "query_key"})

_lock = threading.RLock()
_cache: dict[str, Any] | None = None
_cache_path: str | None = None


class ProviderPolicyError(RuntimeError):
    """Raised when the provider policy document is missing or invalid."""


# ─────────────────────────────────────────────────────────────────────────────
# Validation
# ─────────────────────────────────────────────────────────────────────────────

def validate_provider_policy(doc: Any) -> list[str]:
    """Return a list of policy problems (empty ⇒ valid). Never raises."""
    problems: list[str] = []

    if not isinstance(doc, dict):
        return ["policy document must be a JSON object"]

    providers = doc.get("providers")
    if not isinstance(providers, list) or not providers:
        problems.append("'providers' must be a non-empty list")
        providers = []

    seen: set[str] = set()
    for i, entry in enumerate(providers):
        if not isinstance(entry, dict):
            problems.append(f"providers[{i}] must be an object")
            continue
        pid = entry.get("id")
        if not isinstance(pid, str) or not pid:
            problems.append(f"providers[{i}] has no 'id'")
            continue
        if pid in seen:
            problems.append(f"duplicate provider id '{pid}'")
        seen.add(pid)

        if entry.get("enabled") not in (True, False):
            problems.append(f"provider '{pid}': 'enabled' must be a boolean")

        surfaces = entry.get("surfaces")
        if not isinstance(surfaces, list) or not surfaces:
            problems.append(f"provider '{pid}': 'surfaces' must be a non-empty list")
        else:
            unknown = [s for s in surfaces if s not in KNOWN_SURFACES]
            if unknown:
                problems.append(f"provider '{pid}': unknown surface(s) {unknown}")

        env = entry.get("env")
        if not isinstance(env, dict) or not all(
            isinstance(env.get(k), str) and env.get(k)
            for k in ("api_key", "base_url", "model")
        ):
            problems.append(f"provider '{pid}': 'env' must define api_key/base_url/model")

        custom_endpoint = bool(entry.get("custom_endpoint", False))

        if not isinstance(entry.get("default_model"), str):
            problems.append(f"provider '{pid}': 'default_model' must be a string")
        elif not entry.get("default_model") and not custom_endpoint:
            problems.append(f"provider '{pid}': 'default_model' must be a non-empty string")
        if not isinstance(entry.get("base_url"), str):
            problems.append(f"provider '{pid}': 'base_url' must be a string")
        elif not entry.get("base_url") and not custom_endpoint:
            problems.append(f"provider '{pid}': 'base_url' must be a non-empty string")

        models = entry.get("models")
        if custom_endpoint:
            # A custom endpoint has no fixed base URL, no known model list and
            # no default model — the user supplies all three. The probe then
            # validates whatever the user entered.
            if not isinstance(entry.get("user_supplied"), list):
                problems.append(
                    f"provider '{pid}': a custom endpoint must declare 'user_supplied'",
                )
        else:
            if not isinstance(models, list) or not models:
                problems.append(f"provider '{pid}': 'models' must be a non-empty list")
            elif entry.get("default_model") not in models:
                problems.append(
                    f"provider '{pid}': 'default_model' {entry.get('default_model')!r} "
                    "must be listed in 'models'",
                )

        # A provider that can hold a user-supplied key must also declare how
        # that key is tested. Without a probe the "Test Connection" button
        # could only ever answer "unknown" — which is exactly the defect this
        # policy block removes.
        if "byok" in (surfaces or []):
            probe = entry.get("probe")
            if not isinstance(probe, dict):
                problems.append(f"provider '{pid}': 'probe' block is required for byok providers")
            else:
                scheme = probe.get("auth_scheme")
                if scheme not in KNOWN_PROBE_AUTH_SCHEMES:
                    problems.append(
                        f"provider '{pid}': probe.auth_scheme {scheme!r} is not one of "
                        f"{sorted(KNOWN_PROBE_AUTH_SCHEMES)}",
                    )
                if not isinstance(probe.get("models_path"), str) or not probe.get("models_path"):
                    problems.append(f"provider '{pid}': probe.models_path must be a non-empty string")
                chat_probe = probe.get("chat_probe")
                if chat_probe is not None:
                    if not isinstance(chat_probe, dict):
                        problems.append(f"provider '{pid}': probe.chat_probe must be an object or null")
                    else:
                        if not chat_probe.get("path"):
                            problems.append(f"provider '{pid}': probe.chat_probe.path is required")
                        if not chat_probe.get("model") and not custom_endpoint:
                            problems.append(f"provider '{pid}': probe.chat_probe.model is required")
                requires = probe.get("requires")
                if requires is not None and not isinstance(requires, list):
                    problems.append(f"provider '{pid}': probe.requires must be a list")
                if probe.get("models_listing_public"):
                    # A public model listing ignores the credential, so it can
                    # never validate a key — an authenticated chat probe is
                    # mandatory, otherwise the Test button could only ever
                    # report a meaningless success.
                    if not chat_probe:
                        problems.append(
                            f"provider '{pid}': a public model listing requires a "
                            "'probe.chat_probe' to validate the key",
                        )

    chat_wire_types = doc.get("chat_wire_types")
    if chat_wire_types is not None:
        if not isinstance(chat_wire_types, list) or not chat_wire_types:
            problems.append("'chat_wire_types' must be a non-empty list when present")
        elif not all(isinstance(w, str) and w for w in chat_wire_types):
            problems.append("'chat_wire_types' entries must be non-empty strings")

    tiers = doc.get("model_tiers")
    if not isinstance(tiers, dict) or not tiers:
        problems.append("'model_tiers' must be a non-empty object")
        tiers = {}
    for tier_name, models in tiers.items():
        if not isinstance(models, list) or not models:
            problems.append(f"model_tiers['{tier_name}'] must be a non-empty list")

    cascade = doc.get("cascade")
    if not isinstance(cascade, dict):
        problems.append("'cascade' must be an object")
        cascade = {}

    default_tier = cascade.get("default_tier")
    if default_tier is not None and default_tier not in tiers:
        problems.append(f"cascade.default_tier '{default_tier}' is not a declared tier")

    escalation = cascade.get("escalation")
    if escalation is not None:
        if not isinstance(escalation, dict):
            problems.append("cascade.escalation must be an object")
        else:
            for src, dst in escalation.items():
                if src not in tiers:
                    problems.append(
                        f"cascade.escalation source '{src}' is not a declared tier"
                    )
                if dst is not None and dst not in tiers:
                    problems.append(
                        f"cascade.escalation target '{dst}' is not a declared tier"
                    )

    problems.extend(_validate_retired_models(doc))
    problems.extend(_validate_model_capabilities(doc))

    return problems


# ─────────────────────────────────────────────────────────────────────────────
# Retired models (C7) + per-model request capabilities (C3/C4)
# ─────────────────────────────────────────────────────────────────────────────

KNOWN_CAPABILITY_API_TYPES = frozenset({"openai", "anthropic", "gemini"})
_CAPABILITY_BOOL_KEYS = ("supports_temperature", "supports_top_p", "supports_top_k")
_CAPABILITY_MAX_TOKENS_FIELDS = frozenset(
    {"max_tokens", "max_completion_tokens", "generationConfig.maxOutputTokens"}
)


def _retired_entries(doc: Any) -> list[dict[str, Any]]:
    block = doc.get("retired_models") if isinstance(doc, dict) else None
    models = block.get("models") if isinstance(block, dict) else None
    return [m for m in (models or []) if isinstance(m, dict)]


def _validate_retired_models(doc: Any) -> list[str]:
    """A retired id may not be any provider's default or listed model (fail-closed)."""
    problems: list[str] = []
    retired = {str(m.get("id")) for m in _retired_entries(doc) if m.get("id")}
    for entry in doc.get("providers") or []:
        if not isinstance(entry, dict):
            continue
        pid = entry.get("id")
        if entry.get("default_model") in retired:
            problems.append(f"provider '{pid}': default_model '{entry['default_model']}' is retired")
        listed = [m for m in (entry.get("models") or []) if m in retired]
        if listed:
            problems.append(f"provider '{pid}': retired model(s) still listed: {listed}")
        probe = ((entry.get("probe") or {}).get("chat_probe") or {}) if isinstance(entry.get("probe"), dict) else {}
        if probe.get("model") in retired:
            problems.append(f"provider '{pid}': probe.chat_probe.model '{probe['model']}' is retired")
    return problems


def _validate_model_capabilities(doc: Any) -> list[str]:
    """Structural validation of the capability rules (a broken rule set must not load)."""
    problems: list[str] = []
    block = doc.get("model_capabilities")
    if not isinstance(block, dict) or not isinstance(block.get("rules"), list) or not block["rules"]:
        return ["'model_capabilities.rules' must be a non-empty list"]
    seen: set[str] = set()
    for i, rule in enumerate(block["rules"]):
        where = f"model_capabilities.rules[{i}]"
        if not isinstance(rule, dict):
            problems.append(f"{where} must be an object")
            continue
        rid = rule.get("id")
        if not isinstance(rid, str) or not rid:
            problems.append(f"{where} has no 'id'")
        elif rid in seen:
            problems.append(f"{where}: duplicate rule id '{rid}'")
        seen.add(rid or "")
        if rule.get("api_type") not in KNOWN_CAPABILITY_API_TYPES:
            problems.append(f"{where}: api_type {rule.get('api_type')!r} is not one of {sorted(KNOWN_CAPABILITY_API_TYPES)}")
        match = rule.get("match")
        if not isinstance(match, list) or not match or not all(isinstance(m, str) and m for m in match):
            problems.append(f"{where}: 'match' must be a non-empty list of globs")
        if rule.get("max_tokens_field") not in _CAPABILITY_MAX_TOKENS_FIELDS:
            problems.append(f"{where}: max_tokens_field {rule.get('max_tokens_field')!r} is unknown")
        for key in _CAPABILITY_BOOL_KEYS:
            if key in rule and not isinstance(rule[key], bool):
                problems.append(f"{where}: {key} must be a boolean when present")
    return problems


def retired_model_ids(
    path: str | os.PathLike[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """``{model_id: {retired_on, provider, source}}`` for every retired model."""
    return {
        str(m["id"]): m
        for m in _retired_entries(get_provider_policy(path))
        if m.get("id")
    }


def _strip_model_prefix(model: str) -> str:
    """``openai/gpt-5.5`` → ``gpt-5.5``; ``nvidia/nemotron-3.5-lightning-30b-a3b`` keeps its tail."""
    name = (model or "").strip()
    return name.rsplit("/", 1)[-1] if "/" in name else name


def model_capabilities(
    model: str,
    api_type: str,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Capabilities of ``model`` on the ``api_type`` wire (first matching rule wins).

    Fail-closed: an unknown ``api_type`` or a model no rule matches returns the
    conservative contract (omit every optional sampling parameter). The max-token
    field is always the wire's native required field.
    """
    wire = (api_type or "openai").strip().lower()
    native_field = {
        "openai": "max_tokens",
        "anthropic": "max_tokens",
        "gemini": "generationConfig.maxOutputTokens",
    }.get(wire, "max_tokens")
    conservative = {
        "id": "conservative-unverified",
        "api_type": wire,
        "max_tokens_field": native_field,
        "supports_temperature": False,
        "supports_top_p": False,
        "supports_top_k": False,
        "reasoning_effort_field": None,
    }
    if wire not in KNOWN_CAPABILITY_API_TYPES:
        return conservative
    name = _strip_model_prefix(model).lower()
    rules = get_provider_policy(path).get("model_capabilities", {}).get("rules", [])
    for rule in rules:
        if rule.get("api_type") != wire:
            continue
        if any(fnmatch.fnmatchcase(name, pattern.lower()) for pattern in rule.get("match", [])):
            return {
                "id": rule["id"],
                "api_type": wire,
                "max_tokens_field": rule["max_tokens_field"],
                "supports_temperature": bool(rule.get("supports_temperature", False)),
                "supports_top_p": bool(rule.get("supports_top_p", False)),
                "supports_top_k": bool(rule.get("supports_top_k", False)),
                "reasoning_effort_field": rule.get("reasoning_effort_field"),
            }
    return conservative


def assert_model_not_retired(
    model: str,
    path: str | os.PathLike[str] | None = None,
) -> None:
    """Raise :class:`ProviderPolicyError` when ``model`` (prefix-stripped) is retired."""
    name = _strip_model_prefix(model).lower()
    retired = retired_model_ids(path)
    if name in {rid.lower() for rid in retired}:
        entry = next(v for k, v in retired.items() if k.lower() == name)
        raise ProviderPolicyError(
            f"model '{model}' was retired on {entry.get('retired_on', 'unknown')} "
            f"({entry.get('source', 'no source recorded')})"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Loading (cached, fail-closed)
# ─────────────────────────────────────────────────────────────────────────────

def _resolve_policy_path(path: str | os.PathLike[str] | None = None) -> Path:
    if path is not None:
        return Path(path)
    env_path = os.environ.get(POLICY_PATH_ENV)
    if env_path:
        return Path(env_path)
    return DEFAULT_POLICY_PATH


def load_provider_policy(
    path: str | os.PathLike[str] | None = None,
    *,
    reload: bool = False,
) -> dict[str, Any]:
    """Load **and validate** the provider policy document (fail-closed).

    The result is cached per resolved path; pass ``reload=True`` (or change
    ``LLM_PROVIDER_POLICY_PATH``) to re-read.
    """
    global _cache, _cache_path

    resolved = _resolve_policy_path(path)
    key = str(resolved.resolve()) if resolved.exists() else str(resolved)

    with _lock:
        if not reload and _cache is not None and _cache_path == key:
            return _cache

        if not resolved.is_file():
            raise ProviderPolicyError(
                f"LLM provider policy not found at '{resolved}'. "
                "config/llm-provider-policy.json is the single policy point "
                "and MUST ship with the deployment."
            )

        try:
            doc = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProviderPolicyError(
                f"LLM provider policy at '{resolved}' could not be parsed: {exc}"
            ) from exc

        problems = validate_provider_policy(doc)
        if problems:
            raise ProviderPolicyError(
                "LLM provider policy is invalid: " + "; ".join(problems)
            )

        _cache = doc
        _cache_path = key
        return doc


def get_provider_policy(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Return the validated provider policy (the single decision point)."""
    return load_provider_policy(path)


def invalidate_policy_cache() -> None:
    """Drop the cached document (tests / hot-reload)."""
    global _cache, _cache_path
    with _lock:
        _cache = None
        _cache_path = None


# ─────────────────────────────────────────────────────────────────────────────
# Derived views (what consumers actually use)
# ─────────────────────────────────────────────────────────────────────────────

def _enabled_on(policy: dict[str, Any], surface: str | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in policy.get("providers", []):
        if not entry.get("enabled", False):
            continue
        if surface is not None and surface not in entry.get("surfaces", []):
            continue
        out.append(entry)
    return out


def allowed_provider_ids(
    surface: str | None = None,
    path: str | os.PathLike[str] | None = None,
) -> tuple[str, ...]:
    """Provider ids enabled on ``surface`` — the canonical allow-list."""
    return tuple(e["id"] for e in _enabled_on(get_provider_policy(path), surface))


def provider_env_map(
    path: str | os.PathLike[str] | None = None,
) -> dict[str, dict[str, str]]:
    """``{provider_id: {"api_key": ENV, "base_url": ENV, "model": ENV}}``."""
    return {e["id"]: dict(e["env"]) for e in _enabled_on(get_provider_policy(path), None)}


def provider_defaults(
    surface: str | None = None,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, dict[str, str]]:
    """``{provider_id: {"base_url": ..., "default_model": ...}}``."""
    return {
        e["id"]: {"base_url": e["base_url"], "default_model": e["default_model"]}
        for e in _enabled_on(get_provider_policy(path), surface)
    }


def tier_models(
    tier: str,
    path: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Models declared for ``tier`` in the policy (fail-closed on unknown tier)."""
    policy = get_provider_policy(path)
    models = policy.get("model_tiers", {}).get(tier)
    if not models:
        raise ProviderPolicyError(f"tier '{tier}' is not declared in the policy")
    return list(models)


def declared_tiers(path: str | os.PathLike[str] | None = None) -> tuple[str, ...]:
    return tuple(get_provider_policy(path).get("model_tiers", {}).keys())


def cascade_enabled(path: str | os.PathLike[str] | None = None) -> bool:
    """Whether model cascading is enabled **by the policy** (not a feature flag)."""
    return bool(get_provider_policy(path).get("cascade", {}).get("enabled", False))


def escalation_target(
    tier: str,
    path: str | os.PathLike[str] | None = None,
) -> str | None:
    escalation = get_provider_policy(path).get("cascade", {}).get("escalation") or {}
    return escalation.get(tier)


def tier_of_model(
    model: str,
    path: str | os.PathLike[str] | None = None,
) -> str | None:
    """Reverse lookup: which tier declares ``model`` (first match wins)."""
    tiers = get_provider_policy(path).get("model_tiers", {})
    for tier_name, models in tiers.items():
        if model in (models or []):
            return tier_name
    return None


def iter_policy_providers(
    surface: str | None = None,
    path: str | os.PathLike[str] | None = None,
) -> Iterable[dict[str, Any]]:
    return tuple(_enabled_on(get_provider_policy(path), surface))


# ─────────────────────────────────────────────────────────────────────────────
# Catalog views (used by the key store, the catalog endpoint and the probe
# registry — every consumer of "which providers exist and how are they
# tested" reads them from here, never from a duplicated constant).
# ─────────────────────────────────────────────────────────────────────────────

#: Surface whose providers may store a user-supplied (BYOK) API key.
BYOK_SURFACE = "byok"


def byok_provider_ids(
    path: str | os.PathLike[str] | None = None,
) -> tuple[str, ...]:
    """Provider ids that may hold a user-supplied key in the encrypted store."""
    return allowed_provider_ids(BYOK_SURFACE, path)


def provider_models(
    provider_id: str,
    path: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Model ids declared for ``provider_id`` by the policy."""
    for entry in get_provider_policy(path).get("providers", []):
        if entry.get("id") == provider_id:
            return list(entry.get("models") or [])
    raise ProviderPolicyError(f"provider '{provider_id}' is not declared in the policy")


def provider_probe(
    provider_id: str,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """The probe block declared for ``provider_id`` by the policy."""
    for entry in get_provider_policy(path).get("providers", []):
        if entry.get("id") == provider_id:
            probe = entry.get("probe")
            if not isinstance(probe, dict):
                raise ProviderPolicyError(
                    f"provider '{provider_id}' has no 'probe' block in the policy",
                )
            return dict(probe)
    raise ProviderPolicyError(f"provider '{provider_id}' is not declared in the policy")


def _provider_entry(
    provider_id: str,
    path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Return the raw policy entry for ``provider_id`` (fail closed)."""
    for entry in get_provider_policy(path).get("providers", []):
        if entry.get("id") == provider_id:
            return entry
    raise ProviderPolicyError(f"provider '{provider_id}' is not declared in the policy")


def provider_api_type(
    provider_id: str,
    path: str | os.PathLike[str] | None = None,
) -> str:
    """The wire protocol of ``provider_id`` (``openai``, ``anthropic``, …)."""
    entry = _provider_entry(provider_id, path)
    return str(entry.get("api_type") or "openai")


def provider_is_custom_endpoint(
    provider_id: str,
    path: str | os.PathLike[str] | None = None,
) -> bool:
    """True when the provider's endpoint (and model) is supplied by the user."""
    return bool(_provider_entry(provider_id, path).get("custom_endpoint", False))


def provider_user_supplied(
    provider_id: str,
    path: str | os.PathLike[str] | None = None,
) -> tuple[str, ...]:
    """The configuration fields the user must supply for this provider."""
    entry = _provider_entry(provider_id, path)
    supplied = entry.get("user_supplied") or []
    if not isinstance(supplied, list):
        raise ProviderPolicyError(
            f"provider '{provider_id}': 'user_supplied' must be a list",
        )
    return tuple(str(field) for field in supplied)


def chat_wire_types(path: str | os.PathLike[str] | None = None) -> tuple[str, ...]:
    """Wire protocols the Python SSE chat endpoint can drive."""
    declared = get_provider_policy(path).get("chat_wire_types") or []
    return tuple(str(w) for w in declared)


def chat_capable_provider_ids(
    path: str | os.PathLike[str] | None = None,
) -> tuple[str, ...]:
    """Provider ids the chat stream endpoint can serve.

    A provider qualifies when it is declared on the ``chat_stream`` surface
    (server-side env key) **or** it is declared on the ``byok`` surface and
    its ``api_type`` is one of the policy's ``chat_wire_types`` (encrypted
    key store + user-supplied base URL / model).
    """
    doc = get_provider_policy(path)
    wire_types = {str(w) for w in (doc.get("chat_wire_types") or [])}
    ids: list[str] = []
    for entry in doc.get("providers", []):
        if not entry.get("enabled", False):
            continue
        surfaces = entry.get("surfaces") or []
        if "chat_stream" in surfaces:
            ids.append(entry["id"])
            continue
        if "byok" in surfaces and str(entry.get("api_type") or "openai") in wire_types:
            ids.append(entry["id"])
    return tuple(ids)


def provider_catalog(
    path: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Masked, secret-free catalog of the BYOK providers.

    Returns one dict per provider with the keys the UI needs to render a
    provider card: ``id``, ``name``, ``api_type``, ``base_url``,
    ``default_model``, ``models``, ``probe``, ``docs_url`` and ``surfaces``.
    No credential ever appears here.
    """
    catalog: list[dict[str, Any]] = []
    for entry in get_provider_policy(path).get("providers", []):
        if not entry.get("enabled", False):
            continue
        if BYOK_SURFACE not in (entry.get("surfaces") or []):
            continue
        catalog.append(
            {
                "id": entry["id"],
                "name": entry.get("name") or entry["id"],
                "api_type": entry.get("api_type") or "openai",
                "base_url": entry.get("base_url") or "",
                "default_model": entry.get("default_model") or "",
                "models": list(entry.get("models") or []),
                "probe": dict(entry.get("probe") or {}),
                "docs_url": entry.get("docs_url") or "",
                "surfaces": list(entry.get("surfaces") or []),
                "custom_endpoint": bool(entry.get("custom_endpoint", False)),
                "user_supplied": list(entry.get("user_supplied") or []),
            },
        )
    return catalog
