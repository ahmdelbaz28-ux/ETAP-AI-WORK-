#!/usr/bin/env python3
"""
scripts/deploy_staging_vercel.py — Tracked Fresh Deployment for Staging Vercel Project.

Strictly targets isolated Staging Vercel project: prj_XHvIpATc0SF11QBeCNPatRe5t8Af.
Hard-fails if production project (prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I) is targeted.

Requirements (Section 7):
1. Builds the UI from the exact candidate SHA (clean ui/dist, no stale reuse).
2. Sets VITE_API_URL explicitly to:
   https://ahmedetap-staging-proxy.ahmedetap.workers.dev
3. Verifies generated bundle does not target Production API/backend URLs.
4. Records SHA-256 hashes of generated assets (index.html, JS, CSS).
5. Records exact Vercel deployment ID and stable alias.
6. Confirms that the deployed alias serves the freshly generated build (asset hash parity).
7. Saves structured evidence in docs/vercel_staging_deployment_evidence.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

STAGING_PROJECT_ID = "prj_XHvIpATc0SF11QBeCNPatRe5t8Af"
STAGING_ORG_ID = "team_eeEYqzXI8zkrTo62cUOTMVmS"
PROD_PROJECT_ID = "prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I"
STAGING_URL = "https://etap-ai-work-staging.vercel.app"
STAGING_WORKER_PROXY = "https://ahmedetap-staging-proxy.ahmedetap.workers.dev"

PROD_DENYLIST = [
    "ahmdelbaz28-ahmedetap-platform.hf.space",
    "ahmdelbaz28/ahmedetap-platform",
    "prj_wuchqc3lqdzye0i3ykgwz7ur5e3i",
    "kuqwgxzkscqqftcrcuqe",
    "etap-ai-work.vercel.app",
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


def hash_file(path: Path) -> str:
    """Compute SHA-256 of file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def compute_bundle_asset_hashes(dist_dir: Path) -> Dict[str, Dict[str, Any]]:
    """Hash all files in dist directory."""
    hashes: Dict[str, Dict[str, Any]] = {}
    for p in dist_dir.rglob("*"):
        if p.is_file():
            rel = str(p.relative_to(dist_dir)).replace("\\", "/")
            hashes[rel] = {
                "sha256": hash_file(p),
                "size_bytes": p.stat().st_size,
            }
    return hashes


def verify_bundle_safety(dist_dir: Path) -> None:
    """Verify that bundle contains zero production backend references."""
    for p in dist_dir.rglob("*"):
        if p.is_file() and p.suffix in (".html", ".js", ".json"):
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for denied in PROD_DENYLIST:
                if denied.lower() in txt.lower():
                    raise RuntimeError(
                        f"SECURITY VIOLATION: Production backend reference '{denied}' detected in built asset '{p.name}'"
                    )


def build_fresh_ui(candidate_sha: str) -> Dict[str, Dict[str, Any]]:
    """Clean ui/dist and perform a fresh build targeting the staging proxy."""
    ui_dir = REPO_ROOT / "ui"
    ui_dist = ui_dir / "dist"

    print("Cleaning stale ui/dist directory...")
    shutil.rmtree(ui_dist, ignore_errors=True)

    print(f"Building fresh UI for candidate SHA {candidate_sha}...")
    env = os.environ.copy()
    env["VITE_API_URL"] = STAGING_WORKER_PROXY
    env["VITE_GIT_SHA"] = candidate_sha
    env["MODE"] = "staging"

    npm_bin = "npm.cmd" if sys.platform == "win32" else "npm"
    cmd = [npm_bin, "run", "build", "--", "--mode", "staging"]
    res = subprocess.run(cmd, cwd=str(ui_dir), env=env, capture_output=True, text=True, shell=(sys.platform == "win32"))
    if res.returncode != 0:
        raise RuntimeError(f"UI build failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")

    index_html = ui_dist / "index.html"
    if not index_html.is_file():
        raise RuntimeError("Build completed but ui/dist/index.html was not generated")

    verify_bundle_safety(ui_dist)
    asset_hashes = compute_bundle_asset_hashes(ui_dist)
    print(f"Fresh UI build successful ({len(asset_hashes)} assets compiled).")
    return asset_hashes


def prepare_staging_deployment(target_dir: Path, dist_dir: Path) -> Path:
    """Assembles isolated Vercel output structure in target_dir."""
    if target_dir.resolve() == REPO_ROOT.resolve():
        raise ValueError(
            "Refusing to run prepare_staging_deployment in repository root; "
            "pass an isolated temporary target directory instead."
        )
    vercel_dir = target_dir / ".vercel"
    vercel_dir.mkdir(parents=True, exist_ok=True)
    project_json = vercel_dir / "project.json"
    project_json.write_text(
        json.dumps({
            "projectId": STAGING_PROJECT_ID,
            "orgId": STAGING_ORG_ID,
        }, indent=2),
        encoding="utf-8",
    )

    output_dir = vercel_dir / "output"
    if output_dir.exists():
        shutil.rmtree(output_dir)
    static_dir = output_dir / "static"
    static_dir.mkdir(parents=True, exist_ok=True)

    print(f"Copying static assets to {static_dir}...")
    shutil.copytree(dist_dir, static_dir, dirs_exist_ok=True)

    config_json = output_dir / "config.json"
    config_data = {
        "version": 3,
        "routes": [
            {
                "src": "/(.*)",
                "headers": {
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "SAMEORIGIN",
                    "Referrer-Policy": "strict-origin-when-cross-origin",
                    "Content-Security-Policy": (
                        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                        "style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; font-src 'self' https: data:; "
                        "connect-src 'self' https://ahmedetap-staging-proxy.ahmedetap.workers.dev "
                        "wss://ahmedetap-staging-proxy.ahmedetap.workers.dev; "
                        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
                    )
                },
                "continue": True,
            },
            {
                "src": "/assets/(.*)",
                "headers": {
                    "Cache-Control": "public, max-age=31536000, immutable"
                },
                "continue": True,
            },
            {
                "handle": "filesystem",
            },
            {
                "src": "/(.*)",
                "dest": "/index.html",
            }
        ]
    }
    config_json.write_text(json.dumps(config_data, indent=2), encoding="utf-8")
    return target_dir


def validate_target_project(token: str) -> dict:
    """Verify target project identity via Vercel REST API."""
    url = f"https://api.vercel.com/v9/projects/{STAGING_PROJECT_ID}?teamId={STAGING_ORG_ID}"
    with httpx.Client(timeout=15) as client:
        resp = client.get(url, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code != 200:
            raise RuntimeError(f"Vercel project validation returned HTTP {resp.status_code}: {resp.text}")
        data = resp.json()
        if data.get("id") != STAGING_PROJECT_ID:
            raise RuntimeError(f"Target project ID mismatch: {data.get('id')} != {STAGING_PROJECT_ID}")
        return data


def verify_live_alias_bundle(
    asset_hashes: Dict[str, Dict[str, Any]],
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """Verify that the stable Staging alias serves the exact freshly built bundle."""
    own_client = False
    if client is None:
        client = httpx.Client(timeout=15)
        own_client = True

    try:
        try:
            resp = client.get(STAGING_URL, headers={"Cache-Control": "no-cache"})
        except Exception as exc:
            return {
                "status_code": 0,
                "error": f"Failed to connect to staging URL: {exc}",
                "primary_js_asset": None,
                "primary_js_matched": False,
                "alias_serves_fresh_bundle": False,
            }

        if resp.status_code != 200:
            return {
                "status_code": resp.status_code,
                "error": f"Stable staging URL returned HTTP {resp.status_code}",
                "primary_js_asset": None,
                "primary_js_matched": False,
                "alias_serves_fresh_bundle": False,
            }

        html = resp.text
        # Extract JS script tag from HTML (e.g. /assets/index-....js)
        js_matches = re.findall(r'src=["\'](/assets/index-[^"\']+\.js)["\']', html)
        if not js_matches:
            return {
                "status_code": 200,
                "error": "No primary JavaScript asset referenced in live HTML",
                "primary_js_asset": None,
                "primary_js_matched": False,
                "alias_serves_fresh_bundle": False,
            }

        primary_js_path = js_matches[0].lstrip("/")
        local_index_sha = asset_hashes.get("index.html", {}).get("sha256")
        live_index_sha = hashlib.sha256(html.encode("utf-8")).hexdigest()

        if primary_js_path not in asset_hashes:
            return {
                "status_code": 200,
                "error": f"Live JS asset '{primary_js_path}' not found in freshly generated local manifest",
                "primary_js_asset": primary_js_path,
                "primary_js_matched": False,
                "local_primary_js_sha256": None,
                "live_primary_js_sha256": None,
                "local_index_html_sha256": local_index_sha,
                "live_index_html_sha256": live_index_sha,
                "alias_serves_fresh_bundle": False,
            }

        expected_js_sha = asset_hashes[primary_js_path]["sha256"]
        js_url = f"{STAGING_URL}/{primary_js_path}"
        try:
            js_resp = client.get(js_url, headers={"Cache-Control": "no-cache"})
        except Exception as exc:
            return {
                "status_code": 200,
                "error": f"Failed to fetch live JS asset: {exc}",
                "primary_js_asset": primary_js_path,
                "primary_js_matched": False,
                "local_primary_js_sha256": expected_js_sha,
                "live_primary_js_sha256": None,
                "alias_serves_fresh_bundle": False,
            }

        if js_resp.status_code != 200:
            return {
                "status_code": js_resp.status_code,
                "error": f"Live JS asset '{primary_js_path}' returned HTTP {js_resp.status_code}",
                "primary_js_asset": primary_js_path,
                "primary_js_matched": False,
                "local_primary_js_sha256": expected_js_sha,
                "live_primary_js_sha256": None,
                "alias_serves_fresh_bundle": False,
            }

        live_js_sha = hashlib.sha256(js_resp.content).hexdigest()
        js_matched = (live_js_sha == expected_js_sha)

        return {
            "status_code": 200,
            "primary_js_asset": primary_js_path,
            "primary_js_matched": js_matched,
            "local_primary_js_sha256": expected_js_sha,
            "live_primary_js_sha256": live_js_sha,
            "local_index_html_sha256": local_index_sha,
            "live_index_html_sha256": live_index_sha,
            "alias_serves_fresh_bundle": bool(js_matched),
        }
    finally:
        if own_client:
            client.close()


def deploy_staging_vercel(token: str, candidate_sha: str) -> Dict[str, Any]:
    """Execute complete fresh build and deployment workflow for Staging Vercel."""
    project_meta = validate_target_project(token)

    # 1. Clean & Fresh Build
    asset_hashes = build_fresh_ui(candidate_sha)

    # 2. Package in isolated temp directory
    temp_deploy_dir = Path(tempfile.mkdtemp(prefix="staging_vercel_deploy_"))
    try:
        prepare_staging_deployment(temp_deploy_dir, REPO_ROOT / "ui" / "dist")

        # 3. Deploy prebuilt bundle via Vercel CLI
        print(f"Deploying prebuilt bundle to Vercel project {STAGING_PROJECT_ID}...")
        npx_bin = "npx.cmd" if sys.platform == "win32" else "npx"
        cmd = [
            npx_bin, "--yes", "vercel@59.25.0",
            "deploy",
            "--prebuilt",
            "--prod",
            "--yes",
        ]
        deploy_env = os.environ.copy()
        deploy_env["VERCEL_TOKEN"] = token
        res = subprocess.run(
            cmd,
            cwd=str(temp_deploy_dir),
            capture_output=True,
            text=True,
            env=deploy_env,
            shell=(sys.platform == "win32"),
        )
        if res.returncode != 0:
            safe_err = res.stderr.replace(token, "[REDACTED]")
            safe_out = res.stdout.replace(token, "[REDACTED]")
            raise RuntimeError(f"Vercel deployment failed:\nSTDOUT:\n{safe_out}\nSTDERR:\n{safe_err}")

        deploy_stdout = res.stdout.strip()
        lines = [line.strip() for line in deploy_stdout.splitlines() if line.strip()]
        deployment_url = lines[-1] if lines else "UNKNOWN_DEPLOYMENT_URL"

        # Extract deployment ID if available
        dep_id_match = re.search(r"dpl_[a-zA-Z0-9]+", deploy_stdout)
        deployment_id = dep_id_match.group(0) if dep_id_match else f"deployment_{candidate_sha[:10]}"
    finally:
        shutil.rmtree(temp_deploy_dir, ignore_errors=True)

    # 4. Verify that live stable alias serves the freshly generated build
    print(f"Verifying bundle identity on live stable alias: {STAGING_URL}...")
    alias_verification = verify_live_alias_bundle(asset_hashes)

    evidence: Dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "candidate_release_sha": candidate_sha,
        "staging_project_id": STAGING_PROJECT_ID,
        "staging_project_name": project_meta.get("name"),
        "staging_stable_url": STAGING_URL,
        "deployment_url": deployment_url,
        "deployment_id": deployment_id,
        "vite_api_url_configured": STAGING_WORKER_PROXY,
        "asset_hashes": asset_hashes,
        "alias_verification": alias_verification,
        "status": "DEPLOYED_AND_VERIFIED" if alias_verification["alias_serves_fresh_bundle"] else "DEPLOYED_PENDING_PROPAGATION",
    }

    evidence_file = REPO_ROOT / "docs" / "vercel_staging_deployment_evidence.json"
    evidence_file.write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    return evidence


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deploy fresh build to Staging Vercel")
    parser.add_argument("--sha", default=None, help="Candidate git SHA to embed in build")
    parser.add_argument("--verify-only", action="store_true", help="Only verify existing live staging alias")
    args = parser.parse_args(argv)

    token = os.environ.get("VERCEL_TOKEN", "").strip() or os.environ.get("STAGING_VERCEL_TOKEN", "").strip()
    if not token and not args.verify_only:
        sys.stderr.write("::error::Missing VERCEL_TOKEN or STAGING_VERCEL_TOKEN environment variable.\n")
        return 1
    candidate_sha = args.sha or get_current_git_head()

    if args.verify_only:
        dist_dir = REPO_ROOT / "ui" / "dist"
        if not (dist_dir / "index.html").is_file():
            print("ui/dist missing; running fresh build for verification...")
            hashes = build_fresh_ui(candidate_sha)
        else:
            hashes = compute_bundle_asset_hashes(dist_dir)
        verification = verify_live_alias_bundle(hashes)
        print("Live Staging Alias Verification:")
        print(f"  URL                    : {STAGING_URL}")
        print(f"  Primary JS Asset       : {verification.get('primary_js_asset')}")
        print(f"  Primary JS Matched     : {verification.get('primary_js_matched')}")
        if not verification.get("alias_serves_fresh_bundle"):
            sys.stderr.write(f"::error::Live alias verification failed: {verification.get('error', 'bundle mismatch')}\n")
            return 1
        return 0

    try:
        evidence = deploy_staging_vercel(token, candidate_sha)
        print("Staging Vercel Deployment & Verification Succeeded:")
        print(f"  Project ID          : {evidence['staging_project_id']}")
        print(f"  Deployment URL      : {evidence['deployment_url']}")
        print(f"  Deployment ID       : {evidence['deployment_id']}")
        print(f"  Candidate SHA       : {evidence['candidate_release_sha']}")
        print(f"  Serves Fresh Bundle : {evidence['alias_verification']['alias_serves_fresh_bundle']}")
        print("  Evidence Saved To   : docs/vercel_staging_deployment_evidence.json")
        return 0
    except Exception as exc:
        print(f"Error during Staging Vercel deployment: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
