#!/usr/bin/env python3
"""
scripts/deploy_staging_worker.py — Deploy & Configure Dedicated Staging Cloudflare Worker.

Deploys 'ahmedetap-staging-proxy' to the verified free account subdomain:
    https://ahmedetap-staging-proxy.ahmedetap.workers.dev

Required Corrections (Section 5):
1. Pass WORKER_BUILD_SHA explicitly as a deployment binding derived from git HEAD.
2. Restrict ORIGIN_URL strictly to dedicated Staging HF origin (https://bazahmedux-ahmedetap.hf.space).
3. Forbid production origins (fail-closed).
4. Query /worker-version after deployment and verify:
   - exact worker_build_sha
   - environment=staging
   - configured_origin=https://bazahmedux-ahmedetap.hf.space
   - worker_name=ahmedetap-staging-proxy
5. Verify real WebSocket behavior:
   - Unauthorized origin rejected (HTTP 403 CROSS_ORIGIN_WEBSOCKET_FORBIDDEN)
   - Unauthorized path rejected (HTTP 403 FORBIDDEN_WS_PATH)
   - Real authorized handshake tested and classified accurately (NOT_VERIFIED if upstream inactive)
6. Save structured deployment evidence to docs/worker_staging_deployment_evidence.json.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import httpx

CF_ACCOUNT_ID = "8ea12977423cb0079cf4d227a0195bb1"
CF_SUBDOMAIN = "ahmedetap"
WORKER_NAME = "ahmedetap-staging-proxy"
DEFAULT_STAGING_ORIGIN = "https://bazahmedux-ahmedetap.hf.space"
PROD_DENYLIST = [
    "ahmdelbaz28-ahmedetap-platform.hf.space",
    "ahmdelbaz28/ahmedetap-platform",
    "etap-ai-work.vercel.app",
    "ahmdelbaz28.com",
    "prj_wuchqc3lqdzye0i3ykgwz7ur5e3i",
    "kuqwgxzkscqqftcrcuqe",
]

REPO_ROOT = Path(__file__).resolve().parent.parent


def get_current_git_head() -> str:
    """Retrieve current 40-character git HEAD SHA."""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if re.fullmatch(r"^[0-9a-fA-F]{40}$", out):
            return out
    except Exception:
        pass
    return "UNKNOWN_HEAD_SHA"


def validate_origin_url(origin: str) -> str:
    """Validate that origin is a non-empty, valid HTTPS URL and NOT production."""
    if not origin:
        origin = DEFAULT_STAGING_ORIGIN
    origin = origin.strip().rstrip("/")
    parsed = urlparse(origin)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"Invalid origin URL format (must be HTTPS): '{origin}'")
    for denied in PROD_DENYLIST:
        if denied.lower() in origin.lower():
            raise ValueError(
                f"SECURITY VIOLATION: Staging worker cannot point to production host '{denied}'"
            )
    return origin


def verify_websocket_behavior(public_url: str) -> Dict[str, Any]:
    """Test real WebSocket behavior on the staging worker proxy without guessing."""
    results: Dict[str, Any] = {
        "unauthorized_origin_rejection": False,
        "unauthorized_path_rejection": False,
        "authorized_handshake_status": "NOT_VERIFIED",
        "details": {},
    }

    ws_url = public_url.rstrip("/")

    with httpx.Client(timeout=15) as client:
        # 1. Negative origin test: forbidden origin
        try:
            r_bad_origin = client.get(
                f"{ws_url}/ws/sessions/test-session-id",
                headers={
                    "Upgrade": "websocket",
                    "Connection": "Upgrade",
                    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                    "Sec-WebSocket-Version": "13",
                    "Origin": "https://unauthorized-attacker.example.com",
                },
            )
            is_rejected = r_bad_origin.status_code == 403 and "CROSS_ORIGIN_WEBSOCKET_FORBIDDEN" in r_bad_origin.text
            results["unauthorized_origin_rejection"] = is_rejected
            results["details"]["bad_origin_status"] = r_bad_origin.status_code
        except Exception as e:
            results["details"]["bad_origin_error"] = str(e)

        # 2. Negative path test: forbidden path
        try:
            r_bad_path = client.get(
                f"{ws_url}/unauthorized/random/path",
                headers={
                    "Upgrade": "websocket",
                    "Connection": "Upgrade",
                    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                    "Sec-WebSocket-Version": "13",
                    "Origin": "https://etap-ai-work-staging.vercel.app",
                },
            )
            is_rejected = r_bad_path.status_code == 403 and "FORBIDDEN_WS_PATH" in r_bad_path.text
            results["unauthorized_path_rejection"] = is_rejected
            results["details"]["bad_path_status"] = r_bad_path.status_code
        except Exception as e:
            results["details"]["bad_path_error"] = str(e)

        # 3. Authorized path & origin handshake test
        try:
            r_auth = client.get(
                f"{ws_url}/ws/sessions/staging-acceptance-test",
                headers={
                    "Upgrade": "websocket",
                    "Connection": "Upgrade",
                    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                    "Sec-WebSocket-Version": "13",
                    "Origin": "https://etap-ai-work-staging.vercel.app",
                },
            )
            results["details"]["authorized_handshake_http_status"] = r_auth.status_code
            if r_auth.status_code == 101:
                results["authorized_handshake_status"] = "HANDSHAKE_SWITCHED_PROTOCOLS_PASS"
            elif r_auth.status_code in (404, 502, 503):
                # Worker proxy passed through, but upstream backend session endpoint not active
                results["authorized_handshake_status"] = f"UPSTREAM_BACKEND_UNAVAILABLE (HTTP {r_auth.status_code})"
            else:
                results["authorized_handshake_status"] = f"NOT_VERIFIED (HTTP {r_auth.status_code})"
        except Exception as e:
            results["details"]["authorized_handshake_error"] = str(e)
            results["authorized_handshake_status"] = "NOT_VERIFIED"

    return results


def deploy_staging_worker(
    origin_url: str = DEFAULT_STAGING_ORIGIN,
    build_sha: Optional[str] = None,
    verify_only: bool = False,
) -> Dict[str, Any]:
    """Deploy or verify ahmedetap-staging-proxy with explicit WORKER_BUILD_SHA binding."""
    token = os.environ.get("CLOUDFLARE_API_TOKEN") or os.environ.get("CF_API_TOKEN")
    if token and (token.startswith("vault:") or token == "[REDACTED]"):
        token = None
    if not token and not verify_only:
        raise RuntimeError("Missing required environment variable: CLOUDFLARE_API_TOKEN")
    clean_origin = validate_origin_url(origin_url)
    worker_build_sha = build_sha or get_current_git_head()
    public_url = f"https://{WORKER_NAME}.{CF_SUBDOMAIN}.workers.dev"

    worker_js_path = REPO_ROOT / "cloudflare" / "worker.staging.js"
    if not worker_js_path.exists():
        raise FileNotFoundError(f"Missing worker source file: {worker_js_path}")
    worker_code = worker_js_path.read_text(encoding="utf-8")

    if not verify_only:
        headers = {"Authorization": f"Bearer {token}"}
        api_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/workers/scripts/{WORKER_NAME}"
        metadata = {
            "main_module": "worker.staging.js",
            "bindings": [
                {"type": "plain_text", "name": "ORIGIN_URL", "text": clean_origin},
                {"type": "plain_text", "name": "ENVIRONMENT", "text": "staging"},
                {"type": "plain_text", "name": "WORKER_NAME", "text": WORKER_NAME},
                {"type": "plain_text", "name": "WORKER_BUILD_SHA", "text": worker_build_sha},
            ],
            "compatibility_date": "2024-09-01",
        }

        files = {
            "metadata": ("metadata.json", json.dumps(metadata), "application/json"),
            "worker.staging.js": (
                "worker.staging.js",
                worker_code,
                "application/javascript+module",
            ),
        }

        with httpx.Client(timeout=30) as client:
            resp = client.put(api_url, headers=headers, files=files)
            if resp.status_code not in (200, 201):
                raise RuntimeError(f"Failed to upload Worker script (HTTP {resp.status_code}): {resp.text}")

            # Ensure subdomain routing is enabled
            sub_url = f"{api_url}/subdomain"
            sub_resp = client.post(sub_url, headers=headers, json={"enabled": True})
            if sub_resp.status_code not in (200, 201):
                raise RuntimeError(f"Failed to enable subdomain routing (HTTP {sub_resp.status_code}): {sub_resp.text}")

    # Query /worker-version to verify live identity
    with httpx.Client(timeout=15) as client:
        v_resp = client.get(f"{public_url}/worker-version")
        if v_resp.status_code != 200:
            raise RuntimeError(f"Failed to query /worker-version (HTTP {v_resp.status_code}): {v_resp.text}")
        v_body = v_resp.json()
        v_headers = dict(v_resp.headers)

    # Verification checks
    sha_matched = (v_body.get("worker_build_sha") == worker_build_sha)
    env_matched = (v_body.get("environment") == "staging")
    origin_matched = (v_body.get("configured_origin") == clean_origin)
    name_matched = (v_body.get("worker_name") == WORKER_NAME)

    # WebSocket behavior evaluation
    ws_behavior = verify_websocket_behavior(public_url)

    evidence: Dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "worker_name": WORKER_NAME,
        "public_url": public_url,
        "configured_origin": clean_origin,
        "declared_worker_build_sha": worker_build_sha,
        "live_worker_version_response": v_body,
        "live_response_headers": {
            "x-worker-name": v_headers.get("x-worker-name"),
            "x-worker-build-sha": v_headers.get("x-worker-build-sha"),
            "x-worker-environment": v_headers.get("x-worker-environment"),
            "access-control-allow-origin": v_headers.get("access-control-allow-origin"),
        },
        "identity_verification": {
            "worker_build_sha_matched": sha_matched,
            "environment_staging_matched": env_matched,
            "origin_url_matched": origin_matched,
            "worker_name_matched": name_matched,
            "overall_identity_verified": sha_matched and env_matched and origin_matched and name_matched,
        },
        "websocket_behavior_verification": ws_behavior,
    }

    # Save structured evidence
    evidence_path = REPO_ROOT / "docs" / "worker_staging_deployment_evidence.json"
    evidence_path.write_text(json.dumps(evidence, indent=2), encoding="utf-8")

    return evidence


def main():
    parser = argparse.ArgumentParser(description="Deploy dedicated staging Cloudflare Worker")
    parser.add_argument("--origin", default=DEFAULT_STAGING_ORIGIN, help="Staging upstream origin URL")
    parser.add_argument("--build-sha", default=None, help="Explicit Worker build SHA")
    parser.add_argument("--verify-only", action="store_true", help="Only verify existing live worker without re-deploying")
    args = parser.parse_args()

    try:
        res = deploy_staging_worker(origin_url=args.origin, build_sha=args.build_sha, verify_only=args.verify_only)
        print("Staging Worker Operation Succeeded:")
        print(f"  Worker Name       : {res['worker_name']}")
        print(f"  Public URL        : {res['public_url']}")
        print(f"  Configured Origin : {res['configured_origin']}")
        print(f"  Live Build SHA    : {res['live_worker_version_response'].get('worker_build_sha')}")
        print(f"  Identity Verified : {res['identity_verification']['overall_identity_verified']}")
        print(f"  WebSocket Status  : {res['websocket_behavior_verification']['authorized_handshake_status']}")
        print("  Evidence Saved To : docs/worker_staging_deployment_evidence.json")
    except Exception as exc:
        print(f"Error deploying staging worker: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
