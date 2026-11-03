"""tests/test_provider_probe_redirects.py — Focused tests for Provider Probe redirect SSRF protection."""

import httpx
import pytest
from types import SimpleNamespace

from services.provider_probe import (
    validate_redirect_target,
    _safe_request,
    probe_provider,
    ProviderProbe,
    ChatProbe,
    REASON_NETWORK,
    REASON_OK,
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
