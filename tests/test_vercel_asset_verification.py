"""
tests/test_vercel_asset_verification.py — Fail-Closed Vercel Live Alias Bundle Verification Tests.

Validates that verify_live_alias_bundle in scripts/deploy_staging_vercel.py is strictly fail-closed:
- Exact matching live bundle: PASS (alias_serves_fresh_bundle: True)
- Live asset HTTP 404: FAIL (alias_serves_fresh_bundle: False)
- Live asset hash mismatch: FAIL (alias_serves_fresh_bundle: False)
- Missing script reference in HTML: FAIL (alias_serves_fresh_bundle: False)
- Referenced asset absent from local manifest: FAIL (alias_serves_fresh_bundle: False)
- Live alias returning non-200 (HTTP 500): FAIL (alias_serves_fresh_bundle: False)
"""

from __future__ import annotations

import hashlib
import httpx
import pytest

from scripts.deploy_staging_vercel import STAGING_URL, verify_live_alias_bundle


def test_exact_matching_live_bundle_passes():
    """Verify exact matching live bundle passes with alias_serves_fresh_bundle: True."""
    js_content = b"console.log('fresh staging bundle');"
    js_sha = hashlib.sha256(js_content).hexdigest()
    html_content = f'<!DOCTYPE html><html><head><script type="module" src="/assets/index-abc12345.js"></script></head><body></body></html>'.encode("utf-8")

    asset_hashes = {
        "index.html": {"sha256": hashlib.sha256(html_content).hexdigest(), "size_bytes": len(html_content)},
        "assets/index-abc12345.js": {"sha256": js_sha, "size_bytes": len(js_content)},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL(STAGING_URL):
            return httpx.Response(200, content=html_content)
        elif request.url == httpx.URL(f"{STAGING_URL}/assets/index-abc12345.js"):
            return httpx.Response(200, content=js_content)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = verify_live_alias_bundle(asset_hashes, client=client)

    assert res["status_code"] == 200
    assert res["primary_js_asset"] == "assets/index-abc12345.js"
    assert res["primary_js_matched"] is True
    assert res["alias_serves_fresh_bundle"] is True
    assert res["local_primary_js_sha256"] == js_sha
    assert res["live_primary_js_sha256"] == js_sha


def test_live_asset_http_404_fails():
    """Verify live asset HTTP 404 returns alias_serves_fresh_bundle: False."""
    html_content = b'<!DOCTYPE html><html><head><script type="module" src="/assets/index-missing.js"></script></head></html>'
    asset_hashes = {
        "index.html": {"sha256": "dummy", "size_bytes": len(html_content)},
        "assets/index-missing.js": {"sha256": "expected_sha_123", "size_bytes": 100},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL(STAGING_URL):
            return httpx.Response(200, content=html_content)
        return httpx.Response(404, text="Not Found")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = verify_live_alias_bundle(asset_hashes, client=client)

    assert res["status_code"] == 404
    assert res["primary_js_matched"] is False
    assert res["alias_serves_fresh_bundle"] is False
    assert "returned HTTP 404" in res.get("error", "")


def test_live_asset_hash_mismatch_fails():
    """Verify live asset hash mismatch returns alias_serves_fresh_bundle: False."""
    html_content = b'<!DOCTYPE html><html><head><script type="module" src="/assets/index-mismatch.js"></script></head></html>'
    local_js_content = b"expected content"
    local_js_sha = hashlib.sha256(local_js_content).hexdigest()

    live_js_content = b"stale or different content"
    live_js_sha = hashlib.sha256(live_js_content).hexdigest()

    asset_hashes = {
        "index.html": {"sha256": "dummy", "size_bytes": len(html_content)},
        "assets/index-mismatch.js": {"sha256": local_js_sha, "size_bytes": len(local_js_content)},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL(STAGING_URL):
            return httpx.Response(200, content=html_content)
        elif request.url == httpx.URL(f"{STAGING_URL}/assets/index-mismatch.js"):
            return httpx.Response(200, content=live_js_content)
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = verify_live_alias_bundle(asset_hashes, client=client)

    assert res["status_code"] == 200
    assert res["primary_js_matched"] is False
    assert res["alias_serves_fresh_bundle"] is False
    assert res["local_primary_js_sha256"] == local_js_sha
    assert res["live_primary_js_sha256"] == live_js_sha


def test_missing_script_reference_in_html_fails():
    """Verify HTML lacking a primary script tag returns alias_serves_fresh_bundle: False."""
    html_content = b"<!DOCTYPE html><html><head><title>No Scripts</title></head><body><h1>Empty</h1></body></html>"
    asset_hashes = {
        "index.html": {"sha256": "dummy", "size_bytes": len(html_content)},
        "assets/index-something.js": {"sha256": "dummy_sha", "size_bytes": 50},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=html_content)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = verify_live_alias_bundle(asset_hashes, client=client)

    assert res["status_code"] == 200
    assert res["primary_js_matched"] is False
    assert res["alias_serves_fresh_bundle"] is False
    assert "No primary JavaScript asset referenced in live HTML" in res.get("error", "")


def test_referenced_asset_absent_from_local_manifest_fails():
    """Verify live HTML script referencing an asset not in the local manifest fails."""
    html_content = b'<!DOCTYPE html><html><head><script type="module" src="/assets/index-foreign.js"></script></head></html>'
    asset_hashes = {
        "index.html": {"sha256": "dummy", "size_bytes": len(html_content)},
        "assets/index-local-only.js": {"sha256": "local_sha", "size_bytes": 100},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=html_content)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = verify_live_alias_bundle(asset_hashes, client=client)

    assert res["status_code"] == 200
    assert res["primary_js_matched"] is False
    assert res["alias_serves_fresh_bundle"] is False
    assert "not found in freshly generated local manifest" in res.get("error", "")


def test_live_alias_non_200_fails():
    """Verify live alias returning HTTP 500 fails closed."""
    asset_hashes = {
        "index.html": {"sha256": "dummy", "size_bytes": 10},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Internal Server Error")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = verify_live_alias_bundle(asset_hashes, client=client)

    assert res["status_code"] == 500
    assert res["primary_js_matched"] is False
    assert res["alias_serves_fresh_bundle"] is False
    assert "returned HTTP 500" in res.get("error", "")
