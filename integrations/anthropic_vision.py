"""
integrations/anthropic_vision.py — Anthropic Claude Vision API integration

Provides visual perception via Anthropic's Claude API (claude-sonnet-5-5,
claude-opus-5-5, etc.). Used as a fallback in the multi-vendor chain when
Gemini and OpenAI are unavailable.

WHY THIS EXISTS:
    Google Gemini has geographic restrictions. OpenAI requires a different
    key. Claude Vision provides a third option with global availability
    and excellent vision capabilities.

SUPPORTED MODELS:
  - claude-sonnet-5-5 (latest, recommended)
  - claude-opus-5-5
  - claude-sonnet-5
  - claude-haiku-5-5 (fastest, cheapest)

CONFIGURATION (env vars):
    ANTHROPIC_API_KEY      — API key (required)
    ANTHROPIC_VISION_MODEL — Model name (default: claude-sonnet-5-5)
    ANTHROPIC_TIMEOUT      — Per-request timeout in seconds (default: 30)
    ANTHROPIC_MAX_RETRIES  — Max retries on transient errors (default: 3)
    ANTHROPIC_BASE_URL     — Base URL (default: https://api.anthropic.com)

USAGE:
    from integrations.anthropic_vision import anthropic_vision

    analysis = anthropic_vision.analyze_screenshot(
        image_path="/tmp/screenshot.png",
        objective="Click the Run button",
    )

References:
    - integrations/gemini_vision.py (sibling — Gemini backend)
    - integrations/openai_vision.py (sibling — OpenAI backend)
    - integrations/resilience.py (HybridVisionRouter consumer)
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from integrations import _vision_base
from integrations.llm_request_params import anthropic_message_params

logger = logging.getLogger(__name__)

# ─── Optional deps ─────────────────────────────────────────────────────────

try:
    import httpx  # noqa: F401 — used in _make_request_httpx

    HTTPX_AVAILABLE = True
except ImportError:
    HTTPX_AVAILABLE = False

try:
    import PIL  # noqa: F401 — used to check PIL.Image.Image type
    from PIL import Image  # noqa: F401 — kept for isinstance() checks in callers

    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False


# ─── Constants ─────────────────────────────────────────────────────────────

DEFAULT_BASE_URL = "https://api.anthropic.com"
DEFAULT_MODEL = "claude-sonnet-5-5"
DEFAULT_TIMEOUT = 30
DEFAULT_MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 2.0
ANTHROPIC_VERSION = "2023-06-01"

# System prompt — shared across all vision backends via _vision_base
SYSTEM_PROMPT = _vision_base.SYSTEM_PROMPT


# ─── Anthropic Vision Client ───────────────────────────────────────────────


class AnthropicVisionClient:
    """Anthropic Claude Vision API client.

    Graceful degradation:
        - No API key → enabled=False, all calls return None
        - httpx missing → falls back to urllib
        - API error → returns error dict, never raises
    """

    def __init__(self) -> None:
        self.api_key = os.getenv("ANTHROPIC_API_KEY", "")
        self.base_url = os.getenv("ANTHROPIC_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
        self.model = os.getenv("ANTHROPIC_VISION_MODEL", DEFAULT_MODEL)
        self.timeout = int(os.getenv("ANTHROPIC_TIMEOUT", str(DEFAULT_TIMEOUT)))
        self.max_retries = int(os.getenv("ANTHROPIC_MAX_RETRIES", str(DEFAULT_MAX_RETRIES)))

        # ─── Check user-supplied key from Settings UI (DB) ─────────────────
        try:
            from services.api_key_store import api_key_store

            user_config = api_key_store.get_key("anthropic")
            if user_config and user_config.api_key:
                self.api_key = user_config.api_key
                if user_config.base_url:
                    self.base_url = user_config.base_url.rstrip("/")
                if user_config.model_name:
                    self.model = user_config.model_name
                logger.info("Anthropic Vision: using user-supplied key from Settings UI")
        except Exception as exc:  # noqa: BLE001
            logger.debug("Could not load user-supplied Anthropic key: %s", exc)

        self.enabled = bool(self.api_key and PIL_AVAILABLE)

        if self.enabled:
            logger.info(
                "✅ Anthropic Vision initialized — model: %s, base_url: %s, timeout: %ds",
                self.model,
                self.base_url,
                self.timeout,
            )
        else:
            missing: list[str] = []
            if not self.api_key:
                missing.append("ANTHROPIC_API_KEY")
            if not PIL_AVAILABLE:
                missing.append("pillow")
            logger.info("Anthropic Vision disabled — missing: %s", ", ".join(missing))

    # ─── Public API ────────────────────────────────────────────────────────

    def analyze_screenshot(
        self,
        image: Any,
        objective: str,
        context: str | None = None,
    ) -> dict[str, Any] | None:
        """Analyze a screenshot using Anthropic Claude Vision API."""
        if not self.enabled:
            return None

        pil_image = self._to_pil_image(image)
        if pil_image is None:
            return {"error": "invalid_image", "message": "Could not convert input to PIL Image"}

        # Encode image as base64
        image_b64 = self._image_to_base64(pil_image)
        if not image_b64:
            return {"error": "image_encoding_failed", "message": "Could not encode image to base64"}

        # Build the messages (Anthropic format)
        width, height = pil_image.size
        user_text = (
            f"OBJECTIVE: {objective}\n"
            f"SCREENSHOT_SIZE: {width}x{height} pixels\n"
            + (f"PRIOR_CONTEXT: {context}\n" if context else "")
            + "Analyze the screenshot and respond with the JSON object described "
            "in the system instructions. Remember: coordinates must be integers "
            "within the screenshot bounds, and you MUST return valid JSON only."
        )

        messages = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": image_b64,
                        },
                    },
                    {"type": "text", "text": user_text},
                ],
            },
        ]

        # Build request payload (Anthropic format)
        payload = {
            "model": self.model,
            # C4: Anthropic rejects temperature/top_p/top_k — only max_tokens is sent.
            **anthropic_message_params(self.model, max_tokens=2048),
            "system": SYSTEM_PROMPT,
            "messages": messages,
        }

        # Build headers (Anthropic-specific)
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
        }

        url = f"{self.base_url}/v1/messages"

        # Retry loop — delegate to the shared helper (eliminates duplication
        # with integrations/openai_vision.py — SonarCloud S4144).
        return _vision_base.retry_with_backoff(
            make_request=lambda: self._make_request(url, headers, payload),
            parse_response=self._parse_response,
            max_retries=self.max_retries,
            backoff_seconds=RETRY_BACKOFF_SECONDS,
            provider_name="Anthropic Vision",
        )

    def health_check(self) -> dict[str, Any]:
        """Return client status for /health endpoints."""
        return {
            "enabled": self.enabled,
            "model": self.model,
            "base_url": self.base_url,
            "api_key_set": bool(self.api_key),
            "pil_available": PIL_AVAILABLE,
            "httpx_available": HTTPX_AVAILABLE,
            "timeout_seconds": self.timeout,
            "max_retries": self.max_retries,
        }

    # ─── Internal helpers ──────────────────────────────────────────────────

    @staticmethod
    def _to_pil_image(image: Any):
        """Coerce various image inputs into a PIL.Image.Image.

        Delegates to integrations._vision_base.to_pil_image (shared helper,
        eliminates duplication with openai_vision.py).
        """
        return _vision_base.to_pil_image(image, PIL_AVAILABLE)

    @staticmethod
    def _image_to_base64(pil_image) -> str | None:
        """Convert PIL Image to base64 string (no data URL prefix).

        Delegates to integrations._vision_base.image_to_base64_png (shared
        helper, eliminates duplication with openai_vision.py).
        """
        return _vision_base.image_to_base64_png(pil_image)

    def _make_request(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Make the HTTP request to the Anthropic endpoint."""
        if HTTPX_AVAILABLE:
            return self._make_request_httpx(url, headers, payload)
        return self._make_request_urllib(url, headers, payload)

    def _make_request_httpx(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Make request using httpx."""
        import httpx

        with httpx.Client(timeout=self.timeout) as client:
            response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            return response.json()

    def _make_request_urllib(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Fallback: make request using urllib."""
        import urllib.request

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as response:
            body = response.read().decode("utf-8")
            return json.loads(body)

    @staticmethod
    def _parse_response(response: dict[str, Any]) -> dict[str, Any]:
        """Parse the Anthropic Messages API response.

        Expected structure:
        {
            "content": [
                {"type": "text", "text": "{\"description\": ...}"}
            ],
            ...
        }
        """
        try:
            content_blocks = response.get("content", [])
            if not content_blocks:
                return {
                    "error": "no_content",
                    "message": "API returned no content blocks",
                    "raw": str(response)[:500],
                }

            # Find the text block
            text_content = ""
            for block in content_blocks:
                if block.get("type") == "text":
                    text_content += block.get("text", "")

            if not text_content:
                return {
                    "error": "empty_content",
                    "message": "API returned empty text content",
                    "raw": str(response)[:500],
                }

            # Strip markdown code fences if present
            text_content = text_content.strip()
            if text_content.startswith("```"):
                lines = text_content.split("\n")
                text_content = "\n".join(lines[1:-1] if lines[-1].startswith("```") else lines[1:])

            parsed = json.loads(text_content)
            parsed["source"] = "anthropic"
            return parsed

        except json.JSONDecodeError as exc:
            return {
                "error": "json_parse_error",
                "message": f"Could not parse content as JSON: {exc}",
                "raw_content": text_content[:500] if "text_content" in dir() else "?",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "error": "parse_error",
                "message": f"{type(exc).__name__}: {exc}",
                "raw": str(response)[:500],
            }


# ─── Module-level singleton ────────────────────────────────────────────────

anthropic_vision = AnthropicVisionClient()


__all__ = ["AnthropicVisionClient", "anthropic_vision"]
