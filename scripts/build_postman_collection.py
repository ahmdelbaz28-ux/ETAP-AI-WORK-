"""Generate a comprehensive Postman collection (v2.1) for the ETAP platform
from the staging OpenAPI spec + frozen engineering study bodies, and import it
via the Postman API (X-Api-Key from vault; value never printed).

Usage: python3 scripts/build_postman_collection.py
"""
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

REPO = Path("/home/z/my-project/etap-work")
SPEC = json.loads(Path("/tmp/openapi.json").read_text())
FROZEN = json.loads((REPO / "protocol" / "cases" / "round5-wing-b-cases.json").read_text())
ADDENDUM = json.loads((REPO / "protocol" / "cases" / "round4-wing-a-live-addendum.json").read_text())
PC_SYSTEM = ADDENDUM["pc_system_fixture"]

# --- proven live-suite job bodies (frozen instrument, read-only import) ---
os.environ.setdefault("ENG_KEY_PROD", "unused-for-body-building")
os.environ.setdefault("ENG_KEY_STAGING", "unused-for-body-building")
sys.path.insert(0, str(REPO))
from protocol.r5_live_wing_b_suite import build_jobs as _live_build_jobs  # noqa: E402

LIVE_JOBS = _live_build_jobs()


def live_api_body(job: dict) -> dict:
    """Map a frozen live-suite job to the exact API payload run_case sends."""
    payload = {"study_type": job["study_type"]}
    if job.get("system") is not None:
        payload["system"] = job["system"]
    payload["parameters"] = job.get("parameters") or {}
    return payload

BASE_URL = "{{base_url}}"


def load_key() -> str:
    for line in Path("/home/z/my-project/.secrets/etap.env").read_text().splitlines():
        if line.startswith("POSTMAN_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("POSTMAN_API_KEY missing")


def primitive_example(schema: dict, spec: dict, depth: int = 0):
    """Minimal deterministic example from a JSON schema."""
    if depth > 6 or not isinstance(schema, dict):
        return None
    if "example" in schema:
        return schema["example"]
    if "default" in schema:
        return schema["default"]
    if "enum" in schema and schema["enum"]:
        return schema["enum"][0]
    t = schema.get("type")
    if t == "object":
        out = {}
        for k, v in (schema.get("properties") or {}).items():
            out[k] = primitive_example(v, spec, depth + 1)
        return out
    if t == "array":
        item = schema.get("items") or {}
        return [primitive_example(item, spec, depth + 1)]
    if t == "integer":
        return 1
    if t == "number":
        return 1.0
    if t == "boolean":
        return True
    if t == "string":
        fmt = schema.get("format", "")
        return {"date-time": "2026-12-25T00:00:00Z", "uuid": "00000000-0000-0000-0000-000000000000",
                "email": "user@example.com"}.get(fmt, "string")
    # anyOf / oneOf / $ref
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema and schema[key]:
            return primitive_example(schema[key][0], spec, depth + 1)
    ref = schema.get("$ref", "")
    if ref.startswith("#/"):
        node = spec
        for part in ref[2:].split("/"):
            node = node.get(part, {})
        return primitive_example(node, spec, depth + 1) if depth < 8 else None
    return None


def request_body_example(op: dict, spec: dict) -> dict | None:
    for media in (op.get("requestBody", {}) or {}).get("content", {}).values():
        ex = primitive_example(media.get("schema", {}), spec)
        if isinstance(ex, dict):
            return ex
    return None


STUDY_EXAMPLES = []


def add_study(name, study_type, parameters, system=None, note=""):
    body = {"study_type": study_type, "parameters": parameters}
    if system is not None:
        body["system"] = system
    STUDY_EXAMPLES.append({"name": name, "body": body, "note": note})


# --- Engineering study examples: proven live-suite bodies (frozen instrument) ---
for j in LIVE_JOBS:
    add_study(f"live {j['suite']}/{j['case_id']}", j["study_type"],
              j.get("parameters") or {}, j.get("system"),
              note=f"frozen live-suite job {j['suite']}/{j['case_id']} (proven contract)")

# corrected contract example: smib_* prefixed transient stability (R6 contract)
add_study("transient_stability CCT smib contract", "transient_stability",
          {"analysis_type": "critical_clearing_time", "smib_H": 5.0, "smib_Pm": 0.9,
           "smib_E": 1.1, "smib_V_inf": 1.0, "smib_X_total": 0.4,
           "smib_X_faulted": 1000000.0, "smib_delta0": 0.3334}, PC_SYSTEM,
          "smib_* parameter contract (R6-prep2 alignment; unprefixed names rejected fail-closed)")

# ---------------------------------------------------------------------------
# Build collection from OpenAPI spec
# ---------------------------------------------------------------------------
TAGS = {}
for path, ops in SPEC.get("paths", {}).items():
    for method, op in ops.items():
        if method not in ("get", "post", "put", "delete", "patch"):
            continue
        tag = (op.get("tags") or ["General"])[0] or "General"
        params = []
        for p in op.get("parameters", []):
            if p.get("in") == "path":
                params.append(p.get("name"))
        url_path = re.sub(r"\{([a-zA-Z_]+)\}", r":\1", path)
        body = request_body_example(op, SPEC) if method in ("post", "put", "patch") else None
        item = {
            "name": op.get("summary") or f"{method.upper()} {path}",
            "request": {
                "method": method.upper(),
                "header": [{"key": "Accept", "value": "application/json"}] + (
                    [{"key": "X-API-Key", "value": "{{api_key}}"}]
                    if method in ("post", "put", "delete", "patch") or "admin" in path else []),
                "url": {"raw": f"{BASE_URL}{url_path}", "host": ["{{base_url}}"],
                        "path": url_path.lstrip("/").split("/")},
                "description": (op.get("description") or "")[:400],
            },
        }
        if body is not None:
            item["request"]["body"] = {"mode": "raw", "raw": json.dumps(body, ensure_ascii=False, indent=1),
                                       "options": {"raw": {"language": "json"}}}
        TAGS.setdefault(tag, []).append(item)

# Studies folder with the engineering examples appended
studies_items = TAGS.get("Studies", [])
for ex in STUDY_EXAMPLES:
    studies_items.append({
        "name": f"[run] {ex['name']}",
        "request": {
            "method": "POST",
            "header": [{"key": "X-API-Key", "value": "{{api_key}}"}, {"key": "Accept", "value": "application/json"}],
            "body": {"mode": "raw", "raw": json.dumps(ex["body"], ensure_ascii=False, indent=1),
                     "options": {"raw": {"language": "json"}}},
            "url": {"raw": f"{BASE_URL}/api/v1/studies/run", "host": ["{{base_url}}"],
                    "path": ["api", "v1", "studies", "run"]},
            "description": ex["note"],
        },
    })

FOLDER_ORDER = ["Monitoring", "Studies", "Agents", "General", "Exports & Imports", "Projects & Assets",
                "Auth", "Admin", "Notifications", "Other"]
ordered = []
used = set()
for pref in FOLDER_ORDER:
    for tag, items in TAGS.items():
        if tag in used:
            continue
        if pref.lower() in tag.lower():
            ordered.append({"name": tag, "item": items})
            used.add(tag)
for tag, items in sorted(TAGS.items()):
    if tag not in used:
        ordered.append({"name": tag, "item": items})

collection = {
    "info": {
        "name": "ETAP-AI-WORK- API Full Surface (auto from OpenAPI 2.4.1)",
        "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        "description": (
            "Auto-generated full-surface collection (182 operations across 153 paths) from the "
            "staging /openapi.json of AhmedETAP v2.4.1, plus 12 frozen-case engineering study "
            "examples on POST /api/v1/studies/run. Variables: base_url, api_key. "
            "Generated 2026-12-25 during the R6.1 owner-authorized benchmark round."
        ),
    },
    "variable": [
        {"key": "base_url", "value": "https://bazahmedux-ahmedetap.hf.space"},
        {"key": "api_key", "value": ""},
    ],
    "item": ordered,
}

# Import to Postman
key = load_key()
req = urllib.request.Request(
    "https://api.getpostman.com/collections",
    data=json.dumps({"collection": collection}).encode(),
    headers={"X-Api-Key": key, "Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=120) as r:
    resp = json.loads(r.read())
print("IMPORT STATUS:", resp.get("status", {}).get("success"))
print("collection uid:", resp.get("collection", {}).get("uid"))
# Save a local copy for the test runner (no secrets inside)
out = REPO / "protocol" / "evidence" / "round6" / "postman_full_surface_collection.json"
out.write_text(json.dumps(collection, indent=1, ensure_ascii=False))
print("local copy:", out)
print("folders:", len(ordered), "| total top items:", sum(len(f["item"]) for f in ordered))
