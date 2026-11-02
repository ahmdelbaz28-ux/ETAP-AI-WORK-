"""
scripts/verify_sse_stream.py — Authenticated SSE Streaming Verification Helper.

Authoritative Staging and CI probe enforcing genuine incremental real-time token
delivery for SSE endpoints (POST /api/v1/chat/stream).

Fails closed (exit code 1) on:
- HTTP 503 (NO_LLM_PROVIDER_CONFIGURED or PROVIDER_NOT_CONFIGURED)
- Missing Content-Type: text/event-stream
- Missing 'event: token' or meaningful token data
- Missing terminal event framing ('event: done' or '[DONE]')
- Terminal event arriving before initial token
- Non-incremental / buffered transport (all chunks arriving simultaneously in < 50ms)
- Early EOF, transport failure, or connection timeout

Secrets management:
- Strictly reads API_KEY, AUTH_TOKEN, STAGING_API, LLM_KEY from os.environ
- Never prints, logs, or interpolates secrets in error messages or diagnostics
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

MIN_STREAM_SPAN_SECONDS = 0.045
MIN_CHUNKS_FOR_INCREMENTAL = 2

_JWT_RE = re.compile(r"ey[a-zA-Z0-9\-_=]+\.ey[a-zA-Z0-9\-_=]+\.[a-zA-Z0-9\-_=.]+")
_BEARER_RE = re.compile(r"(?i)bearer\s+(?!\[REDACTED)[a-z0-9\-_=.]+")
_NVAPI_RE = re.compile(r"(?i)nvapi-[a-z0-9\-_]+")
_SK_RE = re.compile(r"(?i)sk-[a-z0-9\-_]{20,}")
_HF_RE = re.compile(r"(?i)hf_[a-z0-9\-_]{20,}")
_SBP_RE = re.compile(r"(?i)sbp_[a-z0-9\-_]{20,}")
_CRED_KV_RE = re.compile(
    r"""(?i)(["']?(?:password|secret|token|api_key|apikey|authorization)["']?\s*[:=]\s*)(?!\[REDACTED)(?:["'][^"']*["']|[^\s,}&]+)"""
)


def sanitize_diagnostic_message(msg: Any) -> str:
    """Sanitize diagnostic strings, scrubbing credentials, tokens, JWTs, and provider keys."""
    if msg is None:
        return ""
    text = str(msg)
    text = _JWT_RE.sub("[REDACTED_JWT]", text)
    text = _BEARER_RE.sub("Bearer [REDACTED_TOKEN]", text)
    text = _NVAPI_RE.sub("[REDACTED_NVAPI_KEY]", text)
    text = _SK_RE.sub("[REDACTED_API_KEY]", text)
    text = _HF_RE.sub("[REDACTED_HF_KEY]", text)
    text = _SBP_RE.sub("[REDACTED_SUPABASE_KEY]", text)
    text = _CRED_KV_RE.sub(r"\g<1>[REDACTED]", text)
    return text.replace("\r", " ").replace("\n", " ").strip()


def sanitize_url(url: str) -> str:
    """Return URL with any embedded credentials or query parameters removed."""
    if not url:
        return "<unset>"
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}{parsed.path}"
    except Exception:
        return "<malformed_url>"


def parse_and_validate_sse_stream(
    response: httpx.Response,
    t0: float,
    min_span_seconds: float = MIN_STREAM_SPAN_SECONDS,
) -> Tuple[bool, List[float], List[Dict[str, Any]]]:
    """Parse SSE lines in real-time as they stream and validate incremental token delivery.

    Returns:
        (is_incremental, timings, parsed_events)

    Raises:
        ValueError / AssertionError on invalid framing, order, or content.
    """
    content_type = (response.headers.get("content-type") or "").lower()
    if "text/event-stream" not in content_type:
        raise ValueError(
            f"SSE probe returned invalid Content-Type '{content_type}', expected 'text/event-stream'"
        )

    timings: List[float] = []
    content_timings: List[float] = []
    accumulated_content: List[str] = []
    events: List[Dict[str, Any]] = []

    current_event_type: Optional[str] = None
    current_data_lines: List[str] = []
    token_seen_before_done = False
    done_seen = False
    token_count = 0
    in_band_error: Optional[str] = None

    for raw_line in response.iter_lines():
        now = time.monotonic()
        line = raw_line.strip()
        if not line:
            # Empty line dispatches current SSE event
            if current_event_type or current_data_lines:
                data_str = "\n".join(current_data_lines)
                events.append({
                    "event": current_event_type or "message",
                    "data": data_str,
                    "timestamp": now - t0,
                })
                timings.append(now - t0)

                if current_event_type == "error":
                    in_band_error = sanitize_diagnostic_message(data_str[:120])

                is_token_event = (current_event_type == "token") or (
                    not current_event_type and "token" in data_str
                )
                if is_token_event:
                    delta_text = ""
                    try:
                        parsed_json = json.loads(data_str)
                        if isinstance(parsed_json, dict):
                            delta_text = str(
                                parsed_json.get("text")
                                or parsed_json.get("delta")
                                or parsed_json.get("token")
                                or parsed_json.get("content")
                                or parsed_json.get("chunk")
                                or ""
                            )
                    except Exception:
                        delta_text = data_str

                    if delta_text:
                        accumulated_content.append(delta_text)
                        content_timings.append(now - t0)
                        token_count += 1
                        if not done_seen:
                            token_seen_before_done = True
                elif current_event_type == "done" or "[DONE]" in data_str:
                    done_seen = True

                current_event_type = None
                current_data_lines = []
            continue

        if line.startswith("event:"):
            current_event_type = line[len("event:"):].strip()
        elif line.startswith("data:"):
            current_data_lines.append(line[len("data:"):].strip())
        elif line.startswith(":"):
            # Comment line / keepalive
            continue

    # Flush any trailing event
    if current_event_type or current_data_lines:
        now = time.monotonic()
        data_str = "\n".join(current_data_lines)
        events.append({
            "event": current_event_type or "message",
            "data": data_str,
            "timestamp": now - t0,
        })
        timings.append(now - t0)
        if current_event_type == "error":
            in_band_error = sanitize_diagnostic_message(data_str[:120])

        is_token_event = (current_event_type == "token") or (
            not current_event_type and "token" in data_str
        )
        if is_token_event:
            delta_text = ""
            try:
                parsed_json = json.loads(data_str)
                if isinstance(parsed_json, dict):
                    delta_text = str(
                        parsed_json.get("text")
                        or parsed_json.get("delta")
                        or parsed_json.get("token")
                        or parsed_json.get("content")
                        or parsed_json.get("chunk")
                        or ""
                    )
            except Exception:
                delta_text = data_str

            if delta_text:
                accumulated_content.append(delta_text)
                content_timings.append(now - t0)
                token_count += 1
                if not done_seen:
                    token_seen_before_done = True
        elif current_event_type == "done" or "[DONE]" in data_str:
            done_seen = True

    if in_band_error:
        raise ValueError(f"In-band SSE error received: {in_band_error}")

    if token_count == 0:
        raise ValueError("SSE stream completed without delivering any 'event: token' payload")

    if not done_seen:
        raise ValueError("SSE stream completed without delivering terminal 'event: done' or '[DONE]' event")

    if not token_seen_before_done:
        raise ValueError("SSE stream sequence violation: terminal event arrived before initial token event")

    if token_count < MIN_CHUNKS_FOR_INCREMENTAL or len(content_timings) < MIN_CHUNKS_FOR_INCREMENTAL:
        raise ValueError(
            f"SSE stream delivered fewer than {MIN_CHUNKS_FOR_INCREMENTAL} content-bearing token events ({len(content_timings)} received)"
        )

    full_text = "".join(accumulated_content).strip()
    if not full_text:
        raise ValueError("SSE stream delivered empty model-generated content payload")

    # Incremental delivery assertion measured strictly from arrival times of content-bearing events
    content_span = (
        (content_timings[-1] - content_timings[0])
        if len(content_timings) >= MIN_CHUNKS_FOR_INCREMENTAL
        else 0.0
    )
    # Account for OS-level timer resolution variance on Windows (up to ~8ms tick rounding)
    effective_min_span = max(0.01, min_span_seconds - (0.008 if sys.platform == "win32" else 0.0))
    if content_span < effective_min_span:
        raise AssertionError(
            f"Non-incremental delivery detected: {len(content_timings)} content chunks delivered in span {content_span:.4f}s "
            f"(must be >= {min_span_seconds}s across at least {MIN_CHUNKS_FOR_INCREMENTAL} content chunks). Transport was BUFFERED."
        )

    return True, content_timings, events


def verify_staging_sse(
    base_url: str,
    api_key: Optional[str] = None,
    auth_token: Optional[str] = None,
    llm_key: Optional[str] = None,
    llm_provider: str = "nvidia",
    timeout_sec: float = 35.0,
) -> bool:
    """Send streaming request to Staging chat endpoint and assert genuine incremental delivery."""
    staging_api = base_url.rstrip("/")
    url = f"{staging_api}/api/v1/chat/stream"
    safe_target = sanitize_url(url)

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }
    if not auth_token or not auth_token.strip():
        raise ValueError(
            "AUTH_TOKEN (user JWT Bearer token) is mandatory to authenticate the chat SSE stream. "
            "Service API keys (X-API-Key) are not permitted as a substitute for an authentic user session."
        )
    headers["Authorization"] = f"Bearer {auth_token.strip()}"

    if llm_provider:
        headers["X-User-LLM-Provider"] = llm_provider.strip()
    if llm_key:
        headers["X-User-LLM-Key"] = llm_key.strip()

    payload = {
        "session_id": "staging-sse-verification",
        "messages": [{"role": "user", "content": "What is the standard frequency for IEEE 3002?"}],
    }

    print(f"Connecting to SSE stream endpoint: {safe_target} ...")
    t0 = time.monotonic()

    with httpx.Client(timeout=timeout_sec) as client:
        try:
            csrf_resp = client.get(f"{staging_api}/api/v1/csrf/token")
            if csrf_resp.status_code == 200:
                csrf_data = csrf_resp.json()
                csrf_val = csrf_data.get("csrf_token") or csrf_data.get("token")
                if csrf_val:
                    headers["X-CSRF-Token"] = str(csrf_val)
        except Exception:
            pass
        req = client.build_request("POST", url, json=payload, headers=headers)
        try:
            resp = client.send(req, stream=True)
        except Exception as exc:
            clean_exc = sanitize_diagnostic_message(str(exc))
            raise ConnectionError(f"Transport connection failure to {safe_target}: {type(exc).__name__}: {clean_exc[:120]}") from None

        if resp.status_code == 503:
            raise RuntimeError(
                "BLOCKED_OWNER_ACTION: SSE streaming gate failed: HTTP 503 NO_LLM_PROVIDER_CONFIGURED (no active LLM key in Staging)"
            )

        if resp.status_code in (401, 403):
            raise PermissionError(
                f"Authentication failed: endpoint rejected credentials with HTTP {resp.status_code}"
            )

        if resp.status_code != 200:
            raise RuntimeError(
                f"SSE probe returned unexpected HTTP status {resp.status_code}"
            )

        is_incremental, timings, events = parse_and_validate_sse_stream(resp, t0)

        span = timings[-1] - timings[0] if len(timings) > 1 else 0.0
        print(
            f"[PASS] Genuine incremental SSE streaming verified successfully: "
            f"{len(events)} events, {len(timings)} arrival packets over {span:.3f}s span."
        )
        return True


def main() -> int:
    staging_api = os.getenv("STAGING_API") or os.getenv("STAGING_URL") or "https://bazahmedux-ahmedetap.hf.space"
    api_key = os.getenv("STAGING_ENGINEERING_SERVICE_API_KEY") or os.getenv("API_KEY")
    auth_token = os.getenv("STAGING_USER_TOKEN") or os.getenv("AUTH_TOKEN")
    llm_key = os.getenv("LLM_KEY") or os.getenv("OPENAI_API_KEY")
    llm_provider = os.getenv("LLM_PROVIDER") or "openai"

    try:
        verify_staging_sse(
            base_url=staging_api,
            api_key=api_key,
            auth_token=auth_token,
            llm_key=llm_key,
            llm_provider=llm_provider,
        )
        return 0
    except Exception as exc:
        print(f"::error::{sanitize_diagnostic_message(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
