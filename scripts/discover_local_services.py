#!/usr/bin/env python3
"""Discover local Zenon, ETAP DataHub, and Autodesk Revit installations/services on Windows.

Writes `.env.live` with verified local endpoints when live services respond cleanly,
and prints an honest diagnostic inventory of binaries, processes, and listening ports.
"""

from __future__ import annotations

import os
import shutil
import socket
import ssl
import subprocess
from pathlib import Path
from typing import Optional

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]


def check_port(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _running_process_names() -> list[str]:
    if os.name != "nt":
        return []
    try:
        res = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        names: list[str] = []
        for line in res.stdout.splitlines():
            line = line.strip()
            if line.startswith('"') and '","' in line:
                names.append(line.split('","', 1)[0].lstrip('"'))
        return names
    except OSError:
        return []


def find_zenon_gateway() -> tuple[Optional[str], Optional[str]]:
    """Detect local Zenon OPC UA Gateway (4840) and COPA-DATA Service Grid API (9400)."""
    opc_endpoint: Optional[str] = None
    if check_port("127.0.0.1", 4840):
        opc_endpoint = "opc.tcp://127.0.0.1:4840/zenon/gateway"

    service_grid_url: Optional[str] = None
    if httpx is not None:
        # Probe standard and COPA-DATA Service Grid ports (9400 = ServiceGrid.API)
        for scheme, port in [("https", 9400), ("http", 8080), ("https", 8443), ("http", 8081), ("http", 80)]:
            if not check_port("127.0.0.1", port):
                continue
            for path in ("/health", "/api/v1/health", "/zenon", "/"):
                try:
                    ctx = scheme != "https"
                    resp = httpx.get(f"{scheme}://127.0.0.1:{port}{path}", timeout=1.5, verify=ctx)
                    body_low = resp.text.lower()
                    if port == 9400 or "zenon" in body_low or "copa-data" in body_low or (
                        path == "/health" and resp.status_code == 200 and "zenon" in body_low
                    ):
                        service_grid_url = f"{scheme}://127.0.0.1:{port}"
                        break
                except (OSError, ssl.SSLError, Exception):
                    continue
            if service_grid_url:
                break

    return opc_endpoint or service_grid_url, service_grid_url


def find_etap_rest() -> tuple[Optional[str], Optional[str]]:
    """Detect running ETAP DataHub REST HTTP server (including 50000/swaggerui) and local binaries."""
    etap_url: Optional[str] = None
    hosts = ["127.0.0.1"]
    try:
        local_ip = socket.gethostbyname(socket.gethostname())
        if local_ip and local_ip not in hosts:
            hosts.append(local_ip)
    except OSError:
        pass

    if httpx is not None:
        ports = (53848, 50000, 8080, 8081, 8082, 8083, 8443, 8444, 9090, 5000, 5001, 5002, 8001, 8002, 1050)
        paths = (
            "/etap/api/v1/application/ping",
            "/etap/api/v1/diagnostics/ping",
            "/swaggerui",
            "/etapapi/health",
            "/health",
            "/api/v1/health",
            "/etapapi/swagger/index.html",
        )
        for host in hosts:
            for port in ports:
                if not check_port(host, port):
                    continue
                for scheme in ("http", "https"):
                    for path in paths:
                        try:
                            resp = httpx.get(
                                f"{scheme}://{host}:{port}{path}",
                                timeout=1.5,
                                verify=(scheme != "https"),
                            )
                            body_low = resp.text.lower()
                            if resp.status_code == 200 and path.startswith("/etap/api/v1/"):
                                etap_url = f"{scheme}://{host}:{port}/etap"
                                break
                            if resp.status_code == 200 and ("etap" in body_low or "swagger" in body_low):
                                etap_url = f"{scheme}://{host}:{port}"
                                break
                        except Exception:
                            continue
                    if etap_url:
                        break
                if etap_url:
                    break
            if etap_url:
                break

    installed_bin: Optional[str] = None
    for candidate in (
        Path(r"D:\etap21\DataHubHostApp.exe"),
        Path(r"C:\ETAP 2400\etaps64.exe"),
        Path(r"D:\etap21\etaps64.exe"),
    ):
        if candidate.exists():
            installed_bin = str(candidate)
            break

    return etap_url, installed_bin


def find_revit() -> tuple[bool, Optional[str]]:
    """Detect whether Autodesk Revit is installed or running locally."""
    procs = _running_process_names()
    running = any("revit" in p.lower() for p in procs)
    installed_exe: Optional[str] = None
    if shutil.which("Revit"):
        installed_exe = shutil.which("Revit")
    else:
        for year in ("2026", "2025", "2024", "2023", "2022"):
            cand = Path(rf"C:\Program Files\Autodesk\Revit {year}\Revit.exe")
            if cand.exists():
                installed_exe = str(cand)
                break
    return running, installed_exe


def main() -> int:
    print("Discovering local Zenon, ETAP DataHub, and Revit services...")

    zenon_gw, service_grid = find_zenon_gateway()
    etap_url, etap_bin = find_etap_rest()
    revit_running, revit_exe = find_revit()
    procs = _running_process_names()
    zenon_procs = [p for p in procs if "copadata" in p.lower() or "zen" in p.lower()]
    etap_procs = [p for p in procs if "etap" in p.lower() or "datahub" in p.lower()]

    print(f"Zenon Live/ServiceGrid Endpoint : {zenon_gw or 'NOT FOUND'}")
    if service_grid:
        print(f"Zenon ServiceGrid URL           : {service_grid}")
    print(f"Zenon Running Processes         : {len(zenon_procs)} ({', '.join(sorted(set(zenon_procs))[:5]) or 'none'})")
    print(f"ETAP DataHub REST Endpoint      : {etap_url or 'NOT FOUND'}")
    print(f"ETAP Local Binary               : {etap_bin or 'NOT FOUND'}")
    print(f"ETAP Running Processes          : {len(etap_procs)} ({', '.join(sorted(set(etap_procs))) or 'none'})")
    print(f"Revit Process Running           : {'YES' if revit_running else 'NO'}")
    print(f"Revit Executable Installed      : {revit_exe or 'NOT FOUND'}")

    env_lines: list[str] = []
    if zenon_gw:
        env_lines.append(f"ZENON_GATEWAY_URL={zenon_gw}")
    if etap_url:
        env_lines.append(f"ETAP_REST_URL={etap_url}")
    if revit_running or revit_exe:
        env_lines.append("REVIT_AVAILABLE=true")

    env_path = Path(".env.live")
    env_path.write_text("\n".join(env_lines) + ("\n" if env_lines else ""), encoding="utf-8")
    print(f"Written {env_path} ({len(env_lines)} entries)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
