"""
tests/test_provider_models_current.py — every model id must be current.

The provider policy used to advertise retired generations (claude-3-5-haiku,
gemini-1.5-flash, gpt-3.5-turbo, o1-preview, …). Those ids are gone from the
repository now; this suite is the guard that keeps them gone and that keeps
the policy internally consistent:

  * no retired model id appears in config/, src/, ui/src/, api/,
    integrations/ or services/
  * every ``default_model`` is listed in that provider's ``models`` array
  * the tier models reference models that the policy actually offers
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from integrations.provider_policy import load_provider_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = REPO_ROOT / "config" / "llm-provider-policy.json"

#: Directories the model ids must be current in.
SCOPED_DIRS = ("config", "src", "ui/src", "api", "integrations", "services")

#: Text file extensions that may carry a model id.
SCANNED_SUFFIXES = {".ts", ".tsx", ".py", ".json", ".yaml", ".yml", ".md"}

#: Retired model ids (must never reappear).
RETIRED_MODEL_IDS = (
    "claude-3-haiku-20240307",
    "claude-3-5-haiku-20241022",
    "claude-3-5-sonnet-20241022",
    "claude-3-opus-20240229",
    "claude-3-opus-latest",
    "claaude-3-5-sonnet-latest",
    "claude-3-5-haiku-latest",
    "claude-sonnet-4-5",
    "gpt-3.5-turbo",
    "o1-preview",
    "o1-mini",
    "gpt-4-turbo",
    "gpt-4.1",
    "gpt-4.1-mini",
    "gemini-1.5-flash",
    "gemini-1.5-pro",
    "gemini-1.5-flash-8b",
    "gemini-1.5-flash-latest",
    "gemini-2.0-flash",
    "gemini-2.0-flash-exp",
    "gemini-2.0-flash-lite",
)

#: Retired *generations* matched by pattern (any occurrence is a defect).
RETIRED_MODEL_PATTERNS = (
    re.compile(r"claude-3-(?:haiku|sonnet|opus)"),
    re.compile(r"claude-3\.5-(?:haiku|sonnet|opus)"),
    re.compile(r"claude-3-5-(?:haiku|sonnet|opus)"),
    re.compile(r"gpt-3\.5-turbo"),
    re.compile(r"o1-(?:mini|preview)"),
    re.compile(r"gemini-1\.5-"),
    re.compile(r"gemini-2\.0-"),
    re.compile(r"gpt-4\.1(?:-mini)?\b"),
    re.compile(r"gpt-4-turbo"),
    re.compile(r"gpt-4o(?:-mini)?\b"),
)

#: The current generation that must be present for each major vendor.
REQUIRED_CURRENT_MODELS = {
    "openai": "gpt-5.5",
    "anthropic": "claude-sonnet-5-5",
    "gemini": "gemini-3.8-flash",
}


def _scanned_files() -> list[Path]:
    files: list[Path] = []
    for rel in SCOPED_DIRS:
        root = REPO_ROOT / rel
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in SCANNED_SUFFIXES:
                continue
            rel_parts = path.relative_to(REPO_ROOT).parts
            if any(part in ("node_modules", ".staging-wt", "dist") for part in rel_parts):
                continue
            files.append(path)
    return files


def _scan_text(path: Path) -> str:
    """Text the scan checks for ``path``.

    The provider policy carries the authoritative deny-list of retired ids
    (``retired_models`` — review item C7: the loader and the chat endpoint reject
    every id it names). The deny-list is the ONE place a retired id must appear;
    it is excluded here so the rest of the policy (``models``, ``default_model``,
    ``model_capabilities`` …) is still held to "no retired id anywhere".
    """
    text = path.read_text(encoding="utf-8")
    if path == POLICY_PATH:
        policy = json.loads(text)
        policy.pop("retired_models", None)
        text = json.dumps(policy, ensure_ascii=False, indent=2)
    return text


def test_no_retired_model_id_remains_in_the_repository():
    offenders: list[str] = []
    for path in _scanned_files():
        try:
            text = _scan_text(path)
        except (UnicodeDecodeError, OSError, ValueError):
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        for retired in RETIRED_MODEL_IDS:
            if retired in text:
                offenders.append(f"{rel}: {retired}")
        for pattern in RETIRED_MODEL_PATTERNS:
            match = pattern.search(text)
            if match:
                offenders.append(f"{rel}: {match.group(0)}")

    assert not offenders, "retired model ids still present:\n" + "\n".join(offenders)


def test_policy_default_models_are_current():
    doc = load_provider_policy(POLICY_PATH, reload=True)
    for provider_id, expected in REQUIRED_CURRENT_MODELS.items():
        entry = next(p for p in doc["providers"] if p["id"] == provider_id)
        assert entry["default_model"] == expected, (
            f"provider '{provider_id}' default model must be {expected}"
        )


def test_every_default_model_is_listed_in_its_models_array():
    doc = load_provider_policy(POLICY_PATH, reload=True)
    for entry in doc["providers"]:
        # Custom endpoints have user-supplied models, not a fixed list
        is_custom = entry.get("custom_endpoint", False)
        if is_custom:
            continue
        assert entry["models"], f"provider '{entry['id']}' declares no models"
        assert entry["default_model"] in entry["models"], (
            f"provider '{entry['id']}': default_model {entry['default_model']!r} "
            f"is not in its models array"
        )


def test_no_model_id_is_duplicated_within_a_provider():
    doc = load_provider_policy(POLICY_PATH, reload=True)
    for entry in doc["providers"]:
        models = entry["models"]
        assert len(models) == len(set(models)), (
            f"provider '{entry['id']}' lists a duplicate model id"
        )


def test_tier_models_reference_models_the_policy_offers():
    doc = load_provider_policy(POLICY_PATH, reload=True)
    offered = {m for entry in doc["providers"] for m in entry["models"]}
    for tier, models in doc["model_tiers"].items():
        for model in models:
            assert model in offered, (
                f"tier '{tier}' references {model!r}, which no provider declares"
            )


def test_no_retired_model_in_the_tier_composition():
    doc = load_provider_policy(POLICY_PATH, reload=True)
    for tier, models in doc["model_tiers"].items():
        for model in models:
            for retired in RETIRED_MODEL_IDS:
                assert retired not in model, f"tier '{tier}' uses retired {model!r}"
            for pattern in RETIRED_MODEL_PATTERNS:
                assert not pattern.search(model), (
                    f"tier '{tier}' uses retired model {model!r}"
                )


def test_probe_chat_fallback_models_are_not_retired():
    doc = load_provider_policy(POLICY_PATH, reload=True)
    for entry in doc["providers"]:
        probe = entry.get("probe") or {}
        chat = probe.get("chat_probe")
        if not chat:
            continue
        model = chat["model"]
        for retired in RETIRED_MODEL_IDS:
            assert retired not in model, (
                f"provider '{entry['id']}' chat_probe uses retired model {model!r}"
            )
        for pattern in RETIRED_MODEL_PATTERNS:
            assert not pattern.search(model), (
                f"provider '{entry['id']}' chat_probe uses retired model {model!r}"
            )


def test_worker_and_python_model_mirrors_agree():
    """src/core/config.ts BUILTIN_MODELS == policy default_model per provider."""
    config_source = (REPO_ROOT / "src" / "core" / "config.ts").read_text(encoding="utf-8")
    match = re.search(
        r"export const BUILTIN_MODELS[^=]*=\s*Object\.freeze\(\{(.*?)\}\);",
        config_source,
        re.DOTALL,
    )
    assert match, "BUILTIN_MODELS not found in src/core/config.ts"
    builtin = dict(re.findall(r"'?([A-Za-z0-9_-]+)'?:\s*'([^']+)'", match.group(1)))

    doc = load_provider_policy(POLICY_PATH, reload=True)
    for entry in doc["providers"]:
        if "edge_gateway" not in (entry.get("surfaces") or []):
            continue
        assert builtin.get(entry["id"]) == entry["default_model"], (
            f"src/core/config.ts BUILTIN_MODELS[{entry['id']!r}] = "
            f"{builtin.get(entry['id'])!r} but the policy declares "
            f"{entry['default_model']!r}"
        )


def test_model_router_tier_mirror_matches_the_policy():
    from integrations.model_router import TIER_MODELS, ModelTier

    doc = load_provider_policy(POLICY_PATH, reload=True)
    for tier in ModelTier:
        assert list(TIER_MODELS[tier]) == doc["model_tiers"][tier.value]
