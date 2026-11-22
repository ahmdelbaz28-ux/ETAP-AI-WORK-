"""
tests/test_provider_catalog_sync.py — the provider catalog must not drift.

The catalog used to exist in FOUR places with four different provider lists:

  * ``services/api_key_store.py``  → APIKeyStore.SUPPORTED_PROVIDERS (15)
  * ``ui/src/lib/providers.ts``     → POPULAR_PROVIDERS (21)
  * ``src/core/config.ts``          → BUILTIN_PROVIDERS (10)
  * ``config/llm-provider-policy.json`` (the SSOT)

This suite asserts that the SSOT is the only place a provider id is decided
and that every consumer agrees with it.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from integrations.provider_policy import (
    byok_provider_ids,
    load_provider_policy,
    provider_catalog,
)
from services.api_key_store import APIKeyStore

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "config" / "llm-provider-policy.json"
UI_PROVIDERS_PATH = REPO_ROOT / "ui" / "src" / "lib" / "providers.ts"
WORKER_CONFIG_PATH = REPO_ROOT / "src" / "core" / "config.ts"
WORKER_PROVIDERS_PATH = REPO_ROOT / "src" / "core" / "providers.ts"


def _policy() -> dict:
    return load_provider_policy(POLICY_PATH, reload=True)


def _ids_with_surface(surface: str) -> list[str]:
    doc = _policy()
    return [
        p["id"]
        for p in doc["providers"]
        if p.get("enabled", False) and surface in (p.get("surfaces") or [])
    ]


# ─────────────────────────────────────────────────────────────────────────────
# 1. The key store is derived from the policy — not hard-coded
# ─────────────────────────────────────────────────────────────────────────────


def test_api_key_store_provider_set_is_derived_from_the_policy():
    assert set(APIKeyStore.SUPPORTED_PROVIDERS) == set(byok_provider_ids(POLICY_PATH))


def test_api_key_store_has_no_hard_coded_provider_list():
    """The old 15-provider literal must be gone from the key store."""
    source = (REPO_ROOT / "services" / "api_key_store.py").read_text(encoding="utf-8")
    assert "POLICY_SUPPORTED_PROVIDERS" in source, (
        "services/api_key_store.py must derive its provider set from the policy"
    )
    # No set/dict literal may enumerate provider ids.
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Set, ast.Dict, ast.List, ast.Tuple)):
            literals = [
                element.value
                for element in (
                    node.elts if isinstance(node, ast.Set) else
                    [k for k in node.keys if k is not None]
                    if isinstance(node, ast.Dict) else node.elts
                )
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            ]
            if len(literals) >= 3:
                for provider_id in byok_provider_ids(POLICY_PATH):
                    assert provider_id not in literals, (
                        f"services/api_key_store.py must not hard-code the provider "
                        f"id '{provider_id}' in a literal collection"
                    )


def test_key_store_fails_closed_when_the_policy_is_unreadable(monkeypatch, tmp_path):
    """An unreadable policy must disable the key store, not widen it."""
    from integrations import provider_policy
    from services import api_key_store

    missing = tmp_path / "missing-policy.json"
    monkeypatch.setenv(provider_policy.POLICY_PATH_ENV, str(missing))
    provider_policy.invalidate_policy_cache()

    try:
        assert api_key_store._policy_supported_providers() == ()
        assert api_key_store.APIKeyStore.supported_providers() == frozenset()
    finally:
        monkeypatch.delenv(provider_policy.POLICY_PATH_ENV, raising=False)
        provider_policy.invalidate_policy_cache()


# ─────────────────────────────────────────────────────────────────────────────
# 2. The UI no longer hard-codes a provider list
# ─────────────────────────────────────────────────────────────────────────────


def test_ui_provider_module_has_no_hard_coded_provider_list():
    """ui/src/lib/providers.ts must expose types + a live catalog, not a list."""
    source = UI_PROVIDERS_PATH.read_text(encoding="utf-8")
    assert "export const POPULAR_PROVIDERS: PopularProvider[] = [];" in source, (
        "ui/src/lib/providers.ts must start with an EMPTY catalog that is filled "
        "from GET /api/v1/providers/catalog"
    )
    # No provider endpoint may be baked into the UI module.
    doc = load_provider_policy(POLICY_PATH, reload=True)
    for entry in doc["providers"]:
        base_url = entry.get("base_url") or ""
        # Custom endpoints have no fixed base URL (user-supplied), skip the check
        if base_url:
            assert base_url not in source, (
                f"ui/src/lib/providers.ts must not hard-code the endpoint {base_url!r} "
                f"for provider '{entry['id']}'"
            )
        assert entry.get("docs_url", "") not in source, (
            f"ui/src/lib/providers.ts must not hard-code the docs url for "
            f"provider '{entry['id']}'"
        )


def test_ui_consumers_use_the_backend_catalog():
    """The three settings surfaces must read the catalog, not a literal list."""
    for rel in (
        "ui/src/components/settings/ProviderKeysPanel.tsx",
        "ui/src/pages/settings/ProvidersTab.tsx",
        "ui/src/pages/Settings.tsx",
    ):
        source = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "useProviderCatalog" in source, (
            f"{rel} must render the provider list from the backend catalog"
        )


def test_ui_catalog_ids_equal_the_backend_supported_set():
    """UI catalog ids == backend key-store ids (both from the policy)."""
    backend = set(APIKeyStore.SUPPORTED_PROVIDERS)
    catalog = {entry["id"] for entry in provider_catalog(POLICY_PATH)}

    assert catalog <= backend, f"UI offers providers the backend rejects: {catalog - backend}"
    assert backend <= catalog, f"backend supports providers the UI hides: {backend - catalog}"
    assert catalog == backend


# ─────────────────────────────────────────────────────────────────────────────
# 3. The worker agrees with the policy, per surface
# ─────────────────────────────────────────────────────────────────────────────


def _worker_builtin_providers() -> list[str]:
    source = WORKER_CONFIG_PATH.read_text(encoding="utf-8")
    match = re.search(
        r"export const BUILTIN_PROVIDERS[^=]*=\s*\[(.*?)\]\s*as const",
        source,
        re.DOTALL,
    )
    assert match, "BUILTIN_PROVIDERS not found in src/core/config.ts"
    return re.findall(r"'([^']+)'", match.group(1))


def test_worker_builtin_providers_match_the_edge_gateway_surface():
    worker = _worker_builtin_providers()
    policy = _ids_with_surface("edge_gateway")
    assert set(worker) == set(policy)
    assert len(worker) == len(policy), "duplicate ids in BUILTIN_PROVIDERS"


def test_worker_and_backend_agree_per_surface():
    """chat_stream surface: worker has no chat surface; Python is authoritative."""
    doc = _policy()
    for surface in doc["surfaces"]:
        policy_ids = set(_ids_with_surface(surface))
        if surface == "edge_gateway":
            assert set(_worker_builtin_providers()) == policy_ids
        elif surface == "chat_stream":
            assert policy_ids == {"openai", "anthropic", "gemini"}
        elif surface == "mastra":
            assert policy_ids == {"openai"}
        elif surface == "byok":
            assert policy_ids == set(APIKeyStore.SUPPORTED_PROVIDERS)


def test_worker_policy_module_reads_the_same_document():
    """src/core/providers.ts must load config/llm-provider-policy.json."""
    source = WORKER_PROVIDERS_PATH.read_text(encoding="utf-8")
    assert "llm-provider-policy.json" in source


# ─────────────────────────────────────────────────────────────────────────────
# 4. The catalog endpoint shape
# ─────────────────────────────────────────────────────────────────────────────


def test_catalog_entries_expose_the_documented_shape():
    entries = provider_catalog(POLICY_PATH)
    assert entries
    for entry in entries:
        assert set(entry) == {
            "id",
            "name",
            "api_type",
            "base_url",
            "default_model",
            "models",
            "probe",
            "docs_url",
            "surfaces",
            "custom_endpoint",
            "user_supplied",
        }
        assert entry["id"]
        assert entry["name"]
        # Custom endpoints may have empty models arrays (user-supplied models)
        is_custom = entry.get("probe", {}).get("chat_probe") is not None and entry.get("models", []) == []
        if not is_custom:
            assert entry["models"], f"provider '{entry['id']}' declares no models"
        assert entry["probe"]["auth_scheme"] in {"bearer", "x_api_key", "query_key"}
        if entry["custom_endpoint"]:
            assert "base_url" in entry["user_supplied"], (
                f"custom endpoint '{entry['id']}' must declare a user-supplied base URL"
            )
        # No secret material in the catalog: the field set is fixed above and
        # no value may look like a credential.
        serialized = json.dumps(entry)
        assert "sk-" not in serialized
        assert "api_key\":" not in serialized


def test_catalog_endpoint_is_registered_on_the_fastapi_app():
    """GET /api/v1/providers/catalog must exist on the FastAPI app."""
    from api.routes import app

    paths = set(app.openapi()["paths"])
    assert "/api/v1/providers/catalog" in paths


def test_worker_exposes_the_same_catalog_route():
    source = (REPO_ROOT / "src" / "index.ts").read_text(encoding="utf-8")
    assert "/api/v1/providers/catalog" in source
    assert "providers-catalog" in source
