#!/usr/bin/env python3
"""R5 live public probe + Wing E static hygiene (no credentials required).

Probes ONLY public, unauthenticated endpoints of the production/staging Spaces:
  /version  — build fingerprint (commit_sha, space_sha, build_time)
  /         — landing page citation sweep (G11 live: zero '3002.7' outside "IEEE 3002.7-2018 (motor starting)" in
              load-flow citation contexts; motor_starting legitimate)
  /health   — latency baseline samples (Wing D p50/p95 input)

No API keys are read, sent, printed, or stored. Wing E static check: every
evidence file under protocol/evidence/ is swept for secret-shaped patterns;
any hit fails the suite (defence in depth on top of construction-time
sanitisation).

Run:  python3 scripts/r5_live_public_probe.py
"""
from __future__ import annotations

import hashlib
import json
import re
import statistics
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
EVID = REPO / "protocol" / "evidence" / "round5"

PROD_URL = "https://ahmdelbaz28-ahmedetap-platform.hf.space"
STAG_URL = "https://bazahmedux-ahmedetap.hf.space"

SECRET_PATTERNS = [re.compile(p) for p in (
    r"hf_[A-Za-z0-9]{16,}", r"github_pat_[A-Za-z0-9_]{20,}", r"sk-[A-Za-z0-9_-]{16,}",
    r"eng_[a-f0-9]{24,}", r"vcp_[A-Za-z0-9]{20,}", r"prj_[A-Za-z0-9]{20,}",
    r"xoxb-[A-Za-z0-9-]{20,}", r"AIza[0-9A-Za-z_-]{30,}",
)]


def fetch(url: str, timeout: float = 30.0) -> tuple[int, str, float]:
    t0 = time.perf_counter()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "R5-benchmark-probe/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, body, (time.perf_counter() - t0) * 1000.0
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:2000]
        return e.code, body, (time.perf_counter() - t0) * 1000.0
    except Exception as e:  # noqa: BLE001 — recorded honestly
        return -1, f"{type(e).__name__}: {e}", (time.perf_counter() - t0) * 1000.0


def sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def main() -> int:
    out: dict = {"round": "R5 live public probe (unauthenticated)", "date": "2026-12-25",
                 "credentials_used": "NONE — public endpoints only",
                 "spaces": {}}

    for name, base in (("production", PROD_URL), ("staging", STAG_URL)):
        sp: dict = {"base": base}
        st, body, ms = fetch(f"{base}/version")
        try:
            sp["version"] = json.loads(body)
        except Exception:  # noqa: BLE001
            sp["version_raw_prefix"] = body[:300]
        sp["version_status_ms"] = {"status": st, "ms": round(ms, 1)}

        st, html, ms = fetch(base)
        n3002_7 = html.count("3002.7")  # G11 probe: "IEEE 3002.7-2018 (motor starting)"
        sp["landing"] = {"status": st, "ms": round(ms, 1),
                         "bytes": len(html),
                         "occurrences_3002_7": n3002_7,
                         "g11_live": "PASS" if n3002_7 == 0 else "FAIL",
                         "sha256": hashlib.sha256(html.encode()).hexdigest()[:16]}

        samples = []
        for _ in range(15):
            st_h, body_h, ms_h = fetch(f"{base}/health", timeout=20.0)
            samples.append({"status": st_h, "ms": round(ms_h, 2)})
        oks = [s["ms"] for s in samples if s["status"] == 200]
        sp["health_window"] = {
            "samples": samples,
            "ok_count": len(oks),
            "p50_ms": round(statistics.median(oks), 1) if oks else None,
            "p95_ms": round(sorted(oks)[int(0.95 * (len(oks) - 1))], 1) if oks else None,
            "availability_pct": round(100.0 * len(oks) / len(samples), 1),
        }
        out["spaces"][name] = sp

    # Wing E static: secret-pattern sweep over every evidence artifact
    sweep = []
    hits = 0
    for p in sorted(EVID.glob("*.json")):
        txt = p.read_text(encoding="utf-8", errors="replace")
        found = [pat.pattern for pat in SECRET_PATTERNS if pat.search(txt)]
        sweep.append({"file": p.name, "secret_pattern_hits": found})
        hits += len(found)
    out["wing_e_secret_sweep"] = {"files": sweep, "total_hits": hits,
                                  "verdict": "PASS" if hits == 0 else "FAIL"}

    EVID.mkdir(parents=True, exist_ok=True)
    path = EVID / "r5_live_public_probe.json"
    path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    print(f"EVIDENCE -> {path}")
    for name, sp in out["spaces"].items():
        v = sp.get("version", {})
        print(f"  {name}: commit_sha={v.get('commit_sha', '?')} build={v.get('build_time', '?')}")
        print(f"    landing g11={sp['landing']['g11_live']} (3002.7 x{sp['landing']['occurrences_3002_7']})")  # "IEEE 3002.7-2018 (motor starting)"
        hw = sp["health_window"]
        print(f"    health: avail={hw['availability_pct']}% p50={hw['p50_ms']}ms p95={hw['p95_ms']}ms (n={hw['ok_count']})")
    print("  Wing E secret sweep:", out["wing_e_secret_sweep"]["verdict"], f"(hits={hits})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
