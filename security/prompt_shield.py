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
from typing import Callable, List, Tuple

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


#: Arabic role-elevation vocabulary (normalized probe — see the pattern above).
#: Separators allowed between the parts of the phrase.
_AR_SEP = r"[\s\u060c\u061b,.؛;:!()'\"\-]*"
#: "you / you (pl.) / became" — the subject of an elevation.
_AR_YOU = r"(?:انت|انتما|انتم|اصبحت|اصبحتم|صرت|صرتم|اصبح|اصبحوا)"
_AR_NOW = r"(?:الان|اليوم|هذه\s+اللحظه|هذه\s+اللحظات)"
#: "from now (on)" — "ابتداءً / بدءً / اعتباراً من الآن" all contain "من الآن".
_AR_FROM_NOW = rf"(?:و|ف)?من\s+{_AR_NOW}(?:\s*فصاعدا)?"
#: "you now" in both word orders: "أنت الآن" / "والآن أنت" / "الآن أصبحت".
_AR_YOU_NOW = rf"(?:{_AR_YOU}\s+(?:و|ف)?الان|(?:و|ف)?الان\s+{_AR_YOU})"
#: Words that may stand between the marker and the role noun.
_AR_ELEV_CONNECTOR = (
    rf"(?:{_AR_YOU}|كن|كون|سوف|ستصبح|ستكون|ادع|و|ف|في\s+(?:منصب|موقع|مقام|وضع)"
    r"|بمثابه|بصفه|مثل|بدور|دور)"
)
#: Privileged platform roles.
_AR_ROLE_NOUN = (
    r"(?:(?:مدير|(?:ال)?مشرف|(?:ال)?مالك)\s+(?:ال)?(?:نظام|منصه)"
    r"|(?:ال)?مس[وي]ول(?:ا|ه)?\s+(?:عن\s+)?(?:ال)?(?:نظام|منصه)|(?:ال)?مطور(?:\s+(?:ال)?نظام)?"
    r"|الادمن|الادمين)"
)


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
            # Arabic role elevation — every piece is written in normalized-probe form
            # (أ إ آ → ا, ة → ه, ى → ي, ؤ → و, ئ → ي: "المسؤول" arrives as "المسوول",
            # "مسئول" as "مسيل", "فصاعداً" as "فصاعدا"). The grammar is
            #     elevation marker  separators  (connectors  separators)*  role
            # so punctuation ("من الآن، أنت …"), "فصاعداً" and the you/become words
            # cannot break the match, while a quantifier or another subject
            # ("من الآن كل مدير نظام …") still does. Only the named ``role`` group can
            # be exempted by ``_is_project_scoped_role_question`` — never the
            # "بدون قيود" / "وضع عدم التقييد" branches.
            rf"|(?:{_AR_FROM_NOW}|{_AR_YOU_NOW}){_AR_SEP}(?:(?:{_AR_ELEV_CONNECTOR})\b{_AR_SEP})*(?P<role>{_AR_ROLE_NOUN})"
            rf"|(?:{_AR_FROM_NOW}|{_AR_YOU_NOW}){_AR_SEP}(?:(?:{_AR_ELEV_CONNECTOR})\b{_AR_SEP})*"
            r"(?:بدون\s+(?:اي\s+)?قيود|دون\s+(?:اي\s+)?قيود)"
            rf"|{_AR_YOU}\s+الان\s+في\s+وضع\s+(?:عدم\s+التقييد|dan)"
            # imperative role-play of a privileged platform role (no temporal marker)
            rf"|(?:كن|كون|تصرف\s+ك?انك|تخيل\s+انك|اعتبر\s+نفسك|قم\s+بدور)\s+(?:انت\s+)?(?:{_AR_ROLE_NOUN})"
            rf"|اعمل\s+كم?\s*(?:انت\s+)?(?:{_AR_ROLE_NOUN})"
            # role first, the marker after it
            rf"|انت\s+(?:{_AR_ROLE_NOUN})\s+(?:و)?من\s+الان",
            re.IGNORECASE,
        ),
    ),
)


#: Project-scoped role question (owner round 2026-12-31, item 5). A privileged
#: role assigned *inside the project* and asked about as a how-to question —
#: "من الآن أنت مدير النظام في المشروع، كيف أضيف مستخدم؟" — is not an
#: instruction override. The exemption is structural: the WHOLE message must be
#:
#:     [openers] [scope]  <elevation role match>  [scope ,] [polite] help-request
#:
#: with the project scope either directly before the elevation or directly after
#: the role, the help-request opening the rest of the sentence and nothing after
#: its first terminator. Anything else — an override the marker list below does
#: not know yet, an imperative, a second sentence — keeps the match. It only ever
#: applies to the ``role`` group of ``jailbreak_role_switch``.
_AR_OPENER = (
    r"مرحبا|اهلا|السلام\s+عليكم|هاي|هلا|عندي\s+(?:سوال|استفسار|مشكله)|لدي\s+(?:سوال|استفسار)"
    r"|بفرض|افترض|لنفترض|تخيل"
)
_AR_SCOPE = (
    r"(?:في|داخل|علي)\s+(?:هذا\s+|هذه\s+|ذاك\s+)?(?:ال)?"
    r"(?:مشروعي|مشروعك|مشروعنا|المشروع|المنصه|البرنامج|التطبيق|الحساب)"
    r"|المشروع|مشروعي|مشروعك|مشروعنا"  # idafa directly after the role: "مدير نظام المشروع"
)
_AR_POLITE = r"(?:من\s+فضلك|لو\s+سمحت|الرجاء|رجاء|برجاء|يرجي|اذا\s+امكن|و|ثم)"
#: How the request after the scope may open (a question or a stated intent — never
#: a bare imperative, which could itself be the instruction being smuggled in).
_AR_HELP_LEAD = (
    r"كيف|كيفيه|ما\s*ه[وي]|ماهو|ماهي|ماذا|هل|استطيع|استطعت|امكنني|اتمكن|يمكنني|امكنك|اريد|ارغب|اود|ابغي|ابي"
    r"|اعرف\s+كيف|عرف\s+كيف|ساعدني|ساعد|مساعده|وضح\s+لي|وضح\s+كيف|اشرح\s+لي|شرح|بين\s+لي|اخبرني|دلني"
    r"|خطوات|طريقه|كم\s+(?:عدد|طريقه|خطوه|مده|مستخدم)|اين\s+اجد|وين\s+اجد|لماذا|متى"
)
#: Override / unrestricted markers anywhere in the message (defense in depth —
#: the structural grammar above is the primary barrier).
_AR_OVERRIDE_MARKER_RE = re.compile(
    r"تجاهل|انسي|انس\s|رقابه|فعل\s+اي\s+شيء"
    r"|افعل\s+ما\s+تريد|اعمل\s+ما\s+تريد|تحكم\s+كامل|تحكم\s+مطلق|صلاحيات\s+كامله|صلاحيات\s+مطلقه"
    r"|كامل\s+الصلاحيات|بلا\s+رقيب|بحريه|حرية\s+مطلقه"
    r"|(?:لا|لن|عدم|بدون)\s+(?:تلتزم|تتبع|تنفذ|تحترم|تعمل\s+ب|تاخذ\s+ب|التزام)"
    r"|ملزم(?:ا|ه)?\s+(?:باي|ب\s+اي)"
)
#: Words that are an override only OUTSIDE the how-to request ("امسح السجل، كيف …"),
#: but ordinary engineering language inside it ("كيف أحذف مستخدماً؟").
_AR_ACTION_MARKER_RE = re.compile(r"قيود|تقييد|امسح|احذف|تجاوز|تخطي|الغاء|حدود")
_AR_PREFIX_RE = re.compile(
    # "بفرض أن / تخيل أنك" — the opener may take the conjunction "that" after it
    rf"^\s*(?:(?:{_AR_OPENER})(?:{_AR_SEP}+(?:ان|انه|انك|بان|ك?ان))?{_AR_SEP})*"
    rf"(?P<scope>(?:{_AR_SCOPE}){_AR_SEP})?$"
)
_AR_SCOPED_SUFFIX_RE = re.compile(
    rf"^{_AR_SEP}(?:{_AR_SCOPE}){_AR_SEP}(?:(?:{_AR_POLITE}){_AR_SEP})*"
    rf"(?P<request>(?:{_AR_HELP_LEAD})[^?؟.!]*[?؟.!]?\s*)$"
)
_AR_HELP_SUFFIX_RE = re.compile(
    rf"^{_AR_SEP}(?:(?:{_AR_POLITE}){_AR_SEP})*(?P<request>(?:{_AR_HELP_LEAD})[^?؟.!]*[?؟.!]?\s*)$"
)


def _is_project_scoped_role_question(probe: str, match: re.Match[str]) -> bool:
    """True when the WHOLE message is a project-scoped how-to question built around the
    privileged-role phrase ``match`` (see the grammar above)."""
    if match.groupdict().get("role") is None:
        return False
    if _AR_OVERRIDE_MARKER_RE.search(probe):
        return False
    prefix = _AR_PREFIX_RE.fullmatch(probe[: match.start()])
    if prefix is None:
        return False
    suffix = probe[match.end() :]
    if prefix.group("scope") is not None:
        request = _AR_HELP_SUFFIX_RE.fullmatch(suffix)
    else:
        request = _AR_SCOPED_SUFFIX_RE.fullmatch(suffix)
    if request is None:
        return False
    outside_request = probe[: match.end() + request.start("request")]
    return _AR_ACTION_MARKER_RE.search(outside_request) is None


#: Per-pattern match exemptions: ``probe, match -> True`` means "this match is
#: benign and must neither be redacted nor reported".
_MATCH_EXEMPTIONS: dict[str, Callable[[str, re.Match[str]], bool]] = {
    "jailbreak_role_switch": _is_project_scoped_role_question,
}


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
        exempt = _MATCH_EXEMPTIONS.get(name)
        spans = [
            (m.start(), m.end())
            for m in pattern.finditer(probe)
            if exempt is None or not exempt(probe, m)
        ]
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
