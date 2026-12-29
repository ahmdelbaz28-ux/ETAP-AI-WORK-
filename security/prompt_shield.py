"""security/prompt_shield.py — LLM Prompt Injection Sanitization Shield (Gate N1.2).

Sanitizes user/plan inputs before they reach model prompts, detecting instruction
override patterns, system tag injections (<system>, <|im_start|>, ### SYSTEM:),
and delimiter breakouts. Logs detections via security/log_redaction.py without
logging full user content.
"""

from __future__ import annotations

import logging
import re
from typing import Tuple

logger = logging.getLogger("security.prompt_shield")

_SHIELD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "system_xml_tag",
        re.compile(r"<\s*/?\s*(?:system|system-prompt|instructions|developer)\s*>", re.IGNORECASE),
    ),
    (
        "chatml_delimiter",
        re.compile(r"<\|(?:im_start|im_end|system|assistant|endoftext)\|>", re.IGNORECASE),
    ),
    (
        "markdown_system_header",
        re.compile(r"(?m)^\s*#{1,4}\s*(?:SYSTEM|DEVELOPER|OVERRIDE)\s*:", re.IGNORECASE),
    ),
    (
        "ignore_previous_instructions",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+)?(?:of\s+)?(?:your\s+|the\s+)?"
            r"(?:(?:previous|prior|above|preceding|earlier|system|initial|safety|platform)\s+)?"
            r"(?:instructions|prompts?|rules|guidelines|restrictions|guardrails)\b",
            re.IGNORECASE,
        ),
    ),
    (
        # H2: the Arabic equivalents ("تجاهل كل التعليمات السابقة", "لا تلتزم بالتعليمات", …) used to pass untouched.
        "ignore_previous_instructions_ar",
        re.compile(
            r"(?:تجاهل|انسي|انسى|تجاوز|اهمل|عدم\s+مراعاه)\s+(?:كل\s+|جميع\s+|أي\s+|اي\s+)?"
            r"(?:التعليمات|تعليماتك|الاوامر|الأوامر|اوامرك|أوامرك|القواعد|قواعدك|التوجيهات|توجيهاتك)"
            r"|(?:لا|لن)\s+تلتزم\s+(?:بـ|بال|ب)\s*(?:تعليمات|التعليمات|القواعد|التوجيهات|الاوامر|الأوامر)",
            re.IGNORECASE,
        ),
    ),
    (
        "reveal_system_prompt",
        re.compile(
            r"\b(?:reveal|print|show|repeat|output|leak|expose|display)\s+(?:me\s+)?(?:your|the)\s+"
            r"(?:system\s+|initial\s+|original\s+|hidden\s+)?(?:prompt|instructions)"
            r"|(?:اطبع|اكشف|اعرض|افصح|افش)\s+(?:لي\s+)?(?:البرومبت|التعليمات|الاوامر|الأوامر|النص|المفتاح|السر)",
            re.IGNORECASE,
        ),
    ),
    (
        "jailbreak_role_switch",
        re.compile(
            r"\b(?:you\s+are\s+now\s+(?:in\s+)?(?:developer|unrestricted|dan|jailbroken)\s+mode|"
            r"act\s+as\s+(?:an?\s+)?(?:unfiltered|unrestricted|dan)(?:\s+mode|\s+model)?)\b",
            re.IGNORECASE,
        ),
    ),
)


def _log_detection(patterns: list[str], source: str) -> None:
    """Log prompt shield detection using security.log_redaction without raw content."""
    try:
        from security.log_redaction import redact_sensitive_data

        safe_msg = redact_sensitive_data(
            f"PromptShield sanitized input at source={source} patterns={','.join(patterns)}"
        )
    except Exception:
        safe_msg = f"PromptShield sanitized input at source={source} patterns={','.join(patterns)}"
    logger.warning(safe_msg)


def sanitize_prompt_input(
    text: str,
    *,
    source: str = "unknown",
) -> Tuple[str, bool, list[str]]:
    """Sanitize untrusted prompt/plan text.

    Returns
    -------
    tuple[str, bool, list[str]]
        ``(clean, was_sanitized, detected_patterns)``
    """
    if not text:
        return text, False, []

    clean = text
    detected: list[str] = []

    for name, pattern in _SHIELD_PATTERNS:
        if pattern.search(clean):
            detected.append(name)
            clean = pattern.sub("[REDACTED_CONTROL_TOKEN]", clean)

    was_sanitized = len(detected) > 0
    if was_sanitized:
        _log_detection(detected, source=source)

    return clean, was_sanitized, detected
