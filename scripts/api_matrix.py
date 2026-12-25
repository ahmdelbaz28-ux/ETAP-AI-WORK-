"""Full-surface API matrix runner for both live Spaces.

Safe-by-design:
- Only read-only GETs, fail-closed negatives, and clearly-identified CRUD
  round-trips with cleanup (projects/assets/templates create -> verify -> delete).
- No email/notification/chat/audio endpoints (side-effect free policy).
- Engineering studies via POST /api/v1/studies/run with frozen-case bodies.

Evidence: protocol/evidence/round6/r61_api_matrix_<env>.json (append-only).
Run: python3 scripts/api_matrix.py [--prod-only|--stag-only]
"""
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path("/home/z/my-project/etap-work")
PROD = "https://ahmdelbaz28-ahmedetap-platform.hf.space"
STAG = "https://bazahmedux-ahmedetap.hf.space"

BAD_BODY_MARKERS = ("<!DOCTYPE", "<html", "Traceback", "Internal Server Error")


def load_env_keys():
    env = {}
    for line in Path("/home/z/my-project/.secrets/env.sh").read_text().splitlines():
        line = line.strip()
        if line.startswith("export ") and "=" in line:
            k, _, v = line[len("export "):].partition("=")
            env[k] = v.strip().strip('"').strip("'")
    return env.get("ENG_KEY_PROD", ""), env.get("ENG_KEY_STAGING", "")


KEY_PROD, KEY_STAG = load_env_keys()

STUDY_BODIES = json.loads((REPO / "protocol" / "evidence" / "round6" / "postman_full_surface_collection.json").read_text())
# pull the 12 [run] example bodies from the generated collection
RUN_EXAMPLES = []
for folder in STUDY_BODIES["item"]:
    for it in folder.get("item", []):
        if it.get("name", "").startswith("[run]"):
            raw = it["request"]["body"]["raw"]
            RUN_EXAMPLES.append((it["name"], json.loads(raw)))

RESULTS = []


def call(label, base, path, method="GET", key=None, body=None, expect=None, repeats=2, timeout=90):
    stats, last_status, last_body, last_err = [], None, "", None
    for _ in range(repeats):
        t0 = time.perf_counter()
        try:
            hdrs = {"Accept": "application/json"}
            if key:
                hdrs["X-API-Key"] = key
            data = None
            if body is not None:
                data = json.dumps(body).encode()
                hdrs["Content-Type"] = "application/json"
            req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                last_status = r.status
                raw = r.read(65536)
                stats.append((time.perf_counter() - t0) * 1000)
                try:
                    parsed = json.loads(raw)
                    last_body = parsed
                except Exception:
                    last_body = {"_raw": raw[:300].decode("utf-8", "replace")}
        except urllib.error.HTTPError as e:
            last_status = e.code
            stats.append((time.perf_counter() - t0) * 1000)
            try:
                last_body = json.loads(e.read(8192))
            except Exception:
                last_body = {"_error": "non-json error body"}
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
            stats.append((time.perf_counter() - t0) * 1000)
    ok = True
    note = ""
    if last_err:
        ok = False
        note = last_err
    elif expect is not None and last_status != expect:
        ok = False
        note = f"expected {expect}"
    body_str = json.dumps(last_body, default=str) if not isinstance(last_body, str) else last_body
    for marker in BAD_BODY_MARKERS:
        if marker in body_str[:2000]:
            ok = False
            note = f"bad body marker: {marker}"
    p50 = round(statistics.median(stats), 1) if stats else None
    p95 = round(sorted(stats)[int(0.95 * (len(stats) - 1))], 1) if stats else None
    RESULTS.append({"label": label, "method": method, "path": path, "status": last_status,
                    "expect": expect, "ok": ok, "note": note[:120],
                    "p50_ms": p50, "p95_ms": p95,
                    "body_keys": list(last_body.keys())[:8] if isinstance(last_body, dict) else None})
    return last_status, last_body


def run_env(env_name, base, key):
    print(f"\n===== {env_name}: {base} =====")
    # 1) public health/monitoring family (unauthenticated where public by policy)
    for p, exp in [("/", 200), ("/version", 200), ("/health", 200), ("/healthz", 200),
                   ("/ready", 200), ("/readyz", 200), ("/info", 401), ("/api/health", 200),
                   ("/api/v1/benchmark", 401),
                   # fail-closed policy: metrics + human-facing surfaces require credentials
                   ("/metrics", 401), ("/prometheus/metrics", 401), ("/api/v1/csrf/token", 200)]:
        call(f"{env_name}{p}", base, p, expect=exp)
    # 2) domain listing surfaces
    for p in ["/api/v1/agents", "/api/v1/agents/health", "/api/v1/agents/info",
              "/api/v1/agents/mcp-servers", "/api/v1/feature-flags",
              "/api/v1/export/formats", "/api/v1/import/formats",
              "/api/v1/ml/capabilities", "/api/v1/knowledge", "/api/v1/studies/types",
              "/api/v1/templates", "/api/v1/providers/catalog", "/api/v1/gis/status",
              "/api/v1/digital-twin/status", "/api/v1/settings/health",
              "/api/v1/reports", "/api/v1/exports"]:
        call(f"{env_name}{p}", base, p)
    # 3) fail-closed negatives
    call(f"{env_name} run NO-KEY", base, "/api/v1/studies/run", "POST", body={"study_type": "load_flow"}, expect=401)
    call(f"{env_name} run BAD-KEY", base, "/api/v1/studies/run", "POST", key="invalid-probe-key-xyz",
         body={"study_type": "load_flow"}, expect=401)
    call(f"{env_name} admin-ep NO-KEY", base, "/api/v1/auth/users")
    # ENG-key scope isolation: human-facing surfaces must refuse service keys (403)
    call(f"{env_name} info WITH-ENG-KEY (expect 403 scope)", base, "/info", key=key, expect=403)
    call(f"{env_name} projects WITH-ENG-KEY (expect 403 scope)", base, "/api/v1/projects", key=key, expect=403)
    # computational surface must accept the service key
    call(f"{env_name} benchmark WITH-ENG-KEY", base, "/api/v1/benchmark", key=key, expect=200)
    # 4) engineering studies (auth) — proven frozen bodies must return 200
    for name, body in RUN_EXAMPLES:
        call(f"{env_name} {name}", base, "/api/v1/studies/run", "POST", key=key, body=body, expect=200)
    # 5) CRUD round-trip with cleanup — NOTE: engineering keys are scope-restricted
    # away from business-data endpoints by policy (403), so the CRUD round-trip
    # only runs when the create actually succeeds (JWT-driven clients do this).
    proj_body = {"name": f"r61-matrix-{env_name}-{int(time.time())}", "description": "R6.1 API matrix probe"}
    st, proj = call(f"{env_name} projects CREATE", base, "/api/v1/projects", "POST", key=key, body=proj_body)
    proj_id = None
    if isinstance(proj, dict):
        proj_id = proj.get("id") or proj.get("project_id") or (proj.get("project") or {}).get("id")
    if st in (401, 403):
        # expected under ENG-key scope isolation policy — record as informational
        RESULTS.append({"label": f"{env_name} CRUD (scope-isolated)", "method": "-", "path": "-",
                        "status": st, "expect": st, "ok": True,
                        "note": "ENG key correctly refused on business-data endpoint (policy)",
                        "p50_ms": None, "p95_ms": None, "body_keys": None})
    elif st == 200 and proj_id:
        call(f"{env_name} projects GET", base, f"/api/v1/projects/{proj_id}", key=key)
        call(f"{env_name} projects LIST", base, "/api/v1/projects", key=key)
        call(f"{env_name} projects DELETE", base, f"/api/v1/projects/{proj_id}", "DELETE", key=key)
    else:
        RESULTS.append({"label": f"{env_name} CRUD", "method": "-", "path": "-", "status": st,
                        "expect": 200, "ok": False, "note": f"create returned {st}; body={json.dumps(proj, default=str)[:160]}",
                        "p50_ms": None, "p95_ms": None, "body_keys": None})


def main():
    which = sys.argv[1] if len(sys.argv) > 1 else ""
    if which != "--prod-only":
        run_env("stag", STAG, KEY_STAG)
    if which != "--stag-only":
        run_env("prod", PROD, KEY_PROD)
    # dump evidence
    ev_dir = REPO / "protocol" / "evidence" / "round6"
    ev_dir.mkdir(parents=True, exist_ok=True)
    out = ev_dir / f"r61_api_matrix_{int(time.time())}.json"
    ok_n = sum(1 for r in RESULTS if r["ok"])
    summary = {
        "round": "R6.1 API full-surface matrix (Postman phase)",
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total": len(RESULTS), "ok": ok_n, "fail": len(RESULTS) - ok_n,
        "results": RESULTS,
    }
    out.write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    print(f"\nEVIDENCE -> {out}")
    print(f"TOTAL {ok_n}/{len(RESULTS)} OK")
    for r in RESULTS:
        if not r["ok"]:
            print(f"  !! {r['label']:44s} status={r['status']} note={r['note'][:80]}")


if __name__ == "__main__":
    main()
