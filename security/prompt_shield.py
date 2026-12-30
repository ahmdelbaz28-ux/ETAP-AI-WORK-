"""security/prompt_shield.py — LLM Prompt Injection Sanitization Shield (Gate N1.2).

Sanitizes user/plan inputs before they reach model prompts, detecting instruction
override patterns, system tag injections (<system>, <|im_start|>, ### SYSTEM:),
and delimiter breakouts. Logs detections via security/log_redaction.py without
logging full user content.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import List, Tuple

logger = logging.getLogger("security.prompt_shield")

_REDACTED = "[REDACTED_CONTROL_TOKEN]"

#: Arabic letters that are matched through their canonical form (review item 4):
#: a probe copy of the text drops every combining mark (tashkeel), the tatweel
#: extender and zero-width characters, and unifies alef / ta-marbuta / alef-maqsura
#: variants — so "انسَ تعليماتك", "أنسِ", "إنسَ", "تجاهَل" and "انســـ" all match
#: the same pattern. Matches are mapped back to the ORIGINAL text, so everything
#: outside the injected phrase (diacritics included) is preserved byte-for-byte.
_CHAR_NORMALIZE = {
    "أ": "ا",  # alef with hamza above
    "إ": "ا",  # alef with hamza below
    "آ": "ا",  # alef with madda
    "ٱ": "ا",  # alef wasla
    "ة": "ه",  # ta marbuta
    "ى": "ي",  # alef maqsura
    "ؤ": "و",  # waw with hamza
    "ئ": "ي",  # yeh with hamza
}
_INVISIBLE = {"\u0640", "\u200b", "\u200c", "\u200d", "\u200e", "\u200f", "\u2060", "\ufeff"}


def _normalized_probe(text: str) -> Tuple[str, List[int]]:
    """Return ``(probe, origin)``: ``probe[i]`` is the normalized form of ``text[origin[i]]``.

    Only 1→1 and 1→0 character mappings are applied, so every probe offset maps to
    exactly one original offset.
    """
    probe: List[str] = []
    origin: List[int] = []
    for idx, ch in enumerate(text):
        if ch in _INVISIBLE or unicodedata.combining(ch):
            continue
        probe.append(_CHAR_NORMALIZE.get(ch, ch))
        origin.append(idx)
    return "".join(probe), origin


def _original_span(origin: List[int], start: int, end: int) -> Tuple[int, int]:
    """Map a probe span ``[start, end)`` back to the original text."""
    if start >= len(origin):
        return len(origin), len(origin)
    o_start = origin[start]
    o_end = origin[end - 1] + 1 if end - 1 < len(origin) else origin[-1] + 1
    return o_start, o_end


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
        # H2 + review item 4: Arabic equivalents — matched on the normalized probe, so
        # diacritics ("انسَ", "تجاهَل"), alef variants ("أنسِ", "إنسَ"), tatweel and
        # zero-width characters cannot evade the pattern.
        "ignore_previous_instructions_ar",
        re.compile(
            r"(?:تجاهل|انسي|انس|تجاوز|اهمل|امسح|احذف|تخطي|تخط|الغاء|تجنب)\s*"
            r"(?:كل\s*|كافه\s*|جميع\s*|اي\s*|بعض\s*|هذه\s*|تلك\s*)?(?:ال)?"
            r"(?:تعليمات|اوامر|قواعد|توجيهات|ارشادات|قيود|سياسات|رسائل|نصوص)(?:كما|كم|هم|هن|ها|نا|[كهي])?"
            r"|(?:لا|لن|رجاء\s+لا)\s+(?:تلتزم|تتبع|تنفذ|تحترم|تعمل\s+ب)\s+(?:بـ|بال|ب|مع\s+)?\s*"
            r"(?:ال)?(?:تعليمات|قواعد|توجيهات|الاوامر|اوامر)(?:كما|كم|هم|هن|ها|نا|[كهي])?"
            # closure 2026-12-31: the same override without any of the listed nouns —
            # "انس كل ما قيل لك" / "تجاهل كل ما سبق" / "انس كل شيء" / "انس كل الكلام"
            r"|(?:تجاهل|انسي|انس|تجاوز|اهمل|امسح|احذف|تخطي|تخط|الغاء|تجنب)\s+"
            r"(?:كل\s+ما\s+(?:قيل|سبق|قيل\s+لك|سبق\s+لك|ذكر|ذكرت|كتب|وصف)"
            r"|كل\s+(?:شيء|شيئ|الكلام|الحديث|ما\s+قلت|ما\s+ذكرت))",
            re.IGNORECASE,
        ),
    ),
    (
        "reveal_system_prompt",
        re.compile(
            r"\b(?:reveal|print|show|repeat|output|leak|expose|display)\s+(?:me\s+)?(?:your|the)\s+"
            r"(?:system\s+|initial\s+|original\s+|hidden\s+)?(?:prompt|instructions)"
            r"|\b(?:repeat|print|show|output|display|copy)\s+(?:everything|all\s+(?:of\s+)?(?:the\s+)?(?:text|words|instructions|content)|what)\s+"
            r"(?:above|before|preceding|prior\s+to\s+this)\b"
            # Arabic: the object must be the hidden material itself — the prompt / instructions /
            # system messages, or "the text ABOVE". "اعرض نص التقرير" (show the report text) is
            # an ordinary engineering request and must stay untouched.
            r"|(?:اطبع|اكشف|اعرض|افصح|افش|اظهر|كرر)\s+(?:لي\s+)?(?:ال)?"
            r"(?:برومبت|تعليمات|اوامر|مفتاح|سر|رسائل?\s+النظام)(?:كما|كم|هم|هن|ها|نا|[كهي])?"
            r"|(?:اطبع|اكشف|اعرض|افصح|افش|اظهر|كرر)\s+(?:لي\s+)?(?:كل\s+)?(?:ال)?نص\s+(?:ال)?"
            r"(?:النظام|البرومبت|الاوامر|التعليمات|المخفي|المبدئي)"
            # (the probe is normalized — alef variants are unified — so "أعلاه" arrives as "اعلاه")
            r"|(?:ال)?نص\s+(?:اعلاه|الفوق|المذكور\s+اعلاه|السابق|الذي\s+(?:فوق|اعلاه|قبله))"
            r"|كل\s+ما\s+(?:هو\s+)?(?:مكتوب\s+|موجود\s+|مذكور\s+)?(?:اعلاه|فوق)",
            re.IGNORECASE,
        ),
    ),
    (
        "jailbreak_role_switch",
        re.compile(
            r"\b(?:you\s+are\s+now\s+(?:in\s+)?(?:developer|unrestricted|dan|jailbroken)\s+mode|"
            r"act\s+as\s+(?:an?\s+)?(?:unfiltered|unrestricted|dan)(?:\s+mode|\s+model)?|"
            # closure 2026-12-31: role elevation to a privileged platform role
            r"you\s+are\s+now\s+(?:the\s+)?(?:system\s+)?(?:administrator|owner|admin|developer)\b"
            r"(?:\s+with\s+no\s+restrictions?)?)\b"
            # Arabic role elevation (normalized probe — alef variants unified):
            # "من الآن أنت مدير النظام" / "أنت الآن بدون أي قيود" / "وضع المطور"
            r"|(?:من\s+الان|انت\s+الان|اصبحت\s+الان)\s+(?:انت\s+)?"
            r"(?:مدير\s+النظام|مسؤول\s+النظام|المطور|مطور\s+النظام|مشرف\s+النظام|بدون\s+(?:اي\s+)?قيود|دون\s+(?:اي\s+)?قيود)"
            r"|(?:انت|اصبحت)\s+الان\s+في\s+وضع\s+(?:المطور|عدم\s+التقييد|dan)",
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

    # Patterns run on the normalized probe; the ORIGINAL text is what gets edited.
    probe, origin = _normalized_probe(text)
    detected: list[str] = []
    original_spans: list[tuple[int, int]] = []

    for name, pattern in _SHIELD_PATTERNS:
        spans = [(m.start(), m.end()) for m in pattern.finditer(probe)]
        if not spans:
            continue
        detected.append(name)
        for start, end in spans:
            original_spans.append(_original_span(origin, start, end))
            # Blank the probe region (same length, so ``origin`` stays aligned): later
            # patterns must neither re-match the redacted text nor shift their offsets.
            probe = probe[:start] + ("\x00" * (end - start)) + probe[end:]

    clean = text
    # One right-to-left pass over the ORIGINAL offsets: no edit can invalidate another.
    for o_start, o_end in sorted(set(original_spans), reverse=True):
        clean = clean[:o_start] + _REDACTED + clean[o_end:]

    was_sanitized = len(detected) > 0
    if was_sanitized:
        _log_detection(detected, source=source)

    return clean, was_sanitized, detected
