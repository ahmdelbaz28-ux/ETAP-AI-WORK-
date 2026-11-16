"""
services/provider_probe.py — Capability-driven provider key probe registry.

WHY THIS MODULE
---------------
The Settings UI lets an engineer enter a per-provider API key and press
"Test Connection".  Historically that test was implemented as a hard-coded
``if provider == "openai" / "elif provider == "gemini" / ...`` chain, so every
other provider answered ``"Unknown provider: <id>"`` — a fake, useless
answer that told the user nothing about their key.

This module replaces that chain with a **registry derived from the single
policy document** (``config/llm-provider-policy.json``).  Each provider
declares a ``probe`` block:

    "probe": {
      "auth_scheme": "bearer" | "x_api_key" | "query_key",
      "models_path": "/models",
      "chat_probe": null | { "path": "...", "model": "...", "max_tokens": 10 },
      "requires": []            # extra server env vars, e.g. an account id
    }

The *strategy* (which auth scheme, which path, which fallback) comes from the
policy; the *implementation* of each auth scheme lives here.  There is no
per-provider branching anywhere: a provider that is in the policy is
testable, and a provider that is not in the policy is not offered.

FAIL-CLOSED CONTRACT
--------------------
* The registry is built from the validated policy document; an unreadable or
  invalid policy raises :class:`ProviderPolicyError` and the probe reports an
  honest failure — it never invents a result.
* Every provider in the key-store (``byok``) surface MUST have a registered
  probe.  ``tests/test_provider_probe_registry.py`` enforces this.
* Network problems, unsupported endpoints, retired models and bad keys are
  reported with the *actual* upstream HTTP status.  The literal string
  ``"Unknown provider"`` is never emitted.

SECURITY
--------
The provider key is only ever sent to the upstream provider the user
configured.  It is never logged, never echoed to the browser, and never
placed in one of *our* URLs.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any

from integrations.provider_policy import (
    ProviderPolicyError,
    get_provider_policy,
)

logger = logging.getLogger(__name__)

# ─── Auth schemes ────────────────────────────────────────────────────────────

AUTH_SCHEME_BEARER = "bearer"
AUTH_SCHEME_X_API_KEY = "x_api_key"
AUTH_SCHEME_QUERY_KEY = "query_key"

SUPPORTED_AUTH_SCHEMES = frozenset(
    {AUTH_SCHEME_BEARER, AUTH_SCHEME_X_API_KEY, AUTH_SCHEME_QUERY_KEY}
)

#: Anthropic requires an explicit API version on every request.
ANTHROPIC_VERSION = "2023-06-01"

# ─── Reason codes (the machine-readable outcome of a probe) ───────────────────

REASON_OK = "ok"
REASON_INVALID_KEY = "invalid_key"
REASON_NETWORK = "network"
REASON_RATE_LIMITED = "rate_limited"
REASON_UNSUPPORTED = "unsupported"
REASON_MODEL_RETIRED = "model_retired"

VALID_REASONS = frozenset(
    {
        REASON_OK,
        REASON_INVALID_KEY,
        REASON_NETWORK,
        REASON_RATE_LIMITED,
        REASON_UNSUPPORTED,
        REASON_MODEL_RETIRED,
    }
)

#: Upstream statuses that mean "this endpoint does not implement the probe".
_ENDPOINT_UNSUPPORTED_STATUSES = frozenset({404, 405, 501})
#: Upstream statuses that unambiguously mean "the credential was rejected".
_AUTH_STATUSES = frozenset({401, 403})
#: Upstream statuses that mean "slow down".
_RATE_LIMIT_STATUSES = frozenset({429})

#: Substrings that identify a retired / unknown model in an upstream error body.
_MODEL_ERROR_MARKERS = (
    "model_not_found",
    "model not found",
    "does not exist",
    "unknown model",
    "invalid model",
    "model is not supported",
    "unsupported model",
    "no such model",
    "model_not_supported",
    "model_not_available",
)

#: Substrings that identify a credential problem in an upstream error body.
_KEY_ERROR_MARKERS = (
    "api key",
    "api_key",
    "apikey",
    "unauthorized",
    "authentication",
    "invalid token",
    "incorrect api key",
    "no auth credentials",
    "permission denied",
)

#: Network timeout for a single upstream probe.
PROBE_TIMEOUT_SECONDS = float(os.environ.get("PROVIDER_PROBE_TIMEOUT_SECONDS", "15"))

#: The surface whose providers may store a user-supplied key.
BYOK_SURFACE = "byok"

#: The literal string that must never appear in a probe response.
_FORBIDDEN_PHRASE = "unknown provider"


@dataclass(frozen=True)
class ChatProbe:
    """Fallback probe: a minimal chat completion used when /models is absent.

    ``model`` may be empty for a custom endpoint — the model the user typed
    (stored with the key) is used instead.
    """

    path: str
    model: str
    max_tokens: int = 1


@dataclass(frozen=True)
class ProviderProbe:
    """Everything needed to test one provider's key."""

    provider_id: str
    name: str
    auth_scheme: str
    base_url: str
    models_path: str
    default_model: str
    models: tuple[str, ...]
    chat_probe: ChatProbe | None
    requires: tuple[str, ...]
    #: True when the provider's model-listing endpoint is PUBLIC (it ignores
    #: the credential). A 200 from that endpoint therefore does NOT prove the
    #: key is valid — the verdict must come from the authenticated chat probe.
    models_listing_public: bool = False
    #: True when the endpoint is supplied by the user (custom endpoint): the
    #: policy carries no base URL, no model list and no default model.
    custom_endpoint: bool = False


# ─── Registry construction (policy-derived) ───────────────────────────────────


def build_probe_registry(policy: dict[str, Any] | None = None) -> dict[str, ProviderProbe]:
    """Build the probe registry from the policy document.

    Raises:
        ProviderPolicyError: when the policy is invalid, or when a provider
            in the ``byok`` surface has no usable ``probe`` block.  Fail
            closed — a missing probe must never degrade into a fake success.
    """
    doc = policy if policy is not None else get_provider_policy()

    registry: dict[str, ProviderProbe] = {}
    problems: list[str] = []

    for entry in doc.get("providers", []):
        pid = entry.get("id")
        if not pid or BYOK_SURFACE not in (entry.get("surfaces") or []):
            continue

        probe = entry.get("probe")
        if not isinstance(probe, dict):
            problems.append(f"provider '{pid}': missing 'probe' block")
            continue

        scheme = probe.get("auth_scheme")
        if scheme not in SUPPORTED_AUTH_SCHEMES:
            problems.append(
                f"provider '{pid}': unsupported probe auth_scheme {scheme!r}",
            )
            continue

        models_path = probe.get("models_path")
        if not isinstance(models_path, str) or not models_path:
            problems.append(f"provider '{pid}': probe.models_path must be a non-empty string")
            continue

        chat_raw = probe.get("chat_probe")
        chat: ChatProbe | None = None
        if isinstance(chat_raw, dict):
            chat_path = chat_raw.get("path")
            chat_model = chat_raw.get("model") or ""
            if not isinstance(chat_path, str) or not chat_path:
                problems.append(f"provider '{pid}': chat_probe.path must be a non-empty string")
                continue
            if chat_model and not isinstance(chat_model, str):
                problems.append(f"provider '{pid}': chat_probe.model must be a string")
                continue
            max_tokens = chat_raw.get("max_tokens", 1)
            chat = ChatProbe(
                path=chat_path,
                model=chat_model,
                max_tokens=int(max_tokens) if isinstance(max_tokens, int) and max_tokens > 0 else 1,
            )

        requires = probe.get("requires") or []
        if not isinstance(requires, list):
            problems.append(f"provider '{pid}': probe.requires must be a list")
            continue

        models_listing_public = bool(probe.get("models_listing_public", False))
        if models_listing_public and chat is None:
            problems.append(
                f"provider '{pid}': a public model listing cannot validate a key — "
                "a 'chat_probe' is required",
            )
            continue

        custom_endpoint = bool(entry.get("custom_endpoint", False))

        registry[pid] = ProviderProbe(
            provider_id=pid,
            name=entry.get("name") or pid,
            auth_scheme=scheme,
            base_url=entry.get("base_url") or "",
            models_path=models_path,
            default_model=entry.get("default_model") or "",
            models=tuple(entry.get("models") or ()),
            chat_probe=chat,
            requires=tuple(str(r) for r in requires),
            models_listing_public=models_listing_public,
            custom_endpoint=custom_endpoint,
        )

    if problems:
        raise ProviderPolicyError(
            "LLM provider policy has unusable probe definitions: " + "; ".join(problems)
        )

    if not registry:
        raise ProviderPolicyError(
            "LLM provider policy declares no provider on the 'byok' surface — "
            "the key store would have nothing to serve.",
        )

    return registry


_REGISTRY_CACHE: dict[str, ProviderProbe] | None = None


def probe_registry(reload: bool = False) -> dict[str, ProviderProbe]:
    """Return the (cached) probe registry. Fail closed on a broken policy."""
    global _REGISTRY_CACHE
    if _REGISTRY_CACHE is None or reload:
        _REGISTRY_CACHE = build_probe_registry()
    return _REGISTRY_CACHE


def invalidate_probe_cache() -> None:
    """Drop the cached registry (tests / hot reload)."""
    global _REGISTRY_CACHE
    _REGISTRY_CACHE = None


# ─── HTTP helpers ────────────────────────────────────────────────────────────


def _auth_material(spec: ProviderProbe, api_key: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return (headers, params) for the provider's declared auth scheme."""
    if spec.auth_scheme == AUTH_SCHEME_BEARER:
        return (
            {"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            {},
        )
    if spec.auth_scheme == AUTH_SCHEME_X_API_KEY:
        return (
            {
                "x-api-key": api_key,
                "anthropic-version": ANTHROPIC_VERSION,
                "Accept": "application/json",
            },
            {},
        )
    # query_key — the upstream API (Google Generative Language) requires the
    # credential in the query string. The key never touches one of OUR urls.
    return ({"Accept": "application/json"}, {"key": api_key})


def _resolve_base_url(spec: ProviderProbe, override: str | None) -> str:
    """Resolve the endpoint, substituting account placeholders from the env."""
    base = (override or spec.base_url or "").strip().rstrip("/")
    for env_name in spec.requires:
        value = os.environ.get(env_name, "").strip()
        if value:
            base = base.replace("PLACEHOLDER", value)
    return base


def _safe_text(response: Any, api_key: str = "") -> str:
    """Upstream body, truncated, with the credential scrubbed out."""
    try:
        text = response.text or ""
    except Exception:  # noqa: BLE001 — a broken body must not break the probe
        text = ""
    if api_key:
        text = text.replace(api_key, "***")
    return text[:300]


def _classify_status(status: int, body: str) -> str:
    """Map an upstream HTTP status (and body) onto a reason code."""
    lowered = body.lower()
    if any(marker in lowered for marker in _MODEL_ERROR_MARKERS):
        return REASON_MODEL_RETIRED
    if status in _AUTH_STATUSES:
        return REASON_INVALID_KEY
    if status in _RATE_LIMIT_STATUSES:
        return REASON_RATE_LIMITED
    if status in _ENDPOINT_UNSUPPORTED_STATUSES:
        return REASON_UNSUPPORTED
    if status == 400 and any(marker in lowered for marker in _KEY_ERROR_MARKERS):
        return REASON_INVALID_KEY
    if status == 400:
        return REASON_INVALID_KEY
    if status >= 500:
        return REASON_NETWORK
    return REASON_UNSUPPORTED


def _extract_model_names(payload: Any) -> list[str]:
    """Pull model ids out of an OpenAI-style / Anthropic-style / Gemini body."""
    names: list[str] = []
    if not isinstance(payload, dict):
        return names
    entries = payload.get("data")
    if not isinstance(entries, list):
        entries = payload.get("models")
    if not isinstance(entries, list):
        return names
    for item in entries[:10]:
        if isinstance(item, dict):
            model_id = item.get("id") or item.get("name") or ""
            if isinstance(model_id, str) and model_id:
                names.append(model_id)
    return names


def _looks_like_model_list(payload: Any) -> bool:
    """True when the body is a JSON model listing in one of the known shapes."""
    if not isinstance(payload, dict):
        return False
    return isinstance(payload.get("data"), list) or isinstance(payload.get("models"), list)


def _envelope(
    spec: ProviderProbe,
    *,
    success: bool,
    message: str,
    reason: str,
    latency_ms: int,
    base_url: str = "",
    http_status: int | None = None,
    sample_models: list[str] | None = None,
    probe_kind: str = "models",
) -> dict[str, Any]:
    """Build the ``data`` half of the response envelope."""
    data: dict[str, Any] = {
        "success": success,
        "message": message,
        "provider": spec.provider_id,
        "latency_ms": latency_ms,
        "reason": reason,
        "base_url": base_url,
        "http_status": http_status,
        "probe": probe_kind,
    }
    if sample_models:
        data["sample_models"] = sample_models
    return data


def _generic_failure(
    provider_id: str,
    message: str,
    reason: str,
    latency_ms: int,
    base_url: str = "",
) -> dict[str, Any]:
    """Envelope for failures that happen before a provider spec is known."""
    return {
        "success": False,
        "message": message,
        "provider": provider_id,
        "latency_ms": latency_ms,
        "reason": reason,
        "base_url": base_url,
        "http_status": None,
        "probe": "none",
    }


# ─── Safe Redirect & SSRF Prevention ─────────────────────────────────────────

MAX_REDIRECT_HOPS = 3

BLOCKED_REDIRECT_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    }
)
CLOUD_METADATA_IPS = frozenset({"169.254.169.254", "fd00:ec2::254"})


def _get_allowed_private_hosts() -> frozenset[str]:
    """Retrieve explicit administrative allowlist of permitted private hosts."""
    raw = os.environ.get("PROVIDER_PROBE_ALLOWED_PRIVATE_HOSTS", "").strip()
    if not raw:
        return frozenset()
    return frozenset({h.strip().lower() for h in raw.split(",") if h.strip()})


def _is_ip_forbidden(ip_addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Check if an IP address belongs to loopback, private, link-local, reserved, multicast, or metadata."""
    to_check = [ip_addr]
    if isinstance(ip_addr, ipaddress.IPv6Address) and ip_addr.ipv4_mapped:
        to_check.append(ip_addr.ipv4_mapped)

    for check_ip in to_check:
        if (
            check_ip.is_private
            or check_ip.is_loopback
            or check_ip.is_link_local
            or check_ip.is_reserved
            or check_ip.is_multicast
            or check_ip.is_unspecified
            or str(check_ip) in CLOUD_METADATA_IPS
        ):
            return True
    return False


def validate_redirect_target(target_url: str) -> str:
    """Validate that target_url is safe and not pointing to loopback/private/metadata.

    Reapplies URL security policy:
    - Must be http or https
    - Hostname must be present and not in blocked list
    - Resolves hostname and checks all A/AAAA records (without altering global socket timeouts)
    - Checks IP literal and IPv4-mapped IPv6 forms
    - Rejects private, loopback, link-local, reserved, multicast, unspecified, or metadata IPs
    - Bypasses check only for explicit administrative allowlist (PROVIDER_PROBE_ALLOWED_PRIVATE_HOSTS)
    """
    url = (target_url or "").strip()
    if not url:
        raise ValueError("Redirect target URL is empty.")

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"Prohibited redirect scheme '{parsed.scheme}'. Only http and https allowed.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValueError("Redirect URL has no hostname.")

    if hostname in BLOCKED_REDIRECT_HOSTNAMES or hostname.endswith(".localhost"):
        raise ValueError(f"Redirect to blocked host '{hostname}' is forbidden.")

    from api.environment import get_environment, is_production_environment
    try:
        env = get_environment()
        is_hardened = env in ("production", "prod", "prd", "staging", "stage", "stg") or is_production_environment()
    except Exception:
        is_hardened = True

    allowed_private = False if is_hardened else (hostname in _get_allowed_private_hosts())

    # Determine IP(s)
    try:
        ip = ipaddress.ip_address(hostname)
        ips = {ip}
    except ValueError:
        if allowed_private:
            return url
        try:
            # Resolve all A and AAAA records without mutating global socket timeout
            resolved = socket.getaddrinfo(hostname, None)
            ips = {ipaddress.ip_address(info[4][0]) for info in resolved}
        except socket.gaierror as exc:
            raise ValueError(f"DNS resolution failed for '{hostname}': {exc}") from exc

    if not allowed_private:
        for ip_addr in ips:
            if _is_ip_forbidden(ip_addr):
                raise ValueError(
                    f"Redirect target resolves to forbidden address: {ip_addr}"
                )

    return url


class SafeSyncBackend:
    """Network backend that validates all A/AAAA records at socket creation time,
    pins the TCP connection directly to a verified IP literal, and blocks private/loopback/metadata
    destinations to eliminate DNS rebinding / TOCTOU vulnerability."""

    def __init__(self) -> None:
        import httpcore._backends.sync as sync_backend
        self._inner = sync_backend.SyncBackend()

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> Any:
        import httpcore._backends.sync as sync_backend
        from httpcore._exceptions import ConnectError, ConnectTimeout, map_exceptions

        hostname = (host or "").strip().lower()
        if hostname in BLOCKED_REDIRECT_HOSTNAMES or hostname.endswith(".localhost"):
            raise ValueError(f"Connection to blocked host '{hostname}' is forbidden.")

        from api.environment import get_environment, is_production_environment
        try:
            env = get_environment()
            is_hardened = env in ("production", "prod", "prd", "staging", "stage", "stg") or is_production_environment()
        except Exception:
            is_hardened = True

        allowed_private = False if is_hardened else (hostname in _get_allowed_private_hosts())

        # Resolve and validate all A/AAAA records
        try:
            infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise ConnectError(f"DNS resolution failed for '{hostname}': {exc}") from exc

        if not infos:
            raise ConnectError(f"No IP addresses found for '{hostname}'.")

        verified_ips: list[str] = []
        for info in infos:
            sockaddr = info[4]
            ip_str = sockaddr[0]
            try:
                ip = ipaddress.ip_address(ip_str)
            except ValueError as exc:
                raise ConnectError(f"Invalid IP address returned by DNS: '{ip_str}'") from exc

            if not allowed_private and _is_ip_forbidden(ip):
                raise ValueError(f"Destination resolves to forbidden address: {ip}")

            if ip_str not in verified_ips:
                verified_ips.append(ip_str)

        if not verified_ips:
            raise ConnectError(f"No valid IP addresses available for '{hostname}'.")

        # Connect directly to the verified IP literal, pinning the connection and preventing DNS rebinding.
        # TLS SNI and server certificate verification in start_tls continue to verify against `hostname`.
        if socket_options is None:
            socket_options = []
        source_address = None if local_address is None else (local_address, 0)
        exc_map = {
            socket.timeout: ConnectTimeout,
            OSError: ConnectError,
        }

        last_exc: Exception | None = None
        for verified_ip in verified_ips:
            address = (verified_ip, port)
            try:
                with map_exceptions(exc_map):
                    sock = socket.create_connection(
                        address,
                        timeout,
                        source_address=source_address,
                    )
                    for option in socket_options:
                        sock.setsockopt(*option)
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                return sync_backend.SyncStream(sock)
            except Exception as exc:
                last_exc = exc
                continue

        if last_exc is not None:
            raise last_exc
        raise ConnectError(f"Failed to connect to any resolved address for '{hostname}'.")


class SafeHTTPTransport:
    """httpx.HTTPTransport configured with SafeSyncBackend to eliminate DNS rebinding."""

    def __new__(cls, **kwargs: Any) -> Any:
        import httpx
        transport = httpx.HTTPTransport(**kwargs)
        transport._pool._network_backend = SafeSyncBackend()
        return transport


def _safe_request(
    client: Any,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    params: dict[str, str] | None = None,
    json: Any = None,
    max_redirects: int = MAX_REDIRECT_HOPS,
) -> Any:
    """Execute an HTTP request, manually validating every redirect destination.

    Enforces:
    - Destination validation against SSRF blocklist
    - Maximum hop limit
    - Stripping sensitive credentials (Authorization, x-api-key, api-key, params) on cross-origin redirects
    """
    current_method = method.upper()
    current_url = validate_redirect_target(url)
    current_headers = dict(headers)
    current_params = dict(params or {})
    current_json = json
    redirect_count = 0

    initial_parsed = urllib.parse.urlsplit(current_url)

    while True:
        resp = client.request(
            current_method,
            current_url,
            headers=current_headers,
            params=current_params if current_params else None,
            json=current_json,
        )

        if resp.status_code in (301, 302, 303, 307, 308):
            redirect_count += 1
            if redirect_count > max_redirects:
                raise ValueError(f"Too many redirects (exceeded limit of {max_redirects}).")

            location = resp.headers.get("Location")
            if not location:
                return resp

            next_url = urllib.parse.urljoin(current_url, location)
            # Validate every redirect destination against SSRF policy
            next_url = validate_redirect_target(next_url)

            # Prevent credentials from being forwarded to a different origin
            next_parsed = urllib.parse.urlsplit(next_url)
            same_origin = (
                initial_parsed.scheme.lower() == next_parsed.scheme.lower()
                and initial_parsed.hostname.lower() == next_parsed.hostname.lower()
                and initial_parsed.port == next_parsed.port
            )
            if not same_origin:
                # Strip credentials
                current_headers = {
                    k: v
                    for k, v in current_headers.items()
                    if k.lower() not in ("authorization", "x-api-key", "api-key")
                }
                current_params = {}

            if resp.status_code in (301, 302, 303):
                current_method = "GET"
                current_json = None
                current_params = {}

            current_url = next_url
            continue

        return resp


# ─── The probe itself ────────────────────────────────────────────────────────


def _probe_models_endpoint(
    spec: ProviderProbe,
    base_url: str,
    api_key: str,
    client: Any = None,
) -> tuple[int, str, Any]:
    """GET {base_url}{models_path}. Returns (status, body_text, response)."""
    import httpx

    url = f"{base_url.rstrip('/')}{spec.models_path}"
    headers, params = _auth_material(spec, api_key)
    timeout = httpx.Timeout(PROBE_TIMEOUT_SECONDS)
    if client is not None:
        response = _safe_request(client, "GET", url, headers=headers, params=params)
    else:
        with httpx.Client(transport=SafeHTTPTransport(), timeout=timeout, follow_redirects=False) as c:
            response = _safe_request(c, "GET", url, headers=headers, params=params)
    return response.status_code, _safe_text(response, api_key), response


def _probe_chat_endpoint(
    spec: ProviderProbe,
    base_url: str,
    api_key: str,
    model: str = "",
    client: Any = None,
) -> tuple[int, str, Any]:
    """POST {base_url}{chat_probe.path} with a 1-token completion."""
    import httpx

    assert spec.chat_probe is not None  # noqa: S101 — guarded by the caller
    url = f"{base_url.rstrip('/')}{spec.chat_probe.path}"
    headers, params = _auth_material(spec, api_key)
    headers["Content-Type"] = "application/json"
    payload = {
        "model": model or spec.chat_probe.model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": spec.chat_probe.max_tokens,
    }
    timeout = httpx.Timeout(PROBE_TIMEOUT_SECONDS)
    if client is not None:
        response = _safe_request(client, "POST", url, headers=headers, params=params, json=payload)
    else:
        with httpx.Client(transport=SafeHTTPTransport(), timeout=timeout, follow_redirects=False) as c:
            response = _safe_request(c, "POST", url, headers=headers, params=params, json=payload)
    return response.status_code, _safe_text(response, api_key), response


def probe_provider(provider_id: str, config: Any, client: Any = None) -> dict[str, Any]:
    """Test one provider key and return the ``data`` half of the envelope.

    Args:
        provider_id: the provider id (e.g. ``"openai"``).
        config: an object exposing ``api_key``, ``base_url`` and
            ``model_name`` (typically ``APIKeyConfig``).

    Returns:
        A dict with ``success``, ``message``, ``provider``, ``latency_ms``,
        ``reason`` and (when known) ``http_status`` / ``sample_models``.
        ``success`` reflects the *key* outcome; the caller decides the
        outer envelope flag from the *endpoint* outcome.
    """
    pid = provider_id.lower().strip()
    started = time.perf_counter()

    try:
        registry = probe_registry()
    except ProviderPolicyError as exc:
        logger.error("Provider probe registry unavailable: %s", exc)
        return _generic_failure(
            pid,
            f"The provider catalog could not be loaded, so the key could not be tested: {exc}",
            REASON_UNSUPPORTED,
            int((time.perf_counter() - started) * 1000),
        )

    spec = registry.get(pid)
    if spec is None:
        # The provider is not part of the deployed catalog. This is an honest
        # refusal — never a fabricated "success" and never the literal
        # "Unknown provider" string.
        return _generic_failure(
            pid,
            f"Provider '{pid}' is not part of the deployed provider catalog. "
            f"Supported providers: {', '.join(sorted(registry))}.",
            REASON_UNSUPPORTED,
            int((time.perf_counter() - started) * 1000),
        )

    api_key = (getattr(config, "api_key", "") or "").strip()
    if not api_key:
        return _envelope(
            spec,
            success=False,
            message=f"No API key was supplied for {spec.name}.",
            reason=REASON_INVALID_KEY,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    missing_env = [name for name in spec.requires if not os.environ.get(name, "").strip()]
    if missing_env:
        return _envelope(
            spec,
            success=False,
            message=(
                f"{spec.name} cannot be tested: the server is missing required "
                f"configuration ({', '.join(missing_env)}). Set it and retry."
            ),
            reason=REASON_UNSUPPORTED,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    base_url = _resolve_base_url(spec, getattr(config, "base_url", None))
    if base_url:
        # The probe is executed by the SERVER — an unchecked endpoint would be
        # a server-side request forgery vector.
        try:
            from services.api_key_store import validate_provider_base_url

            base_url = validate_provider_base_url(base_url)
        except ValueError as exc:
            return _envelope(
                spec,
                success=False,
                message=(
                    f"The endpoint configured for {spec.name} is not allowed: {exc} "
                    "Enter a public https:// base URL and retry."
                ),
                reason=REASON_UNSUPPORTED,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
    if not base_url:
        if spec.custom_endpoint:
            return _envelope(
                spec,
                success=False,
                message=(
                    f"No endpoint is configured for {spec.name}. Enter the provider's "
                    "base URL (for example https://api.example.com/v1) and retry."
                ),
                reason=REASON_UNSUPPORTED,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        return _envelope(
            spec,
            success=False,
            message=f"No endpoint is configured for {spec.name}.",
            reason=REASON_UNSUPPORTED,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    # ── Primary probe: the model-listing endpoint ─────────────────────────
    try:
        if client is not None:
            status, body, response = _probe_models_endpoint(spec, base_url, api_key, client=client)
        else:
            status, body, response = _probe_models_endpoint(spec, base_url, api_key)
    except Exception as exc:  # noqa: BLE001 — transport failures are results
        logger.info("Provider probe transport failure for %s: %s", pid, exc)
        return _envelope(
            spec,
            success=False,
            message=f"Could not reach {spec.name} at {base_url}: {exc}",
            reason=REASON_NETWORK,
            latency_ms=int((time.perf_counter() - started) * 1000),
            base_url=base_url,
        )

    # Defence in depth: never let a credential reach the client, even if the
    # upstream body echoes it back.
    body = body.replace(api_key, "***")

    if status == 200:
        try:
            payload = response.json()
        except Exception:  # noqa: BLE001 — a non-JSON 200 is not a model listing
            payload = None
        if _looks_like_model_list(payload):
            model_names = _extract_model_names(payload)
            if spec.models_listing_public:
                # The listing is PUBLIC: a 200 proves the endpoint is alive, but
                # NOT that the key is valid. The verdict comes from the
                # authenticated chat probe below.
                reason = REASON_UNSUPPORTED
                body = (
                    "the model-listing endpoint is public and does not validate "
                    "the key"
                )
            else:
                detail = f" — {len(model_names)} models listed" if model_names else ""
                return _envelope(
                    spec,
                    success=True,
                    message=f"{spec.name} API key is valid{detail}",
                    reason=REASON_OK,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    base_url=base_url,
                    http_status=status,
                    sample_models=model_names,
                )
        else:
            # HTTP 200 but the endpoint did not answer with a model listing — it
            # does not implement the probe. Never report this as a success.
            reason = REASON_UNSUPPORTED
            body = body.replace(api_key, "***")
            body = (body or "")[:200] or "the endpoint did not return a model listing"

    else:
        reason = _classify_status(status, body)

    # ── Fallback probe: a minimal chat completion ────────────────────────
    # This is the AUTHENTICATED probe. For providers whose model listing is
    # public it is the ONLY probe that can decide whether the key is valid.
    chat_model = (getattr(config, "model_name", "") or "").strip()
    chat_probe = spec.chat_probe
    if chat_probe is not None and not chat_probe.model and not chat_model:
        # A custom endpoint without a model cannot run the chat fallback.
        chat_probe = None
    if reason == REASON_UNSUPPORTED and chat_probe is not None:
        try:
            if client is not None:
                chat_status, chat_body, chat_response = _probe_chat_endpoint(
                    spec, base_url, api_key, chat_model, client=client
                )
            else:
                chat_status, chat_body, chat_response = _probe_chat_endpoint(
                    spec, base_url, api_key, chat_model
                )
        except Exception as exc:  # noqa: BLE001
            logger.info("Provider chat probe transport failure for %s: %s", pid, exc)
            return _envelope(
                spec,
                success=False,
                message=(
                    f"{spec.name} does not expose a model-listing endpoint "
                    f"(HTTP {status}) and the fallback chat probe could not reach it: {exc}"
                ),
                reason=REASON_NETWORK,
                latency_ms=int((time.perf_counter() - started) * 1000),
                base_url=base_url,
                http_status=status,
            )

        if chat_status == 200:
            try:
                chat_payload = chat_response.json()
            except Exception:  # noqa: BLE001 — a non-JSON 200 is not a chat completion
                chat_payload = None
            if isinstance(chat_payload, dict) and "error" not in chat_payload:
                if spec.models_listing_public:
                    return _envelope(
                        spec,
                        success=True,
                        message=(
                            f"{spec.name} API key is valid — the model-listing "
                            "endpoint is public, the authenticated chat probe succeeded."
                        ),
                        reason=REASON_OK,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        base_url=base_url,
                        http_status=chat_status,
                        probe_kind="chat",
                    )
                return _envelope(
                    spec,
                    success=True,
                    message=(
                        f"{spec.name} API key is valid — the model-listing endpoint is "
                        f"not implemented (HTTP {status}), the fallback chat probe succeeded."
                    ),
                    reason=REASON_OK,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    base_url=base_url,
                    http_status=chat_status,
                    probe_kind="chat",
                )
            # HTTP 200 without a JSON chat completion — the endpoint does not
            # implement the probe. Never report this as a success.
            chat_status_reason = REASON_UNSUPPORTED
            chat_body = (
                "the chat endpoint answered HTTP 200 but not with a JSON chat completion"
            )
        else:
            chat_status_reason = _classify_status(chat_status, chat_body)

        chat_body = chat_body.replace(api_key, "***")
        if spec.models_listing_public and chat_status_reason == REASON_UNSUPPORTED:
            chat_status_reason = REASON_INVALID_KEY
        return _envelope(
            spec,
            success=False,
            message=(
                f"{spec.name} returned HTTP {status} for the model-listing endpoint "
                f"and HTTP {chat_status} for the fallback chat probe: {chat_body[:200]}"
            ),
            reason=chat_status_reason,
            latency_ms=int((time.perf_counter() - started) * 1000),
            base_url=base_url,
            http_status=chat_status,
            probe_kind="chat",
        )

    failure_message = f"{spec.name} returned HTTP {status}: {body[:200]}"
    if spec.custom_endpoint:
        if not chat_model and reason == REASON_UNSUPPORTED:
            failure_message = (
                f"{spec.name} returned HTTP {status}: {body[:120]} — this endpoint does "
                "not implement a model listing. Enter the model id to use and retry "
                "(it is then validated through a minimal chat completion)."
            )
        else:
            failure_message = (
                f"{failure_message} — check the base URL and the model id for this "
                "custom endpoint."
            )

    return _envelope(
        spec,
        success=False,
        message=failure_message,
        reason=reason,
        latency_ms=int((time.perf_counter() - started) * 1000),
        base_url=base_url,
        http_status=status,
    )


def probe_message_is_honest(message: str) -> bool:
    """True when ``message`` does not contain the forbidden fake-success text."""
    return _FORBIDDEN_PHRASE not in message.lower()


__all__ = [
    "AUTH_SCHEME_BEARER",
    "AUTH_SCHEME_QUERY_KEY",
    "AUTH_SCHEME_X_API_KEY",
    "BYOK_SURFACE",
    "ChatProbe",
    "ProviderProbe",
    "REASON_INVALID_KEY",
    "REASON_MODEL_RETIRED",
    "REASON_NETWORK",
    "REASON_OK",
    "REASON_RATE_LIMITED",
    "REASON_UNSUPPORTED",
    "VALID_REASONS",
    "build_probe_registry",
    "invalidate_probe_cache",
    "probe_message_is_honest",
    "probe_provider",
    "probe_registry",
]
