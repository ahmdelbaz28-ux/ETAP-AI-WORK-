"""Check auth-required endpoints with the service key (Postman phase)."""
import urllib.error
import urllib.request

env = {}
with open("/home/z/my-project/.secrets/env.sh") as _env_fh:
    for line in _env_fh:
        line = line.strip()
        if line.startswith("export ") and "=" in line:
            k, _, v = line[7:].partition("=")
            env[k] = v.strip('"').strip("'")

base = "https://ahmdelbaz28-ahmedetap-platform.hf.space"
for p in ["/info", "/api/v1/health", "/api/v1/benchmark", "/metrics", "/prometheus/metrics", "/api/v1/diagnostics/ui-build"]:
    req = urllib.request.Request(base + p, headers={"X-API-Key": env["ENG_KEY_PROD"], "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read(200)
            print(f"{p:35s} WITH-KEY -> {r.status} {body[:90]}")
    except urllib.error.HTTPError as e:
        print(f"{p:35s} WITH-KEY -> {e.code} {e.read(120)[:120]}")
