#!/usr/bin/env python3
"""
scripts/bootstrap_initial_admin.py — First-Admin Bootstrap Tool for AhmedETAP.

Enables secure initial admin registration using INITIAL_ADMIN_EMAIL and INITIAL_ADMIN_TOKEN
via the fail-closed maker-checker guarded endpoint (X-Initial-Admin-Token header).

Usage:
    # Dry run check:
    python scripts/bootstrap_initial_admin.py --dry-run --base-url https://bazahmedux-ahmedetap.hf.space

    # Live bootstrap:
    python scripts/bootstrap_initial_admin.py --base-url https://bazahmedux-ahmedetap.hf.space \
        --email admin@ahmedetap.internal --username platform_admin --token <SECRET_TOKEN>
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys

import httpx


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bootstrap initial admin account for AhmedETAP")
    parser.add_argument("--base-url", default=os.getenv("BASE_URL", "https://bazahmedux-ahmedetap.hf.space"), help="Target base URL")
    parser.add_argument("--email", default=os.getenv("INITIAL_ADMIN_EMAIL", ""), help="Initial admin email")
    parser.add_argument("--username", default="platform_admin", help="Initial admin username")
    parser.add_argument("--password", default=os.getenv("INITIAL_ADMIN_PASSWORD", ""), help="Initial admin password (or prompt)")
    parser.add_argument("--token", default=os.getenv("INITIAL_ADMIN_TOKEN", ""), help="Initial admin bootstrap token")
    parser.add_argument("--dry-run", action="store_true", help="Validate connectivity and parameters without creating user")
    return parser.parse_args()


def validate_password_complexity(pwd: str) -> None:
    if len(pwd) < 8:
        raise ValueError("Password must be at least 8 characters.")
    if len(pwd) > 128:
        raise ValueError("Password must not exceed 128 characters.")
    has_letter = any(c.isalpha() for c in pwd)
    has_digit = any(c.isdigit() for c in pwd)
    if not (has_letter and has_digit):
        raise ValueError("Password must contain at least one letter and one digit.")


def main() -> int:
    args = parse_args()
    base_url = args.base_url.rstrip("/")

    email = args.email.strip()
    if not email:
        sys.stderr.write("ERROR: Initial admin email required (pass --email or set INITIAL_ADMIN_EMAIL).\n")
        return 1

    token = args.token.strip()
    if not token and not args.dry_run:
        token = getpass.getpass("Enter INITIAL_ADMIN_TOKEN: ").strip()
    if not token and not args.dry_run:
        sys.stderr.write("ERROR: INITIAL_ADMIN_TOKEN required.\n")
        return 1

    masked_token = f"****{token[-4:]}" if len(token) >= 4 else "****"

    print("=" * 60)
    print("AhmedETAP Initial Admin Bootstrap Tool")
    print(f"Target:       {base_url}")
    print(f"Admin Email:  {email}")
    print(f"Username:     {args.username}")
    print(f"Token:        {masked_token}")
    print(f"Mode:         {'DRY-RUN (verification only)' if args.dry_run else 'LIVE BOOTSTRAP'}")
    print("=" * 60)

    with httpx.Client(base_url=base_url, timeout=30.0) as client:
        # Step 1: Health / Version check
        try:
            r_ver = client.get("/version")
            if r_ver.status_code != 200:
                print(f"⚠️ /version returned status {r_ver.status_code}")
            else:
                ver_info = r_ver.json()
                print(f"✅ Connected to AhmedETAP v{ver_info.get('version')} ({ver_info.get('environment')})")
        except Exception as exc:
            sys.stderr.write(f"ERROR: Cannot connect to {base_url}: {exc}\n")
            return 1

        # Step 2: Fetch CSRF token
        r_csrf = client.get("/api/v1/csrf/token")
        if r_csrf.status_code != 200:
            sys.stderr.write(f"ERROR: Failed to obtain CSRF token: {r_csrf.status_code} {r_csrf.text}\n")
            return 1
        csrf_token = r_csrf.json().get("csrf_token")
        print("✅ CSRF token obtained successfully.")

        if args.dry_run:
            print("✅ Dry run completed: server is reachable and CSRF is functional.")
            return 0

        password = args.password
        if not password:
            password = getpass.getpass("Enter new admin password: ")
            confirm = getpass.getpass("Confirm new admin password: ")
            if password != confirm:
                sys.stderr.write("ERROR: Passwords do not match.\n")
                return 1

        try:
            validate_password_complexity(password)
        except ValueError as err:
            sys.stderr.write(f"ERROR: Password complexity check failed: {err}\n")
            return 1

        # Step 3: Register initial admin
        headers = {
            "x-csrf-token": csrf_token,
            "Origin": base_url,
            "Content-Type": "application/json",
            "X-Initial-Admin-Token": token,
        }
        reg_payload = {
            "username": args.username,
            "email": email,
            "password": password,
        }
        print(f"\nSubmitting bootstrap registration to {base_url}/api/v1/auth/register...")
        r_reg = client.post("/api/v1/auth/register", json=reg_payload, headers=headers)
        if r_reg.status_code in (200, 201):
            print("✅ Initial admin user created successfully!")
        elif r_reg.status_code == 403:
            err_detail = r_reg.json().get("detail", r_reg.text)
            print(f"❌ Bootstrap rejected (403): {err_detail}")
            return 1
        else:
            print(f"❌ Registration failed with HTTP {r_reg.status_code}: {r_reg.text}")
            return 1

        # Step 4: Verify login and admin role
        print("Verifying credentials via /api/v1/auth/login...")
        r_login = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password},
            headers={"x-csrf-token": csrf_token, "Origin": base_url},
        )
        if r_login.status_code != 200:
            print(f"❌ Login verification failed: {r_login.status_code} {r_login.text}")
            return 1

        access_token = r_login.json().get("access_token")
        r_me = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if r_me.status_code != 200:
            print(f"❌ /api/v1/auth/me failed: {r_me.status_code}")
            return 1

        user_data = r_me.json()
        role = user_data.get("role")
        print(f"✅ Verified profile: username='{user_data.get('username')}', role='{role}'")
        if role != "admin":
            print(f"❌ ERROR: Expected role 'admin', got '{role}'!")
            return 1

        print("\n🎉 First-Admin Bootstrap is 100% COMPLETE and VERIFIED!")
        return 0


if __name__ == "__main__":
    sys.exit(main())
