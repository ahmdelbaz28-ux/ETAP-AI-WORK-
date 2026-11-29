#!/usr/bin/env python3
"""Deterministic generator for docs/api/ENDPOINT_MATRIX.md (Stage 0 / Stage 3).

Inspects the mounted FastAPI routes on ``api.routes.app`` AND scans raw
route decorators under ``api/`` (matching the §م-3 inventory convention),
then checks usage across both ``ui-dist/assets/*.js`` and ``ui/src/**``
(excluding test files).

Running this script repeatedly on an unchanged repository produces
byte-identical output.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Ensure test-safe env defaults when importing api.routes purely for introspection
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("ENGINEERING_SERVICE_AUTH_DISABLED", "true")
os.environ.setdefault("ENGINEERING_SERVICE_RATE_LIMIT_DISABLED", "true")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./data/test_etap.db")
os.environ.setdefault("JWT_SECRET_KEY", "introspection-only-placeholder-key-32ch")

from fastapi.routing import APIRoute, APIWebSocketRoute  # noqa: E402

DECORATOR_RE = re.compile(
    r"@(?:app|router|[a-zA-Z_][a-zA-Z0-9_]*_router)\.(get|post|put|delete|patch|websocket)\(\s*([\"'])(.*?)\2",
    re.DOTALL,
)
PARAM_RE = re.compile(r"\{[^}]+\}")

PRIORITY_CONNECT_PATHS = {
    "/api/v1/auth/me/password",
    "/api/v1/notifications/read-all",
    "/api/v1/studies/run-async",
    "/api/v1/studies/task_status/{task_id}",
    "/api/v1/security/audit-logs/export/csv",
    "/api/v1/cad-bim/export/sld-dxf",
}

OPS_INTERNAL_PREFIXES = (
    "/health",
    "/ready",
    "/metrics",
    "/prometheus",
    "/version",
    "/openapi.json",
    "/docs",
    "/redoc",
    "/api/v1/openapi.json",
    "/api/v1/docs",
    "/api/v1/redoc",
    "/api/v1/email/webhooks",
    "/api/v1/benchmark",
    "/api/cron",
)

OPS_INTERNAL_EXACT = {
    "/",
    "/readyz",
    "/healthz",
    "/api/v1/results/cleanup",
}


def _collect_bundle_corpus(paths: Iterable[Path]) -> str:
    parts: list[str] = []
    for p in sorted(paths):
        try:
            parts.append(p.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
    return "\n".join(parts)


def _path_search_variants(path: str) -> list[str]:
    """Generate deterministic literal/prefix substrings to search in UI code/bundles."""
    variants: list[str] = []
    if path and path != "/":
        variants.append(path)
    stripped = PARAM_RE.sub("", path)
    # Remove trailing empty slashes created by parameter removal, keep non-trivial segments
    segments = [seg for seg in stripped.split("/") if seg]
    if len(segments) >= 2:
        # e.g. /api/v1/studies/task_status/{task_id} -> /studies/task_status/ or /task_status/
        tail2 = "/" + "/".join(segments[-2:])
        if len(tail2) >= 6:
            variants.append(tail2)
    # Also check path with /api/v1 stripped (some frontend helpers or legacy routes use relative tail)
    if path.startswith("/api/v1/"):
        tail = path[len("/api/v1") :]
        tail_no_param = PARAM_RE.sub("", tail).rstrip("/")
        if len(tail_no_param) >= 6 and tail_no_param not in ("/health", "/status"):
            variants.append(tail_no_param)
    # For parameterized routes like /api/v1/projects/{project_id}, match prefix up to '{'
    if "{" in path:
        prefix = path.split("{", 1)[0]
        if len(prefix.rstrip("/")) >= 8:
            variants.append(prefix)
    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for v in variants:
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _matches_corpus(path: str, corpus: str) -> bool:
    if path == "/":
        return True
    if path in {"/docs", "/health", "/info", "/metrics", "/ready", "/readyz", "/healthz"}:
        # Match quoted endpoint paths to avoid hitting English prose/URL substrings
        return (f'"{path}"' in corpus) or (f"'{path}'" in corpus) or (f"`{path}`" in corpus)
    return any(variant in corpus for variant in _path_search_variants(path))


def _classify_route(path: str, in_dist: bool, in_src: bool) -> str:
    if in_dist or in_src:
        return "UI-WIRED"
    if path in OPS_INTERNAL_EXACT or any(path.startswith(pfx) for pfx in OPS_INTERNAL_PREFIXES):
        return "OPS-INTERNAL"
    if path in PRIORITY_CONNECT_PATHS:
        return "UI-MISSING-CONNECT"
    return "AMBIGUOUS-DOCUMENTED"


def count_raw_decorators(api_dir: Path) -> int:
    total = 0
    for py_file in sorted(api_dir.rglob("*.py")):
        text = py_file.read_text(encoding="utf-8", errors="ignore")
        total += len(DECORATOR_RE.findall(text))
    return total


def _flatten_routes(routes: Iterable[object]) -> list[object]:
    """Recursively flatten FastAPI routes including _IncludedRouter entries."""
    flattened: list[object] = []
    for route in routes:
        if hasattr(route, "effective_candidates"):
            candidates = list(route.effective_candidates()) + list(route.effective_low_priority_routes())
            flattened.extend(_flatten_routes(candidates))
        else:
            flattened.append(route)
    return flattened


def generate_matrix(stage_label: str = "أولية (Stage 0)") -> str:
    from api.routes import app  # noqa: E402

    dist_files = list((REPO_ROOT / "ui-dist" / "assets").glob("*.js")) if (REPO_ROOT / "ui-dist" / "assets").exists() else []
    src_files = [
        p
        for p in (REPO_ROOT / "ui" / "src").rglob("*")
        if p.is_file()
        and p.suffix in {".ts", ".tsx", ".js", ".jsx"}
        and "__tests__" not in p.parts
        and not p.name.endswith((".test.ts", ".test.tsx"))
    ]

    dist_corpus = _collect_bundle_corpus(dist_files)
    src_corpus = _collect_bundle_corpus(src_files)

    rows: list[tuple[str, str, str, bool, bool, str]] = []
    seen_keys: set[tuple[str, str]] = set()

    for route in _flatten_routes(app.routes):
        orig = getattr(route, "original_route", route)
        if isinstance(orig, APIWebSocketRoute) or isinstance(route, APIWebSocketRoute):
            methods_str = "WS"
            path = route.path
            endpoint_name = getattr(route.endpoint, "__name__", str(route.endpoint))
        elif isinstance(orig, APIRoute) or (hasattr(route, "methods") and getattr(route, "methods", None)):
            methods = sorted(m for m in (route.methods or set()) if m not in {"HEAD", "OPTIONS"})
            methods_str = ",".join(methods) if methods else "GET"
            path = route.path
            endpoint_name = getattr(route.endpoint, "__name__", str(route.endpoint))
        else:
            continue

        if not path or endpoint_name == "None":
            continue

        key = (path, methods_str)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        in_dist = _matches_corpus(path, dist_corpus)
        in_src = _matches_corpus(path, src_corpus)
        classification = _classify_route(path, in_dist, in_src)
        rows.append((path, methods_str, endpoint_name, in_dist, in_src, classification))

    rows.sort(key=lambda r: (r[0], r[1]))

    raw_decorator_count = count_raw_decorators(REPO_ROOT / "api")
    total_routes = len(rows)
    wired_dist_count = sum(1 for r in rows if r[3])
    wired_src_count = sum(1 for r in rows if r[4])
    wired_any_count = sum(1 for r in rows if r[3] or r[4])
    unwired_count = total_routes - wired_any_count

    counts_by_class: dict[str, int] = {}
    for _, _, _, _, _, cls in rows:
        counts_by_class[cls] = counts_by_class.get(cls, 0) + 1

    lines = [
        f"# ENDPOINT_MATRIX — {stage_label}",
        "",
        "> Generated deterministically by `scripts/generate_endpoint_matrix.py`.",
        "",
        "## Summary Metrics",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Raw route decorators in `api/**` | {raw_decorator_count} |",
        f"| Mounted unique FastAPI `(path, methods)` routes | {total_routes} |",
        f"| Matched in `ui-dist/assets/*.js` | {wired_dist_count} |",
        f"| Matched in `ui/src/**` | {wired_src_count} |",
        f"| Wired in either `ui-dist` or `ui/src` (`UI-WIRED`) | {wired_any_count} |",
        f"| Not matched in UI | {unwired_count} |",
        f"| `UI-MISSING-CONNECT` | {counts_by_class.get('UI-MISSING-CONNECT', 0)} |",
        f"| `OPS-INTERNAL` | {counts_by_class.get('OPS-INTERNAL', 0)} |",
        f"| `AMBIGUOUS-DOCUMENTED` | {counts_by_class.get('AMBIGUOUS-DOCUMENTED', 0)} |",
        "",
        "## Route Matrix",
        "",
        "| Methods | Path | Handler | `ui-dist` | `ui/src` | Classification |",
        "|---|---|---|:---:|:---:|---|",
    ]

    for path, methods_str, handler, in_dist, in_src, cls in rows:
        lines.append(
            f"| `{methods_str}` | `{path}` | `{handler}` | {'yes' if in_dist else 'no'} | {'yes' if in_src else 'no'} | `{cls}` |"
        )

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    stage = sys.argv[1] if len(sys.argv) > 1 else "أولية (Stage 0)"
    out_path = REPO_ROOT / "docs" / "api" / "ENDPOINT_MATRIX.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    content = generate_matrix(stage_label=stage)
    out_path.write_text(content, encoding="utf-8")
    print(f"Wrote {out_path} ({len(content.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
