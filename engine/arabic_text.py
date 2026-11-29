"""Deterministic Arabic and bilingual voice/text normalization utilities (VG-01).

Designed for byte-for-byte parity with ``ui/src/lib/arabicText.ts``.
Zero randomness, zero LLM dependency, safe word-boundary phrase matching.
"""

from __future__ import annotations

import re
import unicodedata

# Arabic diacritics / harakat / Quranic annotation marks and tatweel
_DIACRITICS_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_ALEF_VARIANTS_RE = re.compile(r"[أإآٱ]")
_NON_TOKEN_CHARS_RE = re.compile(r"[^\w]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

# Eastern Arabic-Indic (U+0660..U+0669) and Extended Persian/Urdu (U+06F0..U+06F9) digits
_DIGIT_TRANSLATION = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "01234567890123456789",
)

# Negation cues indicating the speaker is canceling or rejecting an action rather than invoking it
_NEGATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|\s)(?:don t|dont|do not|never|avoid|skip)(?=\s|$)"),
    re.compile(
        r"(?:^|\s)(?:لا تسوي|لا تشغل|لا تعمل|لا تفعل|لا تبدا|لا تحسب|ما نبي|ما ابي|ما ابغي|ما يحتاج|مش عايز|مش عاوز|مو الحين)(?=\s|$)"
    ),
)

_ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF]")


def normalize_arabic(text: str) -> str:
    """Normalize Arabic/English text identically to ``normalizeArabic`` in TypeScript.

    Steps:
    1. Unicode NFKC normalization (decomposes presentation forms & ligatures).
    2. Fold Arabic-Indic digits (``٠-٩``, ``۰-۹``) to ASCII ``0-9``.
    3. Strip Arabic diacritics (tashkeel) and kashida/tatweel (``ـ``).
    4. Normalize alef variants (``أ إ آ ٱ`` → ``ا``), alef maksura (``ى`` → ``ي``),
       and taa marbuta (``ة`` → ``ه``).
    5. Lowercase ASCII characters and replace non-word separators (e.g. hyphens, slashes)
       with single spaces so multi-token phrases match cleanly.
    """
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.translate(_DIGIT_TRANSLATION)
    s = _DIACRITICS_RE.sub("", s)
    s = _ALEF_VARIANTS_RE.sub("ا", s)
    s = s.replace("ى", "ي").replace("ة", "ه")
    s = s.lower()
    s = s.replace("_", " ")
    s = _NON_TOKEN_CHARS_RE.sub(" ", s)
    return _MULTI_SPACE_RE.sub(" ", s).strip()


def contains_phrase(normalized_text: str, phrase: str) -> bool:
    """Return True if ``phrase`` matches ``normalized_text`` on standalone word boundaries.

    Never matches inside unrelated English substrings (e.g. ``fault`` inside ``asphalt``).
    Allows standard single-letter Arabic proclitics (``و``, ``ف``) or ``ال`` prefix on
    standalone multi-character Arabic phrases so spoken Gulf/MSA conjunctions match cleanly.
    """
    norm_phrase = normalize_arabic(phrase)
    if not normalized_text or not norm_phrase:
        return False

    escaped = re.escape(norm_phrase).replace(r"\ ", r"\s+")
    exact_re = re.compile(rf"(?:^|\s){escaped}(?=\s|$)")
    if exact_re.search(normalized_text):
        return True

    if _ARABIC_CHAR_RE.search(norm_phrase) and len(norm_phrase) >= 4:
        proclitic_re = re.compile(rf"(?:^|\s)(?:[وفب](?:ال)?|ال){escaped}(?=\s|$)")
        if proclitic_re.search(normalized_text):
            return True

    return False


def is_negated_utterance(normalized_text: str) -> bool:
    """Return True when ``normalized_text`` explicitly negates or rejects execution."""
    if not normalized_text:
        return False
    return any(pat.search(normalized_text) for pat in _NEGATION_PATTERNS)


def normalize_prompt_for_matching(prompt: str) -> str:
    """Public alias combining NFKC + Arabic normalization + whitespace folding."""
    return normalize_arabic(prompt)
