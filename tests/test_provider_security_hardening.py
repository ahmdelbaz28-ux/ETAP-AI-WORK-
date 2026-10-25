"""
tests/test_provider_security_hardening.py — provider credentials stay put.

Guards the phase-4 hardening of the provider subsystem:

  * the browser must NOT attach the plaintext provider key (``x-active-key``)
    to every backend request any more;
  * the vision API key must travel in the JSON BODY, never in a query string;
  * the backend must keep accepting the legacy ``x-active-*`` headers so older
    clients keep working.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
UI_API = REPO_ROOT / "ui" / "src" / "lib" / "api.ts"
API_ROUTES = REPO_ROOT / "api" / "routes.py"
PROVIDER_KEYS = REPO_ROOT / "ui" / "src" / "lib" / "provider-keys.ts"


def test_ui_api_client_does_not_attach_the_provider_key_to_every_request():
    source = UI_API.read_text(encoding="utf-8")

    assert "buildProviderHeaders" not in source, (
        "ui/src/lib/api.ts must not build x-active-key headers for every request"
    )
    assert '"x-active-key"' not in source
    assert "getCachedSettings" not in source, (
        "the generic request() path must not read the provider settings cache"
    )


def test_vision_key_is_sent_in_the_body_not_the_query_string():
    source = UI_API.read_text(encoding="utf-8")

    block = source.split("export async function saveVisionKey")[1].split("export async")[0]

    # The key travels in the JSON body...
    assert "api_key: apiKey" in block
    assert "body: JSON.stringify(" in block
    # ...and never in a query string.
    assert "URLSearchParams" not in block
    assert "params.set" not in block
    assert "?${" not in block
    assert "`?" not in block

    # The body-based save must exist, mirroring provider-keys.ts.
    reference = PROVIDER_KEYS.read_text(encoding="utf-8")
    assert "api_key: input.api_key" in reference
    assert "body: JSON.stringify(" in reference


def test_backend_still_accepts_the_legacy_active_headers():
    """Older clients keep working — the headers are still read server-side."""
    source = API_ROUTES.read_text(encoding="utf-8")

    for header in ("x-active-key", "x-active-provider", "x-active-url", "x-active-model"):
        assert header in source, (
            f"the backend must keep reading the legacy '{header}' header "
            "(compatibility with older clients)"
        )


def test_byok_chat_headers_are_the_only_transport_for_a_provider_key():
    """The chat path uses its own, narrowly scoped BYOK headers."""
    source = (REPO_ROOT / "ui" / "src" / "lib" / "llm-chat.ts").read_text(encoding="utf-8")
    assert '"X-User-LLM-Key"' in source
    assert '"X-User-LLM-Provider"' in source
    assert '"x-active-key"' not in source
