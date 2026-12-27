#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# render_alertmanager.sh — expand ${VAR:default} placeholders in the
# Alertmanager template (deploy/observability/alertmanager.yml).
#
# WHY (finding F-41f97d787d, audit 2026-12): Alertmanager's config loader has
# no environment expansion. The template in this directory uses
# `${VAR:default}` placeholders, which Alertmanager cannot parse — loading the
# raw file aborts startup and the alerting pipeline never comes up. Run this
# script at deploy time and feed the OUTPUT to Alertmanager:
#
#   bash deploy/observability/render_alertmanager.sh > /etc/alertmanager/alertmanager.yml
#   amtool check-config /etc/alertmanager/alertmanager.yml   # optional extra check
#
# Behavior:
#   * ${VAR:default}  → $VAR if set and non-empty, else `default`
#   * ${VAR}          → $VAR if set and non-empty, else "" (empty)
#   * Fails (exit 1) if any `${` placeholder remains in the output or if the
#     rendered YAML cannot be parsed (checked with PyYAML when available).
#   * Skips `${...}` sequences inside Go template strings is NOT needed here:
#     Alertmanager templates use {{ }} which this renderer never touches.
#
# Usage:
#   render_alertmanager.sh [OUTPUT_PATH]     # default: stdout
#
# Environment: SMTP_SMARTHOST, SMTP_FROM, SMTP_USER, SMTP_PASSWORD,
#   PAGERDUTY_WEBHOOK_URL, PAGERDUTY_CRITICAL_WEBHOOK_URL, SLACK_WEBHOOK_URL
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${SCRIPT_DIR}/alertmanager.yml"
OUT="${1:-}"

if [ ! -f "$SRC" ]; then
    echo "ERROR: template not found: $SRC" >&2
    exit 1
fi

if [ -n "$OUT" ]; then
    exec > "$OUT"
fi

RENDERED="$(python3 - "$SRC" <<'PYEOF'
import os
import re
import sys

pattern = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([^}]*))?\}")

def replace(match: "re.Match[str]") -> str:
    name, default = match.group(1), match.group(2)
    value = os.environ.get(name, "")
    # POSIX ${VAR:-default} semantics: an empty value also falls back.
    return value if value else (default or "")

rendered = pattern.sub(replace, open(sys.argv[1]).read())

# Leftover check: ignore YAML comment lines — comments never reach
# Alertmanager's parser, and the template header documents the `${...}`
# syntax literally.
code_lines = [line for line in rendered.splitlines() if not line.lstrip().startswith("#")]
leftover = re.search(r"\$\{[^}]*\}", "\n".join(code_lines))
if leftover:
    print(f"ERROR: unsubstituted placeholder remains: {leftover.group(0)}", file=sys.stderr)
    sys.exit(1)

try:
    import yaml  # noqa: F401 — parse-check only

    yaml.safe_load(rendered)
except ImportError:
    print("WARNING: PyYAML not available — skipped parse check", file=sys.stderr)
except Exception as exc:  # noqa: BLE001
    print(f"ERROR: rendered config is not valid YAML: {exc}", file=sys.stderr)
    sys.exit(1)

print(rendered, end="")
PYEOF
)"

printf '%s\n' "$RENDERED"

# Optional: native Alertmanager validation when amtool is on PATH.
if command -v amtool >/dev/null 2>&1; then
    TMP_CHECK="$(mktemp /tmp/alertmanager.rendered.XXXXXX.yml)"
    printf '%s\n' "$RENDERED" > "$TMP_CHECK"
    if amtool check-config "$TMP_CHECK"; then
        echo "INFO: amtool check-config passed" >&2
    else
        echo "ERROR: amtool check-config FAILED — do not deploy this config" >&2
        rm -f "$TMP_CHECK"
        exit 1
    fi
    rm -f "$TMP_CHECK"
fi
