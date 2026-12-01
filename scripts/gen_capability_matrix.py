"""W-10 — Generate & validate docs/CAPABILITY_TRUTH_MATRIX.md from runtime registries."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from api.feature_flags import DEFAULT_FEATURE_FLAGS, GATED_CAPABILITY_KEYS  # noqa: E402
from api.shared_handlers import get_agents_catalog  # noqa: E402
from engine.capability_registry import get_capability_registry  # noqa: E402

TARGET_DOC = ROOT / "docs" / "CAPABILITY_TRUTH_MATRIX.md"


def _status_value(val: object) -> str:
    return val.value if hasattr(val, "value") else str(val)


def build_capability_matrix_markdown() -> str:
    """Build deterministic Markdown truth matrix directly from CapabilityRegistry & Feature Flags."""
    registry = get_capability_registry()
    caps = sorted(registry.list_capabilities(), key=lambda c: c.capability_id.lower())
    catalog = get_agents_catalog()

    prod_unflagged = [
        c
        for c in caps
        if _status_value(c.lifecycle_status) == "production" and not c.feature_flag
    ]
    prod_flagged = [
        c
        for c in caps
        if _status_value(c.lifecycle_status) == "production" and c.feature_flag
    ]
    pilot_caps = [
        c
        for c in caps
        if _status_value(c.lifecycle_status) in ("pilot", "experimental")
    ]
    disabled_caps = [
        c for c in caps if _status_value(c.lifecycle_status) == "disabled"
    ]
    internal_caps = [
        c for c in caps if _status_value(c.lifecycle_status) == "internal"
    ]

    lines = [
        "# AhmedETAP Capability Truth Matrix",
        "",
        "> **Auto-generated from authoritative code registries** (`engine/capability_registry.py`, "
        "`api/feature_flags.py`, `api/shared_handlers.py`) via `scripts/gen_capability_matrix.py`.",
        "> Verified against commit state via `tests/test_capability_matrix_sync.py`. Do not hand-edit.",
        "",
        "## Summary Counts",
        "",
        "| Metric | Count |",
        "|--------|-------|",
        f"| Total Registered Capabilities | {len(caps)} |",
        f"| Production (Always-On / Unflagged) | {len(prod_unflagged)} |",
        f"| Production (Feature-Flag Controlled) | {len(prod_flagged)} |",
        f"| Pilot / Experimental | {len(pilot_caps)} |",
        f"| Disabled | {len(disabled_caps)} |",
        f"| Internal Only | {len(internal_caps)} |",
        f"| Hard-Gated Capability Keys (`GATED_CAPABILITY_KEYS`) | {len(GATED_CAPABILITY_KEYS)} |",
        f"| Public `AGENTS` Catalog Entries | {len(catalog)} |",
        "",
        "## Registered Capabilities (`CapabilityRegistry`)",
        "",
        "| Capability ID | Lifecycle | Feature Flag | Default Flag Enabled | Executor Kind | Production Supported | Benchmark Status |",
        "|---------------|-----------|--------------|----------------------|---------------|----------------------|------------------|",
    ]

    for cap in caps:
        flag_name = cap.feature_flag or "—"
        if cap.feature_flag and cap.feature_flag in DEFAULT_FEATURE_FLAGS:
            default_enabled = (
                "`True`"
                if DEFAULT_FEATURE_FLAGS[cap.feature_flag].get("enabled", False)
                else "`False`"
            )
        elif cap.feature_flag:
            default_enabled = "`False` (missing default)"
        else:
            default_enabled = "N/A (always on)"
        gated_note = " *(hard-gated)*" if cap.capability_id in GATED_CAPABILITY_KEYS else ""
        lines.append(
            f"| `{cap.capability_id}` | `{_status_value(cap.lifecycle_status)}`{gated_note} "
            f"| `{flag_name}` | {default_enabled} | `{_status_value(cap.executor_kind)}` "
            f"| `{cap.production_supported}` | `{cap.benchmark_status}` |"
        )

    lines.extend(
        [
            "",
            "## Public `AGENTS` Catalog Status (`api/shared_handlers.py`)",
            "",
            "| Catalog ID | Name | Standard Scope | Default Catalog Status |",
            "|------------|------|----------------|------------------------|",
        ]
    )
    for agent in catalog:
        lines.append(
            f"| `{agent['id']}` | {agent['name']} | {agent.get('standard', '—')} | `{agent['status']}` |"
        )

    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate or check docs/CAPABILITY_TRUTH_MATRIX.md")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail with exit code 1 if docs/CAPABILITY_TRUTH_MATRIX.md is out of date.",
    )
    args = parser.parse_args(argv)

    rendered = build_capability_matrix_markdown()
    if args.check:
        if not TARGET_DOC.exists():
            print(f"[FAIL] {TARGET_DOC} does not exist.")
            return 1
        current = TARGET_DOC.read_text(encoding="utf-8")
        if current != rendered:
            print(f"[FAIL] {TARGET_DOC} is out of sync with runtime registries. Run python scripts/gen_capability_matrix.py.")
            return 1
        print(f"[OK] {TARGET_DOC.relative_to(ROOT)} is up to date.")
        return 0

    TARGET_DOC.parent.mkdir(parents=True, exist_ok=True)
    TARGET_DOC.write_text(rendered, encoding="utf-8")
    print(f"[OK] Wrote {TARGET_DOC.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
