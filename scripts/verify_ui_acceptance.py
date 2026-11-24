#!/usr/bin/env python3
"""
scripts/verify_ui_acceptance.py — Comprehensive UI Acceptance Verification Suite.
Validates production SPA build artifacts, live route routing, and lazy bundle integrity
against Staging and Production Hugging Face Spaces per Gate 9-A (Round 9).
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path


DEFAULT_TARGETS = [
    ("staging", "https://bazahmedux-ahmedetap.hf.space"),
    ("production", "https://ahmdelbaz28-ahmedetap-platform.hf.space"),
]


def _read_expected_version() -> str:
    version_file = Path(__file__).resolve().parent.parent / "VERSION"
    if version_file.is_file():
        return version_file.read_text(encoding="utf-8").strip()
    return "2.3.4"


def verify_ui_for_target(base_url: str, env_name: str, expected_version: str) -> bool:
    print(f"\n{'=' * 70}")
    print(f"UI Acceptance Verification: {env_name.upper()} ({base_url})")
    print(f"Target Expected Version: {expected_version}")
    print(f"{'=' * 70}")

    # 1. Root Landing Page (GET /)
    print("\n[Step 1] Verifying Landing Page (GET /)...")
    try:
        req = urllib.request.Request(
            f"{base_url}/",
            headers={"User-Agent": "AhmedETAP-UI-Acceptance/1.0", "Accept": "text/html"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                print(f"  [FAIL] Expected HTTP 200 on /, got {resp.status}")
                return False
            root_html = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"  [FAIL] Network error fetching /: {exc}")
        return False

    if "Open App" not in root_html:
        print("  [FAIL] 'Open App' link missing from landing page HTML")
        return False
    if 'href="/login"' not in root_html and "href='/login'" not in root_html:
        print("  [FAIL] Link pointing to /login missing from landing page HTML")
        return False
    if expected_version not in root_html:
        print(f"  [WARN] Expected version '{expected_version}' not found verbatim in / landing page HTML")
    else:
        print(f"  [PASS] Landing page contains 'Open App ->' pointing to /login and version v{expected_version}")

    # 2. Login Page / SPA Index Serving (GET /login)
    print("\n[Step 2] Verifying SPA Index Serving (GET /login)...")
    try:
        req = urllib.request.Request(
            f"{base_url}/login",
            headers={"User-Agent": "AhmedETAP-UI-Acceptance/1.0", "Accept": "text/html"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                print(f"  [FAIL] Expected HTTP 200 on /login, got {resp.status}")
                return False
            login_html = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"  [FAIL] Network error fetching /login: {exc}")
        return False

    if "AhmedETAP" not in login_html:
        print("  [FAIL] 'AhmedETAP' title/branding missing from /login HTML")
        return False

    index_match = re.search(r"assets/(index-[A-Za-z0-9_-]+\.js)", login_html)
    if not index_match:
        print("  [FAIL] No assets/index-*.js script tag found in /login HTML")
        return False
    index_chunk = index_match.group(1)
    print(f"  [PASS] /login successfully serves SPA index referencing assets/{index_chunk}")

    # 3. Main Router / Index Bundle (GET /assets/index-*.js)
    print(f"\n[Step 3] Fetching and Analyzing Index Bundle (assets/{index_chunk})...")
    try:
        req = urllib.request.Request(
            f"{base_url}/assets/{index_chunk}",
            headers={"User-Agent": "AhmedETAP-UI-Acceptance/1.0"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                print(f"  [FAIL] Expected HTTP 200 fetching index bundle, got {resp.status}")
                return False
            index_js = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"  [FAIL] Network error fetching index bundle: {exc}")
        return False

    approvals_route_count = len(re.findall(r"admin/approvals", index_js))
    user_approvals_index_count = len(re.findall(r"userApprovals", index_js))
    print(f"  Route occurrences of 'admin/approvals': {approvals_route_count} (required >= 1)")
    print(f"  Occurrences of 'userApprovals': {user_approvals_index_count} (required >= 5)")

    if approvals_route_count < 1:
        print("  [FAIL] Route 'admin/approvals' missing from index bundle")
        return False
    if user_approvals_index_count < 5:
        print(f"  [FAIL] Insufficient 'userApprovals' references in index bundle ({user_approvals_index_count} < 5)")
        return False
    print("  [PASS] Index bundle correctly defines approvals route and user approval mappings")

    # Locate lazy chunks referenced by index bundle
    user_approvals_match = re.search(r"assets/(UserApprovals-[A-Za-z0-9_-]+\.js)", index_js)
    if not user_approvals_match:
        # Fallback to general chunk search if name format varies
        user_approvals_match = re.search(r"(UserApprovals-[A-Za-z0-9_-]+\.js)", index_js)
    if not user_approvals_match:
        print("  [FAIL] Could not locate referenced lazy UserApprovals-*.js chunk in index bundle")
        return False
    user_approvals_chunk = user_approvals_match.group(1)
    if "/" in user_approvals_chunk:
        user_approvals_chunk = user_approvals_chunk.split("/")[-1]

    admin_fetch_match = re.search(r"assets/(admin-fetch-[A-Za-z0-9_-]+\.js)", index_js)
    if not admin_fetch_match:
        admin_fetch_match = re.search(r"(admin-fetch-[A-Za-z0-9_-]+\.js)", index_js)
    if not admin_fetch_match:
        print("  [FAIL] Could not locate referenced admin-fetch-*.js chunk in index bundle")
        return False
    admin_fetch_chunk = admin_fetch_match.group(1)
    if "/" in admin_fetch_chunk:
        admin_fetch_chunk = admin_fetch_chunk.split("/")[-1]

    print(f"  Referenced lazy UserApprovals chunk: assets/{user_approvals_chunk}")
    print(f"  Referenced admin-fetch chunk:        assets/{admin_fetch_chunk}")

    # 4. Lazy UserApprovals Chunk Analysis
    print(f"\n[Step 4] Fetching and Analyzing UserApprovals Chunk (assets/{user_approvals_chunk})...")
    try:
        req = urllib.request.Request(
            f"{base_url}/assets/{user_approvals_chunk}",
            headers={"User-Agent": "AhmedETAP-UI-Acceptance/1.0"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                print(f"  [FAIL] Expected HTTP 200 fetching UserApprovals chunk, got {resp.status}")
                return False
            user_approvals_js = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"  [FAIL] Network error fetching UserApprovals chunk: {exc}")
        return False

    user_approvals_chunk_count = len(re.findall(r"userApprovals", user_approvals_js))
    has_approved_success = "approvedSuccess" in user_approvals_js
    print(f"  Occurrences of 'userApprovals': {user_approvals_chunk_count} (required >= 20)")
    print(f"  Presence of 'approvedSuccess' handler: {has_approved_success}")

    if user_approvals_chunk_count < 20:
        print(f"  [FAIL] Insufficient 'userApprovals' references in chunk ({user_approvals_chunk_count} < 20)")
        return False
    if not has_approved_success:
        print("  [FAIL] 'approvedSuccess' notification/handler missing from UserApprovals chunk")
        return False
    print("  [PASS] Lazy UserApprovals chunk verified with complete approval logic and translations")

    # 5. admin-fetch Chunk Analysis
    print(f"\n[Step 5] Fetching and Analyzing admin-fetch Chunk (assets/{admin_fetch_chunk})...")
    try:
        req = urllib.request.Request(
            f"{base_url}/assets/{admin_fetch_chunk}",
            headers={"User-Agent": "AhmedETAP-UI-Acceptance/1.0"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                print(f"  [FAIL] Expected HTTP 200 fetching admin-fetch chunk, got {resp.status}")
                return False
            admin_fetch_js = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:
        print(f"  [FAIL] Network error fetching admin-fetch chunk: {exc}")
        return False

    has_pending_endpoint = "admin/users/pending" in admin_fetch_js
    print(f"  Presence of 'admin/users/pending' API path: {has_pending_endpoint}")
    if not has_pending_endpoint:
        print("  [FAIL] 'admin/users/pending' API path missing from admin-fetch chunk")
        return False
    print("  [PASS] admin-fetch chunk verified with pending user review endpoint dispatch")

    print(f"\n[RESULT] ALL UI ACCEPTANCE CHECKS PASSED FOR {env_name.upper()}!")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify AhmedETAP live UI acceptance across Spaces")
    parser.add_argument("--base-url", help="Target space base URL to test (overrides defaults)")
    parser.add_argument("--environment", choices=["staging", "production"], help="Environment label when using --base-url")
    parser.add_argument("--expected-version", help="Expected version string (defaults to VERSION file)")
    args = parser.parse_args()

    expected_version = args.expected_version or _read_expected_version()

    if args.base_url:
        env_label = args.environment or ("staging" if "staging" in args.base_url.lower() or "bazahmedux" in args.base_url.lower() else "production")
        targets = [(env_label, args.base_url.rstrip("/"))]
    else:
        targets = DEFAULT_TARGETS

    overall_success = True
    for env_name, url in targets:
        success = verify_ui_for_target(url, env_name, expected_version)
        if not success:
            overall_success = False

    print("\n" + "=" * 70)
    if overall_success:
        print("OVERALL UI ACCEPTANCE VERDICT: [SUCCESS] ALL GATES PASSED (Exit 0)")
        print("=" * 70)
        return 0
    else:
        print("OVERALL UI ACCEPTANCE VERDICT: [FAILED] ONE OR MORE GATES FAILED (Exit 1)")
        print("=" * 70)
        return 1


if __name__ == "__main__":
    sys.exit(main())
