#!/usr/bin/env python3
"""
scripts/deploy_staging_vercel.py — Tracked deployment script for Staging Vercel Project.

Strictly targets isolated Staging Vercel project: prj_XHvIpATc0SF11QBeCNPatRe5t8Af.
Hard-fails if production project (prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I) is targeted.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

STAGING_PROJECT_ID = "prj_XHvIpATc0SF11QBeCNPatRe5t8Af"
STAGING_ORG_ID = "team_eeEYqzXI8zkrTo62cUOTMVmS"
PROD_PROJECT_ID = "prj_WucHqc3lQDwYe0i3ykgWz7UR5E3I"
STAGING_URL = "https://etap-ai-work-staging.vercel.app"


def prepare_staging_deployment(repo_root: Path, target_dir: Path) -> Path:
    """
    Assembles the isolated Staging Vercel deployment bundle inside target_dir.
    Guarantees repo_root / '.vercel' is NEVER touched or overwritten.
    """
    ui_dist = repo_root / "ui" / "dist"
    if not (ui_dist / "index.html").exists():
        print("ui/dist/index.html missing. Building UI...")
        env = os.environ.copy()
        env["VITE_API_URL"] = "https://ahmedetap-staging-proxy.ahmedetap.workers.dev"
        subprocess.run(["npm", "run", "build"], cwd=str(repo_root / "ui"), env=env, check=True)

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

    print(f"Copying static assets from {ui_dist} to {static_dir}...")
    shutil.copytree(ui_dist, static_dir, dirs_exist_ok=True)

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
                        "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
                        "style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; font-src 'self' https:; "
                        "connect-src 'self' https://ahmedetap-staging-proxy.ahmedetap.workers.dev "
                        "wss://ahmedetap-staging-proxy.ahmedetap.workers.dev "
                        "https://*.workers.dev wss://*.workers.dev https://*.trycloudflare.com wss://*.trycloudflare.com "
                        "https://*.hf.space wss://*.hf.space https://*.huggingface.co "
                        "https://*.supabase.co https://cloud.langfuse.com https://api.openai.com; "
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


def validate_target_project(token: str, project_id: str = STAGING_PROJECT_ID, org_id: str = STAGING_ORG_ID) -> dict:
    """
    Validate target Vercel project before deployment.
    Rejects production project and verifies project ID matches STAGING_PROJECT_ID.
    """
    if not project_id or project_id == PROD_PROJECT_ID:
        raise RuntimeError("CRITICAL: Production project ID targeted. Deployment blocked!")
    if project_id != STAGING_PROJECT_ID:
        raise RuntimeError(f"Unexpected project ID: {project_id}. Expected {STAGING_PROJECT_ID}")

    url = f"https://api.vercel.com/v9/projects/{project_id}?teamId={org_id}"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "User-Agent": "AhmedETAP-Staging-Deploy/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Vercel project validation returned HTTP {resp.status}")
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("id") != STAGING_PROJECT_ID:
                raise RuntimeError(f"Target project validation failed: {data.get('id')}")
            return data
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Failed to validate target project: HTTP {e.code}") from e


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent

    # Retrieve Vercel token from environment
    token = os.environ.get("VERCEL_TOKEN", "").strip() or os.environ.get("STAGING_VERCEL_TOKEN", "").strip()
    if not token:
        raise RuntimeError("CRITICAL: Neither VERCEL_TOKEN nor STAGING_VERCEL_TOKEN environment variable is set.")

    # Enforce staging guards
    if PROD_PROJECT_ID in token:
        raise RuntimeError("CRITICAL: Production token detected. Aborting!")

    print(f"Targeting isolated Staging Vercel project: {STAGING_PROJECT_ID}...")

    # Pre-deployment validation of target project identity
    print("Validating target project identity via Vercel API...")
    project_meta = validate_target_project(token, STAGING_PROJECT_ID, STAGING_ORG_ID)
    print(f"Target project verified: {project_meta.get('name')} ({project_meta.get('id')})")

    # Assemble isolated deployment workspace in temporary directory
    temp_deploy_dir = Path(tempfile.mkdtemp(prefix="staging_vercel_deploy_"))
    try:
        prepare_staging_deployment(repo_root, temp_deploy_dir)

        # Deploy prebuilt bundle directly from temporary staging workspace
        print(f"Running Vercel deployment from isolated workspace: {temp_deploy_dir} ...")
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

        deploy_url = res.stdout.strip()
        safe_deploy_url = deploy_url.replace(token, "[REDACTED]")
        print(f"Deployment successful: {safe_deploy_url}")
    finally:
        shutil.rmtree(temp_deploy_dir, ignore_errors=True)

    # Verify stable staging URL
    print(f"Verifying stable Staging URL: {STAGING_URL} ...")
    req = urllib.request.Request(
        STAGING_URL,
        headers={"User-Agent": "AhmedETAP-Staging-Verification/1.0"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Stable Staging URL returned HTTP {resp.status} (expected 200).")
        body = resp.read().decode("utf-8")
        if "Ahmed" not in body and "ETAP" not in body and "html" not in body:
            raise RuntimeError("Response body did not match expected application HTML")

    print(f"SUCCESS: Staging frontend verified at {STAGING_URL} (HTTP 200).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
