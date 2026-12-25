"""Postman-phase API probe: evidence gathering on both live Spaces.
Public endpoints first; authenticated endpoints use ENG keys from the session
vault (values never printed). Run: python3 scripts/api_probe.py
"""
import json
import os
import statistics
import time
import urllib.error
import urllib.request

REPO = os.environ.get("REPO", "/home/z/my-project/etap-work")

PROD = "https://ahmdelbaz28-ahmedetap-platform.hf.space"
STAG = "https://bazahmedux-ahmedetap.hf.space"


def load_env_keys():
    """Source the session vault for ENG keys without echoing values."""
    env = {}
    with open("/home/z/my-project/.secrets/env.sh") as f:
        for line in f:
            line = line.strip()
            if line.startswith("export ") and "=" in line:
                k, _, v = line[len("export "):].partition("=")
                env[k] = v.strip().strip('"').strip("'")
    return env.get("ENG_KEY_PROD", ""), env.get("ENG_KEY_STAGING", "")


KEY_PROD, KEY_STAG = load_env_keys()
assert KEY_PROD and KEY_STAG, "ENG keys missing from vault"

RESULTS = []


def call(label, url, method="GET", headers=None, body=None, expect=None, repeats=1):
    stats = []
    last_status, last_body_snip, last_err = None, "", None
    for _ in range(repeats):
        t0 = time.perf_counter()
        try:
            data = json.dumps(body).encode() if body is not None else None
            hdrs = {"Accept": "application/json"}
            if headers:
                hdrs.update(headers)
            if data:
                hdrs["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=60) as r:
                last_status = r.status
                raw = r.read(4096).decode("utf-8", "replace")
                stats.append((time.perf_counter() - t0) * 1000)
                last_body_snip = raw[:220]
        except urllib.error.HTTPError as e:
            last_status = e.code
            last_body_snip = e.read(400).decode("utf-8", "replace")
            stats.append((time.perf_counter() - t0) * 1000)
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
            stats.append((time.perf_counter() - t0) * 1000)
    ok = (expect is None and last_status is not None) or (expect is not None and last_status == expect)
    p50 = statistics.median(stats) if stats else 0.0
    RESULTS.append({
        "label": label, "url": url, "method": method, "status": last_status,
        "expect": expect, "ok": bool(ok), "p50_ms": round(p50, 1),
        "error": last_err, "body_snip": last_body_snip[:200],
    })
    return last_status, last_body_snip


# ---------- Phase 1 evidence: public surfaces ----------
for name, base, key in (("prod", PROD, KEY_PROD), ("stag", STAG, KEY_STAG)):
    call(f"{name}:/", base + "/", headers={"Accept": "text/html"}, expect=200)
    call(f"{name}:/version", base + "/version", expect=200)
    call(f"{name}:/health", base + "/health", expect=200, repeats=3)
    call(f"{name}:/openapi.json", base + "/openapi.json")
    call(f"{name}:/docs", base + "/docs")
    call(f"{name}:/api/v1/agents", base + "/api/v1/agents")
    call(f"{name}:/api/v1/studies/run", base + "/api/v1/studies/run", "POST", body={})
    call(f"{name}:/api/v1/studies/run key-auth", base + "/api/v1/studies/run", "POST",
         headers={"X-API-Key": key}, body={}, expect=422)
    call(f"{name}:/nonexistent", base + "/definitely-not-a-route")

print(json.dumps(RESULTS, indent=1))
ok_n = sum(1 for r in RESULTS if r["ok"])
print(f"\n{ok_n}/{len(RESULTS)} probes matched expectations")
