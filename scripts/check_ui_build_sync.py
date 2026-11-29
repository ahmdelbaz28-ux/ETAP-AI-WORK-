"""Verify UI production build synchronization across ui/dist, ui-dist/, and UI_BUILD_FINGERPRINT (U-02)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.deploy_to_hf_space import compute_ui_fingerprint  # noqa: E402


def check_ui_build_sync(
    repo_root: Path = ROOT,
    *,
    require_dist: bool = False,
) -> tuple[bool, dict[str, object]]:
    """Compare UI_BUILD_FINGERPRINT, ui-dist/, and (if present) ui/dist/ deterministically."""
    ui_dist_dir = repo_root / "ui-dist"
    dist_dir = repo_root / "ui" / "dist"
    fp_file = repo_root / "UI_BUILD_FINGERPRINT"

    if not ui_dist_dir.exists() or not (ui_dist_dir / "index.html").exists():
        return False, {"error": "ui-dist/index.html missing"}

    computed_ui_dist = compute_ui_fingerprint(ui_dist_dir)
    recorded_fp = fp_file.read_text(encoding="utf-8").strip() if fp_file.exists() else ""

    source_dist_fp: str | None = None
    source_dist_matches = True
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        source_dist_fp = compute_ui_fingerprint(dist_dir)
        source_dist_matches = source_dist_fp == computed_ui_dist
    elif require_dist:
        return False, {
            "error": "ui/dist missing while --require-dist was set",
            "computed_ui_dist": computed_ui_dist,
            "recorded_fingerprint": recorded_fp,
        }

    fingerprint_matches = bool(recorded_fp) and recorded_fp == computed_ui_dist
    in_sync = fingerprint_matches and source_dist_matches
    return in_sync, {
        "in_sync": in_sync,
        "computed_ui_dist": computed_ui_dist,
        "recorded_fingerprint": recorded_fp,
        "fingerprint_matches": fingerprint_matches,
        "source_dist_fp": source_dist_fp,
        "source_dist_matches": source_dist_matches,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Check UI build parity (U-02).")
    parser.add_argument(
        "--require-dist",
        action="store_true",
        help="Fail if ui/dist has not been built locally.",
    )
    args = parser.parse_args()

    ok, info = check_ui_build_sync(require_dist=args.require_dist)
    for key, value in info.items():
        print(f"{key}: {value}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
