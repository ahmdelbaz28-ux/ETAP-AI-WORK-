"""integrations/llm_request_params.py — capability-driven request parameters (C3/C4).

Every module that talks to a model provider builds its token-limit and sampling
parameters through this helper so that a model which rejects or ignores a
parameter never receives it (verified facts live in
``config/llm-provider-policy.json`` → ``model_capabilities``).

Engineering default: low sampling temperature where the model supports it
(``ENGINEERING_TEMPERATURE``); omitted otherwise.
"""

from __future__ import annotations

from typing import Any

from integrations.provider_policy import model_capabilities

#: Low temperature for deterministic engineering answers (only where supported).
ENGINEERING_TEMPERATURE = 0.2


def _set_path(target: dict[str, Any], dotted: str, value: Any) -> None:
    node = target
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def openai_chat_params(
    model: str,
    *,
    max_tokens: int | None,
    temperature: float | None = ENGINEERING_TEMPERATURE,
) -> dict[str, Any]:
    """Token-limit + sampling params for an OpenAI-compatible ``/chat/completions`` body."""
    caps = model_capabilities(model, "openai")
    params: dict[str, Any] = {}
    if max_tokens:
        params[caps["max_tokens_field"]] = int(max_tokens)
    if caps["supports_temperature"] and temperature is not None:
        params["temperature"] = float(temperature)
    return params


def anthropic_message_params(model: str, *, max_tokens: int | None) -> dict[str, Any]:
    """Token-limit params for the Anthropic ``/messages`` body.

    Anthropic's current API rejects ``temperature`` / ``top_p`` / ``top_k`` on every
    model (HTTP 400 from API version 2026-10-21), so they are never emitted here.
    """
    caps = model_capabilities(model, "anthropic")
    params: dict[str, Any] = {}
    if max_tokens:
        params[caps["max_tokens_field"]] = int(max_tokens)
    return params


def gemini_generation_config(
    model: str,
    *,
    max_tokens: int | None,
    temperature: float | None = ENGINEERING_TEMPERATURE,
) -> dict[str, Any]:
    """``generationConfig`` for the Gemini ``generateContent`` body."""
    caps = model_capabilities(model, "gemini")
    config: dict[str, Any] = {}
    if max_tokens:
        # The field is declared wire-relative ("generationConfig.maxOutputTokens");
        # this helper returns the INNER generationConfig object.
        config[caps["max_tokens_field"].rsplit(".", 1)[-1]] = int(max_tokens)
    if caps["supports_temperature"] and temperature is not None:
        config["temperature"] = float(temperature)
    return config
