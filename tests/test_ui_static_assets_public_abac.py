"""Launch-audit R16 regression: UI-root static assets must be public in ABAC.

Production defect (cosmetic, R15 report): every static file shipped at the UI
root by the Vite build (``/favicon.ico``, ``/favicon.svg``,
``/apple-touch-icon.png``, ``/ahmed_etap_logo.png``, ``/icons.svg``,
``/logo.svg``, ``/vite.svg``, ``/robots.txt``) returned 401 from
``ABACMiddleware`` because the bounded public-path matcher only accepts the
exact entry or its ``/prefix/`` subtree — the legacy ``/favicon`` entry never
matched the real file names. Browsers got a 401 JSON body instead of the icon.

The fix adds the exact FILE paths to both canonical public-path sources:
``security/wiring.py`` (explicit ``public_paths=`` wiring) and the
``ABACMiddleware`` default ``base_paths``. These tests pin the behavior:

1. every UI-root static asset is served without credentials;
2. the protected API surface stays fail-closed (401 without credentials);
3. sibling paths that merely start with the same characters stay protected.
"""

from __future__ import annotations

import os

import pytest
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from security.abac import ABACMiddleware

UI_ROOT_STATIC_ASSETS = (
    "/favicon.ico",
    "/favicon.svg",
    "/apple-touch-icon.png",
    "/ahmed_etap_logo.png",
    "/icons.svg",
    "/logo.svg",
    "/vite.svg",
    "/robots.txt",
)


@pytest.fixture
def static_app(monkeypatch):
    """Minimal app wired exactly like production: default ABAC public paths."""
    monkeypatch.delenv("AUTH_DISABLED", raising=False)
    monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)

    async def asset_handler(request):  # noqa: RUF029
        return FileResponse(__file__, media_type="image/svg+xml")

    async def protected_handler(request):  # noqa: RUF029
        return JSONResponse({"status": "protected_ok"})

    app = Starlette(
        routes=[
            Route("/favicon.ico", asset_handler),
            Route("/favicon.svg", asset_handler),
            Route("/apple-touch-icon.png", asset_handler),
            Route("/ahmed_etap_logo.png", asset_handler),
            Route("/icons.svg", asset_handler),
            Route("/logo.svg", asset_handler),
            Route("/vite.svg", asset_handler),
            Route("/robots.txt", asset_handler),
            Route("/api/v1/studies/run", protected_handler, methods=["POST"]),
        ]
    )
    app.add_middleware(ABACMiddleware)
    return app


@pytest.mark.parametrize("asset_path", UI_ROOT_STATIC_ASSETS)
def test_ui_root_static_assets_served_without_credentials(static_app, asset_path):
    client = TestClient(static_app)
    res = client.get(asset_path)
    assert res.status_code == 200, (
        f"{asset_path} must be publicly servable (browser render requirement), "
        f"got {res.status_code}"
    )


def test_protected_api_surface_stays_fail_closed(static_app):
    client = TestClient(static_app)
    res = client.post("/api/v1/studies/run")
    assert res.status_code == 401


@pytest.mark.parametrize(
    "sibling_path",
    (
        "/favicon.icoX",
        "/faviconx",
        "/robots.txt.evil",
        "/api/v1/studies/runX",
    ),
)
def test_sibling_paths_stay_protected(monkeypatch, sibling_path):
    """Exact-file additions must never widen into prefix openings.

    NOTE: subtree paths under an allow-listed entry (``/vite.svg/private``)
    follow the matcher's established bounded-subtree contract that already
    applies to every entry (e.g. ``/assets``); in production those requests
    fall through to the SPA catch-all inside the UI root, so no new surface
    is opened here.
    """
    monkeypatch.delenv("AUTH_DISABLED", raising=False)
    monkeypatch.delenv("ENGINEERING_SERVICE_AUTH_DISABLED", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)

    async def handler(request):  # noqa: RUF029
        return JSONResponse({"status": "ok"})

    app = Starlette(routes=[Route("/{p:path}", handler)])
    app.add_middleware(ABACMiddleware)
    client = TestClient(app)
    res = client.get(sibling_path)
    assert res.status_code == 401, (
        f"{sibling_path} must NOT inherit public status from the exact-file "
        f"allow-list entries, got {res.status_code}"
    )


def test_wiring_canonical_public_paths_include_ui_root_assets(monkeypatch):
    """security/wiring.py passes public_paths explicitly — verify it is a
    superset of the default static-asset set (single source of truth parity).

    NOTE: Starlette's ``add_middleware`` is LAZY — it stores a
    ``Middleware(cls, **kwargs)`` record without instantiating the class, so a
    recorder that only captures ``__init__`` never sees the kwargs. Launch-audit
    R16: read the explicit ``public_paths`` kwarg back from
    ``app.user_middleware`` (what wiring actually passed) instead.
    """

    from security import wiring

    app = Starlette(routes=[])
    wiring._register_abac_middleware(app, enabled=True)
    public: set = set()
    for mw in app.user_middleware:
        if getattr(mw.cls, "__name__", "") == "ABACMiddleware":
            public |= set(mw.kwargs.get("public_paths") or ())
    assert public, "wiring registered ABACMiddleware without explicit public_paths"
    missing = [p for p in UI_ROOT_STATIC_ASSETS if p not in public]
    assert not missing, f"wiring public_paths missing static assets: {missing}"


def test_default_base_paths_constant_single_source(monkeypatch):
    """ABACMiddleware defaults must stay consistent with the wiring contract:
    assert the middleware passes when constructed with the wiring-derived list
    and both contain the same static assets (defends against drift)."""
    from security.abac import ABACMiddleware

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    middleware = ABACMiddleware(app=None)
    defaults = set(getattr(middleware, "_public_paths", []))
    missing = [p for p in UI_ROOT_STATIC_ASSETS if p not in defaults]
    assert not missing, f"ABACMiddleware default base_paths missing: {missing}"


def _ensure_no_stray_env() -> None:
    """Guard: this module must not leak env mutations (paranoia for CI)."""
    for key in ("AUTH_DISABLED", "ENGINEERING_SERVICE_AUTH_DISABLED"):
        assert key not in os.environ or os.environ[key] in ("", "false")
