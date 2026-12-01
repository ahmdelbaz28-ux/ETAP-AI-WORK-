"""W-12 — Weekly direct-push compensating governance audit report against git history."""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def collect_commits(since_days: int = 7, branch: str = "HEAD") -> list[dict[str, str]]:
    """Collect first-parent commits from git log without leaking any credentials."""
    cmd = [
        "git",
        "log",
        branch,
        "--first-parent",
        f"--since={since_days} days ago",
        "--pretty=format:%H%x1f%P%x1f%ai%x1f%an%x1f%s",
    ]
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"git log failed ({res.returncode}): {res.stderr.strip()}")
    rows: list[dict[str, str]] = []
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\x1f", 4)
        if len(parts) < 5:
            continue
        sha, parents, authored_at, author, subject = parts
        is_pr_merge = len(parents.split()) > 1 or subject.startswith("Merge pull request #")
        rows.append(
            {
                "sha": sha[:12],
                "authored_at": authored_at,
                "author": author,
                "subject": subject,
                "kind": "pr_merge" if is_pr_merge else "direct_commit",
            }
        )
    return rows


def render_markdown(commits: list[dict[str, str]], since_days: int, branch: str) -> str:
    """Render deterministic Markdown compliance report for SECURITY_DECISIONS.md."""
    direct = [c for c in commits if c["kind"] == "direct_commit"]
    merges = [c for c in commits if c["kind"] == "pr_merge"]
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# Weekly Direct-Push Governance Audit Report",
        "",
        f"- **Generated:** {generated}",
        f"- **Branch / Ref:** `{branch}` (first-parent)",
        f"- **Window:** Last {since_days} days",
        f"- **Total Commits:** {len(commits)}",
        f"- **PR Merges:** {len(merges)}",
        f"- **Direct Pushes / Single-Parent Commits:** {len(direct)}",
        "",
        "## Direct Commit Inventory",
        "",
        "| SHA | Timestamp | Author | Subject |",
        "|-----|-----------|--------|---------|",
    ]
    for item in direct:
        subj = item["subject"].replace("|", "\\|")
        lines.append(f"| `{item['sha']}` | {item['authored_at']} | {item['author']} | {subj} |")
    if not direct:
        lines.append("| — | — | — | None in window |")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate weekly direct-push governance audit report.")
    parser.add_argument("--days", type=int, default=7, help="Lookback window in days (default: 7)")
    parser.add_argument("--branch", default="HEAD", help="Git ref to inspect (default: HEAD)")
    parser.add_argument("--output", type=Path, default=None, help="Optional Markdown file output path")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any direct single-parent commits appear in the window.",
    )
    args = parser.parse_args(argv)

    commits = collect_commits(since_days=args.days, branch=args.branch)
    report = render_markdown(commits, since_days=args.days, branch=args.branch)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report)

    if args.strict and any(c["kind"] == "direct_commit" for c in commits):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
