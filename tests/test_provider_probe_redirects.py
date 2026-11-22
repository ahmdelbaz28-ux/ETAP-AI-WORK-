"""tests/test_provider_probe_redirects.py — Focused tests for Provider Probe redirect SSRF protection."""

from types import SimpleNamespace

import httpx
import pytest

from services.provider_probe import (
    REASON_NETWORK,
    REASON_OK,
    ChatProbe,
    ProviderProbe,
    _safe_request,
    probe_provider,
    validate_redirect_target,
)


def test_validate_redirect_target_rejects_loopback_and_metadata():
    # Loopback IP and hostnames
    with pytest.raises(ValueError, match="forbidden address|blocked host"):
        validate_redirect_target("http://127.0.0.1:8000/models")
    with pytest.raises(ValueError, match="forbidden address|blocked host"):
        validate_redirect_target("http://localhost:8000/models")
    with pytest.raises(ValueError, match="forbidden address|blocked host"):
        validate_redirect_target("http://0.0.0.0:8000/models")

    # Cloud metadata
    with pytest.raises(ValueError, match="forbidden address|blocked host"):
        validate_redirect_target("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(ValueError, match="forbidden address|blocked host"):
        validate_redirect_target("http://metadata.google.internal/computeMetadata/v1/")
    with pytest.raises(ValueError, match="forbidden address|blocked host"):
        validate_redirect_target("http://[fd00:ec2::254]/latest/meta-data/")

    # Private IP ranges (RFC 1918)
    with pytest.raises(ValueError, match="forbidden address"):
        validate_redirect_target("http://10.0.0.1/models")
    with pytest.raises(ValueError, match="forbidden address"):
        validate_redirect_target("http://192.168.1.1/models")
    with pytest.raises(ValueError, match="forbidden address"):
        validate_redirect_target("http://172.16.0.1/models")

    # IPv4-mapped IPv6 forms
    with pytest.raises(ValueError, match="forbidden address"):
        validate_redirect_target("http://[::ffff:127.0.0.1]/models")
    with pytest.raises(ValueError, match="forbidden address"):
        validate_redirect_target("http://[::ffff:169.254.169.254]/models")
    with pytest.raises(ValueError, match="forbidden address"):
        validate_redirect_target("http://[::ffff:10.0.0.1]/models")


def test_safe_request_blocks_redirect_to_metadata_mocked():
    # Mock transport that returns a 302 redirect to metadata IP
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, json={"data": [{"id": "model-1"}]})

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)

    with pytest.raises(ValueError, match="forbidden address"):
        _safe_request(
            client,
            "GET",
            "https://api.openai.com/v1/models",
            headers={"Authorization": "Bearer sk-test"},
        )


def test_safe_request_blocks_redirect_to_loopback_mocked():
    # Mock transport redirecting to localhost
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1:8000/internal"})

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)

    with pytest.raises(ValueError, match="forbidden address|blocked host"):
        _safe_request(
            client,
            "GET",
            "https://api.openai.com/v1/models",
            headers={"Authorization": "Bearer sk-test"},
        )


def test_safe_request_redirect_hop_limit():
    # Endless redirect loop
    def handler(request: httpx.Request) -> httpx.Response:
        hop = int(request.url.params.get("hop", "0"))
        return httpx.Response(302, headers={"Location": f"https://api.openai.com/v1/models?hop={hop+1}"})

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)

    with pytest.raises(ValueError, match="Too many redirects"):
        _safe_request(
            client,
            "GET",
            "https://api.openai.com/v1/models?hop=0",
            headers={"Authorization": "Bearer sk-test"},
            max_redirects=3,
        )


def test_safe_request_drops_credentials_on_cross_origin_redirect():
    captured_headers = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_headers[request.url.host] = dict(request.headers)
        if request.url.host == "93.184.216.34":
            return httpx.Response(200, json={"data": [{"id": "gpt-4o"}]})
        return httpx.Response(302, headers={"Location": "https://93.184.216.34/models"})

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)

    resp = _safe_request(
        client,
        "GET",
        "https://104.18.26.120/v1/models",
        headers={"Authorization": "Bearer sk-secret", "x-api-key": "secret-key"},
    )
    assert resp.status_code == 200
    assert "104.18.26.120" in captured_headers
    assert captured_headers["104.18.26.120"].get("authorization") == "Bearer sk-secret"

    # Cross-origin redirect destination MUST NOT have received credentials
    assert "93.184.216.34" in captured_headers
    assert "authorization" not in captured_headers["93.184.216.34"]
    assert "x-api-key" not in captured_headers["93.184.216.34"]


def test_probe_provider_safely_handles_ssrf_attempt():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/creds"})

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)

    config = SimpleNamespace(api_key="sk-test", base_url="https://api.openai.com/v1", model_name="gpt-4o")
    result = probe_provider("openai", config, client=client)

    assert result["success"] is False
    assert result["reason"] == REASON_NETWORK
    assert "forbidden address" in result["message"] or "Redirect" in result["message"]


def test_safe_sync_backend_dns_rebinding_attack_prevented(monkeypatch):
    """Simulate DNS Rebinding: First lookup is public, second lookup (at connect time) is private.
    Proves that the actual connection is inspected and private IP is blocked before connection."""
    from services.provider_probe import SafeSyncBackend

    backend = SafeSyncBackend()

    # Pre-flight would have seen public IP (e.g. 93.184.216.34)
    # At connect_tcp time, attacker DNS changes to 127.0.0.1 or 169.254.169.254
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, proto=0: [
            (2, 1, 6, "", ("169.254.169.254", port)),
        ],
    )

    with pytest.raises(ValueError, match="forbidden address"):
        backend.connect_tcp("rebound.attacker.com", 443)


def test_allowed_private_hosts_admin_allowlist(monkeypatch):
    """Admin allowlist PROVIDER_PROBE_ALLOWED_PRIVATE_HOSTS permits specific company hosts,
    while unlisted private hosts and generic env bypasses are rejected."""
    monkeypatch.setenv("PROVIDER_PROBE_ALLOWED_PRIVATE_HOSTS", "ollama.corp.internal, vllm.localnet")

    # Allowed host passes validation
    assert validate_redirect_target("http://ollama.corp.internal:11434/api/tags") == "http://ollama.corp.internal:11434/api/tags"
    assert validate_redirect_target("http://vllm.localnet/models") == "http://vllm.localnet/models"

    # Unlisted host is rejected even if private env flag is set
    monkeypatch.setenv("PROVIDER_BASE_URL_ALLOW_PRIVATE", "true")
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, proto=0: [
            (2, 1, 6, "", ("10.0.0.5", 80)),
        ],
    )
    with pytest.raises(ValueError, match="forbidden address"):
        validate_redirect_target("http://unlisted.internal/models")


def test_safe_sync_backend_blocks_all_aaaa_if_any_is_private(monkeypatch):
    """If dual-stack DNS returns a public IPv4 but a private IPv6 (or vice versa), connection must be blocked."""
    from services.provider_probe import SafeSyncBackend

    backend = SafeSyncBackend()
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda host, port, proto=0: [
            (2, 1, 6, "", ("93.184.216.34", port)),
            (10, 1, 6, "", ("::ffff:127.0.0.1", port)),
        ],
    )

    with pytest.raises(ValueError, match="forbidden address"):
        backend.connect_tcp("dualstack.attacker.com", 443)

