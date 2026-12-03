"""Shared log-value sanitization helper to prevent CRLF/control-char log injection."""

from __future__ import annotations

import re

_CONTROL_CHAR_RE = re.compile(r"[\r\n\t\x00-\x1f\x7f]")


def sanitize_for_log(value: object, max_len: int = 200) -> str:
    """Return a single-line control-character-safe representation for logging."""
    if value is None:
        return "None"
    cleaned = str(value).replace("\r", "_").replace("\n", "_")
    cleaned = _CONTROL_CHAR_RE.sub("_", cleaned)
    if len(cleaned) > max_len:
        return cleaned[:max_len] + "...[truncated]"
    return cleaned
