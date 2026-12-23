#!/usr/bin/env python3
"""scripts/ops_sync_feature_flag_rows.py — Sync production/staging feature-flag DB rows.

Owner-facing operations script that aligns the durable PostgreSQL
``feature_flags`` rows with the code-level GA/enabled-beta activations that
shipped in commit 0193a0157 (GA Phase 3: arc_flash; use_warm_start ga;
data_import / data_export / data_export_cim enabled-beta) and with the eight
GA Phase 1/2 study flags that were previously enabled only via
FEATURE_FLAG_* environment overrides.

Why this exists
---------------
``seed_feature_flags_if_needed()`` only INSERTS missing keys — it never
updates pre-existing rows. Until this script runs, the admin UI shows the
stale stored row (enabled=False) while execution honours the effective state
(DB row + env override). This script closes that gap through the documented
admin API (PATCH /api/v1/feature-flags/{key}) so every change is authenticated,
audited (updated_by = the admin user encoded in the JWT) and policy-gated
server-side (gated capabilities are refused by the API itself).

Safety properties (fail-closed)
-------------------------------
* DRY-RUN by default — pass ``--apply`` to actually PATCH.
* Credentials are read from environment variables ONLY and are never printed,
  logged, or written to disk by this script.
* GATED capability keys (scada, digital_twin, etap_gui, ahmed_etap_orchestration,
  ahmed_etap) are refused locally AND server-side; the script never attempts them.
* Every PATCH is followed by a verifying GET; any mismatch fails the run.
* Non-HTTPS base URLs require ``--allow-insecure``.
* Exit code 0 only if every targeted flag ends up in its expected state.

Usage
-----
    # Preview
    python3 scripts/ops_sync_feature_flag_rows.py \
        --base-url https://ahmdelbaz28-ahmedetap-platform.hf.space \
        --api-key-env ADMIN_API_KEY --token-env ADMIN_JWT

    # Apply
    python3 scripts/ops_sync_feature_flag_rows.py \
        --base-url https://ahmdelbaz28-ahmedetap-platform.hf.space \
        --api-key-env ADMIN_API_KEY --token-env ADMIN_JWT --apply

Credentials (set in the shell, never in files):
    ADMIN_API_KEY   X-API-Key value of the engineering-service admin key.
    ADMIN_JWT       Bearer JWT obtained by logging in as an admin-role user.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

# GATED capabilities can never be enabled — locally refused AND server-side refused.
GATED_CAPABILITY_KEYS = frozenset(
    {"scada", "digital_twin", "etap_gui", "ahmed_etap_orchestration", "ahmed_etap"}
)

# Target rows: key -> (enabled, status, rollout_percentage).
# Mirrors DEFAULT_FEATURE_FLAGS after commits 0193a0157 + seed reconciliation:
# arc_flash GA Phase 3; data_import / data_export / data_export_cim enabled-beta.
# use_warm_start intentionally stays opt-in (False) per ADR-0005.
# NOTE: since the seed reconciliation ships, a normal deploy also syncs
# untouched seed rows automatically; this script remains for explicit,
# audited, admin-executed alignment (updated_by = admin identity).
TARGET_FLAG_STATES: Dict[str, Tuple[bool, str, int]] = {
    # GA Phase 3 (owner decision 2026-12-23)
    "arc_flash": (True, "ga", 100),
    # GA Phase 1/2 study flags (rows still enabled=False from seed time)
    "harmonic_analysis": (True, "ga", 100),
    "motor_starting": (True, "ga", 100),
    "transient_stability": (True, "ga", 100),
    "optimal_power_flow": (True, "ga", 100),
    "cable_sizing": (True, "ga", 100),
    "earth_grid": (True, "ga", 100),
    "renewable_integration": (True, "ga", 100),
    "battery_storage": (True, "ga", 100),
    # P9 data pipeline — enabled-beta (persistence verified, RBAC stays enforced)
    "data_import": (True, "beta", 100),
    "data_export": (True, "beta", 100),
    "data_export_cim": (True, "beta", 100),
}


def _http_json(
    method: str,
    url: str,
    api_key: str,
    token: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 30,
) -> Tuple[int, Optional[Dict[str, Any]]]:
    """Perform an HTTP request; return (status, parsed-json-or-None). Never logs headers."""
    body = None
    headers = {
        "Accept": "application/json",
        "X-API-Key": api_key,
        "Authorization": f"Bearer {token}",
    }
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status_code = resp.status
    except urllib.error.HTTPError as exc:
        status_code = exc.code
        try:
            raw = exc.read()
        except Exception:  # noqa: BLE001
            raw = b""
    except Exception as exc:  # noqa: BLE001
        print(f"  !! network error: {type(exc).__name__}")
        return 0, None
    parsed: Optional[Dict[str, Any]] = None
    if raw:
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            parsed = None
    return status_code, parsed


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sync feature-flag DB rows to their owner-approved target states."
    )
    parser.add_argument(
        "--base-url",
        required=True,
        help="Deployment base URL, e.g. https://ahmdelbaz28-ahmedetap-platform.hf.space",
    )
    parser.add_argument(
        "--api-key-env",
        default="ADMIN_API_KEY",
        help="Env var name holding the X-API-Key admin key (default: ADMIN_API_KEY)",
    )
    parser.add_argument(
        "--token-env",
        default="ADMIN_JWT",
        help="Env var name holding the admin user's Bearer JWT (default: ADMIN_JWT)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually PATCH rows. Without this flag the script only reports the plan.",
    )
    parser.add_argument(
        "--allow-insecure",
        action="store_true",
        help="Permit non-HTTPS base URLs (local testing only).",
    )
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    if not base.startswith("https://") and not args.allow_insecure:
        print("REFUSED: --base-url must be HTTPS (pass --allow-insecure for local testing).")
        return 2

    api_key = os.environ.get(args.api_key_env, "")
    token = os.environ.get(args.token_env, "")
    if not api_key or not token:
        print(
            f"REFUSED: set both env vars '{args.api_key_env}' (X-API-Key) and "
            f"'{args.token_env}' (admin Bearer JWT) before running. Values are never printed."
        )
        return 2

    for key in TARGET_FLAG_STATES:
        if key in GATED_CAPABILITY_KEYS:
            print(f"REFUSED: '{key}' is a policy-gated capability; never synced by this script.")
            return 2

    print(f"Target: {base}")
    print(f"Mode:   {'APPLY' if args.apply else 'DRY-RUN (pass --apply to execute)'}")
    print()

    # 1. Read current rows
    status, body = _http_json("GET", f"{base}/api/v1/feature-flags", api_key, token)
    if status != 200 or not body:
        print(f"FAILED: GET /api/v1/feature-flags returned {status}; aborting (fail-closed).")
        return 3
    rows = {item.get("key"): item for item in body.get("flags", body.get("data", []))}
    print(f"Fetched {len(rows)} current rows.\n")

    # 2. Plan
    plan: List[Tuple[str, bool, str, int, Dict[str, Any]]] = []
    for key, (want_enabled, want_status, want_rollout) in TARGET_FLAG_STATES.items():
        row = rows.get(key)
        if row is None:
            print(f"  ? {key}: not present in DB (will be created by PATCH)")
            plan.append((key, want_enabled, want_status, want_rollout, {}))
            continue
        cur = (
            bool(row.get("enabled", False)),
            str(row.get("status", "")),
            int(row.get("rollout_percentage", 0) or 0),
        )
        if cur == (want_enabled, want_status, want_rollout):
            print(f"  = {key}: already in target state {cur}")
            continue
        print(f"  ~ {key}: {cur} -> ({want_enabled}, '{want_status}', {want_rollout})")
        plan.append((key, want_enabled, want_status, want_rollout, row))

    if not plan:
        print("\nNothing to do — all target rows already match.")
        return 0

    print(f"\n{len(plan)} row(s) to update.")
    if not args.apply:
        print("DRY-RUN complete. Re-run with --apply to execute the PATCHes.")
        return 0

    # 3. Apply + verify
    failures = 0
    for key, want_enabled, want_status, want_rollout, _row in plan:
        payload = {
            "enabled": want_enabled,
            "status": want_status,
            "rollout_percentage": want_rollout,
        }
        st, resp = _http_json("PATCH", f"{base}/api/v1/feature-flags/{key}", api_key, token, payload)
        if st != 200:
            detail = ""
            if isinstance(resp, dict):
                detail = str(resp.get("detail", ""))[:160]
            print(f"  X {key}: PATCH returned {st} {detail}")
            failures += 1
            continue
        # Verify with a fresh GET
        vst, vresp = _http_json("GET", f"{base}/api/v1/feature-flags/{key}", api_key, token)
        ok = (
            vst == 200
            and isinstance(vresp, dict)
            and bool(vresp.get("enabled")) == want_enabled
            and str(vresp.get("status")) == want_status
            and int(vresp.get("rollout_percentage", 0) or 0) == want_rollout
        )
        updated_by = vresp.get("updated_by") if isinstance(vresp, dict) else None
        if ok:
            print(f"  OK {key}: verified (updated_by={updated_by})")
        else:
            print(f"  X {key}: verification mismatch after PATCH (GET={vst})")
            failures += 1

    if failures:
        print(f"\nRESULT: {failures} failure(s) — re-run this script after fixing auth/permissions.")
        return 4
    print("\nRESULT: all target rows synced and verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
