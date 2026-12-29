"""tests/test_llm_proxy_auth_h9.py — the UI LLM proxy authenticates and rate-limits (H9).

The proxy (ui/api/llm-proxy.js) is a Vercel serverless function. Its auth and
rate-limit helpers are exercised in Node with a mocked global ``fetch``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

PROXY = Path(__file__).resolve().parent.parent / "ui" / "api" / "llm-proxy.js"


def _run_node(script: str) -> str:
    res = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if res.returncode != 0:
        raise AssertionError(f"node script failed ({res.returncode}): {res.stderr[-1500:]}")
    return res.stdout


def _extract(name: str) -> str:
    src = PROXY.read_text(encoding="utf-8")
    start = src.index(f"function {name}(")
    # naive brace matcher
    depth, i = 0, src.index("{", start)
    j = i
    while True:
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    return src[start : j + 1]


def test_proxy_source_contains_auth_and_rate_limit():
    src = PROXY.read_text(encoding="utf-8")
    assert "async function authenticateRequest(req)" in src
    assert "function rateLimit(subject)" in src
    assert "await authenticateRequest(req)" in src  # wired into the handler
    assert "PLATFORM_API_BASE_URL" in src


def test_authentication_matrix():
    script = f"""
    import fs from 'fs';
    const code = fs.readFileSync({json.dumps(str(PROXY))}, 'utf8');
    const pick = (name) => {{ const s0 = code.indexOf('function ' + name + '('); const s = code.slice(Math.max(0, s0 - 6), s0) === 'async ' ? s0 - 6 : s0; let i = code.indexOf('{{', s), d = 0, j = i;
      for (;; j++) {{ if (code[j] === '{{') d++; else if (code[j] === '}}') {{ if (--d === 0) break; }} }} return code.slice(s, j + 1); }};
    const c0 = code.indexOf('const AUTH_CACHE_TTL_MS'); const c1 = code.indexOf('new Map();', code.indexOf('const __rateBuckets')) + 'new Map();'.length;
    const consts = code.slice(c0, c1);
    const AsyncFunction = Object.getPrototypeOf(async function() {{}}).constructor;
    const factory = new AsyncFunction('process', 'fetch', consts + pick('platformApiBaseUrl') + pick('authenticateRequest') + pick('rateLimit') + '; return {{ authenticateRequest, rateLimit }};');
    // 1) no header -> 401
    let env = {{ PLATFORM_API_BASE_URL: 'https://backend.example' }};
    let m = await factory({{ env }}, () => {{ throw new Error('must not fetch'); }});
    let r = await m.authenticateRequest({{ headers: {{}} }});
    if (!(r.status === 401 && !r.ok)) throw new Error('no-header should be 401: ' + JSON.stringify(r));
    // 2) base URL missing -> 503 (fail closed), backend never called
    env = {{}};
    let called = false;
    m = await factory({{ env }}, async () => {{ called = true; return {{ status: 200, json: async () => ({{ id: 'u1' }}) }}; }});
    r = await m.authenticateRequest({{ headers: {{ authorization: 'Bearer abc' }} }});
    if (!(r.status === 503 && !called)) throw new Error('missing base url must fail closed 503');
    // 3) backend rejects -> 401
    env = {{ PLATFORM_API_BASE_URL: 'https://backend.example/' }};
    m = await factory({{ env }}, async () => ({{ status: 401 }}));
    r = await m.authenticateRequest({{ headers: {{ authorization: 'Bearer bad' }} }});
    if (!(r.status === 401 && !r.ok)) throw new Error('rejected session must be 401');
    // 4) backend accepts -> ok with subject; second call served from cache (1 fetch)
    let fetches = 0;
    m = await factory({{ env }}, async (url, init) => {{ fetches++; if (!url.endsWith('/api/v1/auth/me')) throw new Error('wrong url ' + url);
      if (init.headers.Authorization !== 'Bearer good') throw new Error('token not forwarded'); return {{ status: 200, json: async () => ({{ id: 'user-42' }}) }}; }});
    r = await m.authenticateRequest({{ headers: {{ authorization: 'Bearer good' }} }});
    if (!(r.ok && r.subject === 'user-42')) throw new Error('valid session: ' + JSON.stringify(r));
    r = await m.authenticateRequest({{ headers: {{ authorization: 'Bearer good' }} }});
    if (!(r.ok && fetches === 1)) throw new Error('auth cache did not hit');
    // 5) rate limit: 30 allowed, 31st refused with retry-after
    let last;
    for (let i = 0; i < 31; i++) last = m.rateLimit('user-42');
    if (last.ok !== false || !(last.retryAfterSec > 0)) throw new Error('31st request must be rate limited: ' + JSON.stringify(last));
    console.log('OK');
    """
    assert "OK" in _run_node(script)


def test_ui_client_attaches_session_headers_to_proxy_calls():
    src = (Path(__file__).resolve().parent.parent / "ui" / "src" / "lib" / "llm-chat.ts").read_text(
        encoding="utf-8"
    )
    assert "export function proxyRequestHeaders()" in src
    # every direct proxy fetch uses the session headers (no bare Content-Type-only call remains)
    import re

    bare = re.findall(r'fetch\("/api/llm-proxy[^"]*",\s*\{\s*method: "POST",\s*headers: \{ "Content-Type": "application/json" \}', src)
    assert bare == []
    assert src.count("headers: proxyRequestHeaders()") >= 5
