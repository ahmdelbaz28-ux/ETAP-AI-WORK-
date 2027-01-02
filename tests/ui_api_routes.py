"""tests/ui_api_routes.py — every API route the UI source calls, with the HTTP verb where it
is visible, normalised (``{x}`` for path variables and ids, query strings dropped).

Used by tests/test_abac_ui_routes_classified.py so a route the UI calls can never be left
without an explicit permission rule (owner decision 2027-01-02, item 2).
"""

from __future__ import annotations

import re
from pathlib import Path

UI_SRC = Path(__file__).resolve().parent.parent / "ui" / "src"
_LITERAL = re.compile(r"[\"'`]((?:\$\{[^}]*\})?/api/v1[^\"'`\s]*)[\"'`]")
_METHOD = re.compile(r"method:\s*[\"'](GET|POST|PUT|PATCH|DELETE)[\"']", re.I)
_HELPER = re.compile(r"\b(useGet|usePost|usePut|usePatch|useDelete|api\.get|api\.post|api\.put|api\.patch|api\.delete|\.get|\.post|\.put|\.patch|\.delete)\s*\(?", re.I)
_HELPER_VERB = {
    "useget": "GET", "usepost": "POST", "useput": "PUT", "usepatch": "PATCH", "usedelete": "DELETE",
    "api.get": "GET", "api.post": "POST", "api.put": "PUT", "api.patch": "PATCH", "api.delete": "DELETE",
    ".get": "GET", ".post": "POST", ".put": "PUT", ".patch": "PATCH", ".delete": "DELETE",
}


def normalise(raw: str) -> str:
    path = re.sub(r"\$\{[^}]*\}", "{x}", raw)
    path = re.sub(r"^\{x\}", "", path)  # `${API_BASE_URL}/api/v1/...`
    path = path.split("?", 1)[0]
    path = re.sub(r"/\d+(?=/|$)", "/{x}", path)
    return path.rstrip("/").lower()


def ui_api_routes() -> dict[str, set[str]]:
    """``{normalised path: {verb, ...}}`` over ui/src (tests excluded). ``{"?"}`` means the
    verb is not visible at the call site and every verb is checked."""
    routes: dict[str, set[str]] = {}
    for file in sorted(UI_SRC.rglob("*.ts*")):
        if "__tests__" in file.parts or ".test." in file.name or "node_modules" in file.parts:
            continue
        text = file.read_text(encoding="utf-8", errors="replace")
        for match in _LITERAL.finditer(text):
            path = normalise(match.group(1))
            if not path.startswith("/api/v1") or "..." in path:
                continue
            back = text[max(0, match.start() - 300) : match.start()]
            forward = text[match.end() : match.end() + 250]
            verbs: set[str] = set()
            # fetch(url, { method: "POST" }) — the verb may follow the URL inside the same call
            ahead = _METHOD.search(forward)
            if ahead:
                verbs.add(ahead.group(1).upper())
            else:
                methods = _METHOD.findall(back)
                if methods:
                    verbs.add(methods[-1].upper())
                else:
                    helpers = _HELPER.findall(back)
                    if helpers:
                        verb = _HELPER_VERB.get(helpers[-1].lower().replace(" ", ""))
                        if verb:
                            verbs.add(verb)
            routes.setdefault(path, set()).add(next(iter(verbs)) if verbs else "?")
    return routes
