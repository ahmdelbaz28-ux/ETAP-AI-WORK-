"""
api/providers.py — Provider catalog endpoint.

The catalog is the **single source of truth for the UI**: which providers
exist, their display name, their endpoint, their current models and how their
key is tested.  It is derived from ``config/llm-provider-policy.json`` — the
same document the key store and the probe registry read — so the UI can never
offer a provider the backend does not support, and never hide one it does.

Endpoint:
    GET /api/v1/providers/catalog
    → {
        "success": true,
        "data": {
          "providers": [
            {
              "id": "openai",
              "name": "OpenAI",
              "api_type": "openai",
              "base_url": "https://api.openai.com/v1",
              "default_model": "gpt-5.5",
              "models": ["gpt-5.5", ...],
              "probe": { "auth_scheme": "bearer", "models_path": "/models", ... },
              "docs_url": "https://platform.openai.com/api-keys",
              "surfaces": ["chat_stream", "edge_gateway", "mastra", "byok"]
            }
          ]
        }
      }

No credential, no key material and no environment value ever appears in the
response — only names, URLs and model identifiers.
"""

from __future__ import annotations

import logging
from typing import Any

try:
    from typing import Annotated
except ImportError:
    from typing_extensions import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from api.dependencies import get_api_key
from integrations.provider_policy import ProviderPolicyError, provider_catalog

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/providers", tags=["providers"])

ApiKeyDep = Annotated[str, Depends(get_api_key)]


@router.get("/catalog")
async def get_provider_catalog(
    _: ApiKeyDep,
) -> JSONResponse:
    """Return the provider catalog (no secrets).

    Fails closed: if the policy document cannot be read the endpoint answers
    ``503`` with an explicit message instead of an empty (or invented) list.
    """
    try:
        providers: list[dict[str, Any]] = provider_catalog()
    except ProviderPolicyError as exc:
        logger.error("Provider catalog unavailable: %s", exc)
        return JSONResponse(
            status_code=503,
            content={
                "success": False,
                "error": "catalog_unavailable",
                "message": (
                    "The provider catalog could not be loaded from "
                    "config/llm-provider-policy.json. The service is not "
                    "configured correctly."
                ),
            },
        )

    return JSONResponse(content={"success": True, "data": {"providers": providers}})


__all__ = ["router", "validate_provider_endpoint"]


async def validate_provider_endpoint(url: str) -> str:
    """Validate and DNS-pin a custom provider endpoint URL via AsyncSSRFGuard."""
    from security.ssrf_guard import validate_outbound_url

    resolved = await validate_outbound_url(url)
    return resolved.literal_url
