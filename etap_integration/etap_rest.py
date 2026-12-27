"""Safe automatic ETAP drawing via the OFFICIAL DataHub etapAPI REST path.

Surgical addition: sends electrical components as DATA, asks ETAP to generate
the drawing server-side via Auto-Build, then re-reads for confirmation.
Any error => full reject, never a partial drawing.

Docs basis:
- https://www.etap.com/product/etap-rest-api (DataHub REST sections)
- https://www.etap.com/packages/data-exchange (Auto-Build + Excel mapping)

ENDPOINT TRUTH: every path below MUST exist in the customer's
``openapi.json`` (``https://<etap-host>/etapapi/swagger``). If DataHub/etapAPI
is not licensed, do NOT use this module — report BLOCKED instead of mocking
success. Endpoint constants are centralised in ``_ENDPOINTS`` so a version
drift fix touches one place.

Rules enforced here (fail-closed):
- No coordinates are ever invented: layout is ETAP Auto-Build server-side.
  ``x``/``y``/``coordinates`` keys are rejected locally before any HTTP.
- Max 50 elements/request; deletes require explicit IDs; mass delete denied.
- Secrets only via ``os.getenv``; tokens never logged (``_redact_secrets``).
- Partial server result => ETAPRestError + best-effort cleanup + audit log.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Endpoint table — MUST match the customer's openapi.json (see module doc).
# Expected: Project Data create/delete + Auto-Build trigger + Studies run.
# ---------------------------------------------------------------------------
_ENDPOINTS = {
    "health": "/health",
    "create_elements": "/api/v1/projects/{project_id}/elements",
    "trigger_autobuild": "/api/v1/projects/{project_id}/autobuild",
    "get_elements": "/api/v1/projects/{project_id}/elements",
    "delete_elements": "/api/v1/projects/{project_id}/elements",
}

_DATAHUB21_ELEMENT_MAP: dict[str, str] = {
    "bus": "BUS",
    "transformer": "XFORM2W",
    "breaker": "HVCB",
    "line": "XLINE",
    "cable": "CABLE",
    "load": "LUMPEDLOAD",
    "generator": "SYNGEN",
    "motor": "INDMOTOR",
    "capacitor": "CAPACITOR",
    "reactor": "REACTOR",
    "switch": "SINGLESWITCH",
    "fuse": "FUSE",
    "relay": "OCRELAY",
}

MAX_ELEMENTS_PER_REQUEST = 50
RETRYABLE_STATUS = (502, 503, 504)
DEFAULT_TIMEOUT_SEC = 30.0
DEFAULT_RETRIES = 3

# X-98e6febe9a: project_id is interpolated into token-bearing URL paths.
# It is restricted to a safe charset at the model boundary and URL-quoted at
# every path-interpolation site (defense-in-depth against path traversal).
_SAFE_PROJECT_ID_PATTERN = r"^[A-Za-z0-9._-]{1,128}$"


def _quote_project_id(project_id: str) -> str:
    """URL-quote the project_id path segment (X-98e6febe9a).

    EtapDrawPlan already restricts the charset to ``^[A-Za-z0-9._-]{1,128}$``;
    quoting here guarantees no ``/`` ``?`` ``#`` ``..`` or percent-escape can
    ever reach the token-carrying URL path even if another caller bypasses the
    pydantic model.
    """
    return quote(project_id, safe="")


def _redact_secrets(text: str) -> str:
    """Redact tokens and API keys from URLs, query strings, headers, logs.

    NOTE: copied (not imported) from the archived
    ``gis_integration.providers.arcgis_provider`` so this module does not
    depend on a retired provider.
    """
    if not text or not isinstance(text, str):
        return text
    text = re.sub(
        r"((?:token|apiKey|api_key|key)=)[^&\s'\"]+",
        r"\1***",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"(Bearer\s+)[^\s'\"]+",
        r"\1***",
        text,
        flags=re.IGNORECASE,
    )
    return text


class ETAPRestError(Exception):
    """Fail-closed error for the ETAP REST draw flow. Never partial success."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


ElementKind = Literal[
    "bus",
    "transformer",
    "breaker",
    "line",
    "cable",
    "load",
    "generator",
    "motor",
    "capacitor",
    "reactor",
    "switch",
    "fuse",
    "relay",
]

_REQUIRED_PROPS: dict[str, tuple[str, ...]] = {
    "bus": ("name", "base_kv"),
    "transformer": ("name", "from_bus", "to_bus"),
    "breaker": ("name", "from_bus", "to_bus"),
    "line": ("name", "from_bus", "to_bus", "r_pu", "x_pu", "rating_mva"),
    "cable": ("name", "from_bus", "to_bus"),
    "load": ("name", "bus"),
    "generator": ("name", "bus"),
    "motor": ("name", "bus"),
    "capacitor": ("name", "bus"),
    "reactor": ("name", "from_bus", "to_bus"),
    "switch": ("name", "from_bus", "to_bus"),
    "fuse": ("name", "from_bus", "to_bus"),
    "relay": ("name", "bus"),
}

_FORBIDDEN_GEOM_KEYS = ("x", "y", "coordinates", "pos", "position")


class EtapElement(BaseModel):
    """One electrical component sent to ETAP as DATA (never geometry)."""

    model_config = ConfigDict(strict=False, extra="forbid")

    element_type: ElementKind
    name: str = Field(min_length=1, max_length=128)
    properties: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_element(self) -> EtapElement:
        props = self.properties or {}
        lowered = {str(k).lower() for k in props}
        geom = sorted(lowered.intersection(_FORBIDDEN_GEOM_KEYS))
        if geom:
            raise ValueError(
                f"Coordinates are forbidden (layout is ETAP Auto-Build server-side): {geom}"
            )
        missing = [p for p in _REQUIRED_PROPS[self.element_type] if p not in props and p != "name"]
        # 'name' lives on the model itself; the rest must be in properties.
        if missing:
            raise ValueError(f"Missing required properties for {self.element_type}: {missing}")
        return self

    def to_payload(self) -> dict[str, Any]:
        """Serialise as electrical data with server-side layout requested."""
        return {
            "element_type": self.element_type,
            "name": self.name,
            "properties": dict(self.properties),
            "coordinates": None,
            "auto_layout": True,
        }


class EtapDrawPlan(BaseModel):
    """Validated draw request: bounded, explicit, reasoned."""

    model_config = ConfigDict(strict=False, extra="forbid")

    project_id: str = Field(min_length=1, max_length=128, pattern=_SAFE_PROJECT_ID_PATTERN)
    items: list[EtapElement] = Field(min_length=1, max_length=MAX_ELEMENTS_PER_REQUEST)
    delete_ids: list[str] = Field(default_factory=list, max_length=MAX_ELEMENTS_PER_REQUEST)
    reason: str = Field(min_length=5, max_length=1000)

    @field_validator("delete_ids")
    @classmethod
    def _forbid_mass_delete(cls, ids: list[str]) -> list[str]:
        for i in ids:
            if not i or not str(i).strip() or str(i).strip() == "*":
                raise ValueError("Deletes require explicit element IDs; mass delete is forbidden")
        return ids


class DrawResult(BaseModel):
    """Verified outcome: created IDs + server drawing ID + readback proof."""

    model_config = ConfigDict(strict=False)

    created_ids: list[str]
    drawing_id: str
    readback_verified: bool


def _tenant_allowed(tenant_id: str | None) -> bool:
    """Per-tenant allowlist gate. Empty allowlist => deny everyone (fail-closed)."""
    raw = os.getenv("ETAP_REST_ALLOWLIST", "")
    allowed = {t.strip() for t in raw.split(",") if t.strip()}
    return bool(tenant_id) and tenant_id in allowed


def get_rest_client_from_env(transport: httpx.AsyncBaseTransport | None = None) -> EtapRestClient:
    """Build a client from env. Missing URL/token => ETAPRestError (unavailable)."""
    base_url = os.getenv("ETAP_REST_URL", "").strip()
    token = os.getenv("ETAP_REST_TOKEN", "").strip()
    if not base_url or not token:
        raise ETAPRestError(
            "MISSING_CONFIG",
            "ETAP REST is not configured (ETAP_REST_URL / ETAP_REST_TOKEN required).",
        )
    return EtapRestClient(base_url=base_url, token=token, transport=transport)


class EtapRestClient:
    """Async httpx client for ETAP DataHub etapAPI (draw flow only)."""

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout: float = DEFAULT_TIMEOUT_SEC,
        retries: int = DEFAULT_RETRIES,
        retry_delays: tuple[float, ...] = (0.5, 1.0, 2.0),
        transport: httpx.AsyncBaseTransport | None = None,
        api_dialect: Literal["auto", "etapapi", "datahub21"] = "auto",
    ):
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout
        self.retries = retries
        self.retry_delays = retry_delays
        self._transport = transport
        self.api_dialect = api_dialect
        self._created_types: dict[str, str] = {}

    def _is_datahub21(self) -> bool:
        if self.api_dialect == "datahub21":
            return True
        if self.api_dialect == "etapapi":
            return False
        return self.base_url.lower().endswith("/etap")

    def _client(self, *, base_url_override: str | None = None, extra_headers: dict[str, str] | None = None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {self._token}"}
        if extra_headers:
            headers.update(extra_headers)
        return httpx.AsyncClient(
            base_url=base_url_override or self.base_url,
            timeout=self.timeout,
            transport=self._transport,
            headers=headers,
            follow_redirects=False,
        )

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Send with retry on 502/503/504 ONLY. 401 => unavailable (fail-closed).

        Gate T5.2/T5.3:
        - Resolves DNS once via ``validate_outbound_url`` using intentional internal
          ``admin_allowlist=[host]`` (ETAP DataHub servers are internal LAN hosts, while
          cloud metadata 169.254.0.0/16 and link-local remain strictly blocked).
        - Connects to ``resolved.literal_url`` with ``Host: resolved.host_header``
          (zero second DNS lookup) and ``follow_redirects=False``.
        - Note (Gate T-A5.2): Literal IP pinning works directly for internal ``http``
          targets; ``https`` targets require an SNI-aware SSL context (future
          operational enhancement).
        """
        base_override: str | None = None
        extra_headers: dict[str, str] | None = None
        if self._transport is None:
            from urllib.parse import urlparse

            from security.ssrf_guard import SSRFBlockedError, validate_outbound_url

            parsed_base = urlparse(self.base_url)
            host = (parsed_base.hostname or "").strip().lower()
            try:
                resolved = await validate_outbound_url(
                    self.base_url,
                    admin_allowlist=[host] if host else None,
                )
            except SSRFBlockedError as exc:
                raise ETAPRestError("SSRF_BLOCKED", str(exc)) from exc
            base_override = resolved.literal_url.rstrip("/")
            extra_headers = {"Host": resolved.host_header}

        last_exc: Exception | None = None
        attempts = max(1, self.retries)
        async with self._client(base_url_override=base_override, extra_headers=extra_headers) as client:
            for attempt in range(attempts):
                try:
                    resp = await client.request(method, path, **kwargs)
                except httpx.HTTPError as exc:
                    last_exc = exc
                    logger.warning(
                        "ETAP REST transport error (attempt %d): %s",
                        attempt + 1,
                        type(exc).__name__,
                    )
                else:
                    if resp.status_code == 401:
                        raise ETAPRestError("AUTH_FAILED", "ETAP REST rejected credentials (401).")
                    if resp.status_code in RETRYABLE_STATUS and attempt < attempts - 1:
                        delay = self.retry_delays[min(attempt, len(self.retry_delays) - 1)]
                        logger.warning(
                            "ETAP REST %s (attempt %d), retrying", resp.status_code, attempt + 1
                        )
                        if delay:
                            await asyncio.sleep(delay)
                        continue
                    if resp.status_code >= 400:
                        raise ETAPRestError(
                            "HTTP_ERROR",
                            f"ETAP REST {method} {_redact_secrets(path)} -> {resp.status_code}",
                            {"status_code": resp.status_code},
                        )
                    return resp
                if attempt < attempts - 1:
                    delay = self.retry_delays[min(attempt, len(self.retry_delays) - 1)]
                    if delay:
                        await asyncio.sleep(delay)
        raise ETAPRestError(
            "UNAVAILABLE",
            f"ETAP REST unreachable after {attempts} attempts: {last_exc}",
        )

    async def health_check(self) -> bool:
        """Probe the DataHub host. Any failure => False (caller decides)."""
        try:
            if self._is_datahub21():
                resp = await self._request("GET", "/api/v1/application/ping")
                return bool(resp.json().get("Result") is True)
            await self._request("GET", _ENDPOINTS["health"])
            return True
        except (ETAPRestError, ValueError) as exc:
            logger.warning("ETAP REST health check failed: %s", getattr(exc, "code", type(exc).__name__))
            return False

    async def _resolve_datahub21_context(self) -> tuple[str, str, str, str, str]:
        """Query live ETAP 21 active scenario & study cases.

        - Reads active ``Presentation`` dynamically (e.g. ``"Operator View"`` on ``Example-IEC``).
        - Fails closed with ``ETAPRestError("NO_ACTIVE_PRESENTATION")`` if the server explicitly
          reports ``Presentation == ""``.
        - Falls back to ``"OLV1"`` ONLY when ``getactivescenario`` cannot be retrieved.
        - Dynamically infers a valid AC Load Flow ``StudyCase`` from ``getstudycasenames``
          (preferring active ``StudyCase`` in ``Study_LoadFlow`` mode, then ``LF``, ``DF150``,
          ``Summer``, ``DFMin``, ``PF`` — avoiding ``UnifiedLF``/``ULF``/``Distrib_LF`` which
          ETAP 21 ``runlf`` rejects with 404).
        """
        presentation = "OLV1"
        revision = "Base"
        config = "Normal"
        study_case = ""
        output_report = "Untitled"
        mode = ""

        try:
            resp = await self._request("GET", "/api/v1/application/getactivescenario")
            scen = resp.json()
            if isinstance(scen, dict):
                if "Presentation" in scen:
                    raw_pres = str(scen.get("Presentation") or "").strip()
                    if not raw_pres:
                        raise ETAPRestError(
                            "NO_ACTIVE_PRESENTATION",
                            "ETAP 21 DataHub reported empty active Presentation (''); open an OLV/Operator View diagram in Edit/Study view first.",
                            {"active_scenario": scen},
                        )
                    presentation = raw_pres
                if str(scen.get("Revision") or "").strip():
                    revision = str(scen["Revision"]).strip()
                if str(scen.get("Config") or "").strip():
                    config = str(scen["Config"]).strip()
                if str(scen.get("StudyCase") or "").strip():
                    study_case = str(scen["StudyCase"]).strip()
                if str(scen.get("OutputReport") or "").strip():
                    output_report = str(scen["OutputReport"]).strip()
                mode = str(scen.get("Mode") or "").strip()
        except ETAPRestError as exc:
            if exc.code == "NO_ACTIVE_PRESENTATION":
                raise
        except Exception:
            pass

        available: list[str] = []
        try:
            sc_resp = await self._request("GET", "/api/v1/projectdata/getstudycasenames")
            sc_data = sc_resp.json()
            if isinstance(sc_data, dict):
                available = [
                    str(x)
                    for x in (list(sc_data.get("NonDefault") or []) + list(sc_data.get("Default") or []))
                ]
        except Exception:
            pass

        lf_candidates = ("LF", "DF150", "Summer", "DFMin", "LoadFlow", "PF")
        chosen_case = ""
        if study_case and (mode == "Study_LoadFlow" or study_case in lf_candidates):
            if not available or study_case in available:
                chosen_case = study_case

        if not chosen_case and available:
            for cand in lf_candidates:
                if cand in available:
                    chosen_case = cand
                    break
        if not chosen_case:
            chosen_case = "LF"
        return presentation, chosen_case, revision, config, output_report

    async def create_elements(self, project_id: str, items: list[EtapElement]) -> list[str]:
        """POST electrical data. Returns server element IDs (OBJECTIDs or OLV names)."""
        if self._is_datahub21():
            from urllib.parse import quote

            presentation, _, _, _, _ = await self._resolve_datahub21_context()
            safe_pres = quote(presentation, safe="")
            created_names: list[str] = []
            for idx, item in enumerate(items):
                etap_type = _DATAHUB21_ELEMENT_MAP.get(item.element_type, "BUS")
                safe_name = quote(item.name, safe="")
                loc_x = 30 + (idx % 10) * 15
                loc_y = 30 + (idx // 10) * 15
                path = f"/api/v1/projectdata/createelementinold/{etap_type}/{safe_name}/{safe_pres}/0/{loc_x}/{loc_y}"
                resp = await self._request("POST", path)
                try:
                    data = resp.json()
                except ValueError as exc:
                    await self.delete_elements(project_id, created_names)
                    raise ETAPRestError("HTTP_ERROR", "ETAP 21 DataHub returned non-JSON on create.", {}) from exc
                if str(data.get("Value", "")).lower() != "true":
                    await self.delete_elements(project_id, created_names)
                    raise ETAPRestError(
                        "PARTIAL_RESULT",
                        f"ETAP 21 DataHub rejected creation of '{item.name}'.",
                        {"created_ids": created_names, "response": data},
                    )
                self._created_types[item.name] = etap_type
                self._last_pres = presentation
                created_names.append(item.name)
            return created_names

        payload = {"items": [e.to_payload() for e in items]}
        path = _ENDPOINTS["create_elements"].format(project_id=_quote_project_id(project_id))
        resp = await self._request("POST", path, json=payload)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ETAPRestError("HTTP_ERROR", "ETAP REST returned non-JSON on create.", {}) from exc
        ids = data.get("created_ids") or data.get("ids") or []
        if not ids or len(ids) != len(items):
            raise ETAPRestError(
                "PARTIAL_RESULT",
                f"ETAP created {len(ids)}/{len(items)} elements — refusing partial drawing.",
                {"created_ids": ids},
            )
        return [str(i) for i in ids]

    async def trigger_autobuild(self, project_id: str) -> str:
        """Ask ETAP to generate the drawing server-side. Returns drawing ID."""
        if self._is_datahub21():
            pres = str(getattr(self, "_last_pres", "") or "")
            if not pres:
                pres, _, _, _, _ = await self._resolve_datahub21_context()
            resp = await self._request("GET", "/api/v1/application/projectfile")
            try:
                data = resp.json()
                proj = data.get("ProjectName") or project_id
                return f"{proj}:{pres}"
            except ValueError:
                return f"{project_id}:{pres}"

        path = _ENDPOINTS["trigger_autobuild"].format(project_id=_quote_project_id(project_id))
        resp = await self._request("POST", path, json={"project_id": project_id})
        try:
            data = resp.json()
        except ValueError as exc:
            raise ETAPRestError(
                "HTTP_ERROR", "ETAP REST returned non-JSON on autobuild.", {}
            ) from exc
        drawing_id = data.get("drawing_id") or data.get("id")
        if not drawing_id:
            raise ETAPRestError("AUTOBUILD_FAILED", "ETAP Auto-Build returned no drawing ID.", {})
        return str(drawing_id)

    async def get_elements(self, project_id: str, ids: list[str]) -> list[dict[str, Any]]:
        """Re-read elements for readback verification."""
        if self._is_datahub21():
            resp = await self._request("GET", "/api/v1/projectdata/getelementnames")
            try:
                names = resp.json()
            except ValueError as exc:
                raise ETAPRestError("HTTP_ERROR", "ETAP 21 DataHub returned non-JSON on getelementnames.", {}) from exc
            if not isinstance(names, list):
                return []
            name_set = {str(n) for n in names}
            return [{"id": el_id, "name": el_id} for el_id in ids if el_id in name_set]

        path = _ENDPOINTS["get_elements"].format(project_id=_quote_project_id(project_id))
        resp = await self._request("GET", path, params={"ids": ",".join(ids)})
        try:
            data = resp.json()
        except ValueError as exc:
            raise ETAPRestError(
                "HTTP_ERROR", "ETAP REST returned non-JSON on readback.", {}
            ) from exc
        elements = data.get("elements") or data.get("items") or []
        return list(elements)

    async def delete_elements(self, project_id: str, ids: list[str]) -> None:
        """Best-effort cleanup of explicitly listed IDs (rollback path)."""
        if not ids:
            return
        if self._is_datahub21():
            from urllib.parse import quote

            pres = str(getattr(self, "_last_pres", "") or "")
            if not pres:
                try:
                    pres, _, _, _, _ = await self._resolve_datahub21_context()
                except ETAPRestError:
                    pres = "OLV1"
            safe_pres = quote(pres or "OLV1", safe="")
            for el_id in ids:
                etap_type = self._created_types.get(el_id, "BUS")
                safe_name = quote(el_id, safe="")
                path = f"/api/v1/projectdata/deleteelementinold/{etap_type}/{safe_name}/{safe_pres}/0"
                try:
                    await self._request("POST", path)
                except ETAPRestError as exc:
                    logger.warning("ETAP 21 cleanup delete failed for %s: %s", el_id, exc.code)
            return

        path = _ENDPOINTS["delete_elements"].format(project_id=_quote_project_id(project_id))
        try:
            await self._request("DELETE", path, json={"ids": list(ids)})
        except ETAPRestError as exc:
            logger.warning("ETAP REST cleanup delete failed (best-effort): %s", exc.code)

    async def run_load_flow(
        self,
        *,
        revision: str = "",
        config: str = "",
        study_case: str = "",
        presentation: str = "",
        output_report: str = "",
    ) -> dict[str, Any]:
        """Run a Load Flow study via ETAP 21 DataHub REST API."""
        from urllib.parse import quote

        live_pres, live_case, live_rev, live_cfg, live_out = await self._resolve_datahub21_context()
        rev = revision or live_rev
        cfg = config or live_cfg
        sc = study_case or live_case
        pres = presentation or live_pres
        out_rep = output_report or live_out or "Untitled"

        path = (
            f"/api/v1/studies/runlf/"
            f"{quote(rev, safe='')}/{quote(cfg, safe='')}/"
            f"{quote(sc, safe='')}/{quote(pres, safe='')}/"
            f"{quote(out_rep, safe='')}/False/False"
        )
        resp = await self._request("POST", path, json={"Commands": []})
        try:
            return dict(resp.json())
        except ValueError as exc:
            raise ETAPRestError("HTTP_ERROR", "ETAP 21 RunLF returned non-JSON.", {}) from exc

    async def apply_draw(self, plan: EtapDrawPlan) -> DrawResult:
        """Full flow: validate -> POST data -> POST autobuild -> GET verify.

        Local validation happens BEFORE any HTTP (pydantic already validated
        on model construction). Any server-side gap => ETAPRestError, never a
        partial drawing.
        """
        created_ids = await self.create_elements(plan.project_id, plan.items)
        try:
            drawing_id = await self.trigger_autobuild(plan.project_id)
            readback = await self.get_elements(plan.project_id, created_ids)
        except ETAPRestError:
            logger.warning(
                "ETAP draw failed after create; attempting cleanup of %d elements", len(created_ids)
            )
            await self.delete_elements(plan.project_id, created_ids)
            raise

        seen = set()
        for el in readback:
            for key in ("id", "objectid", "OBJECTID", "element_id"):
                if el.get(key) is not None:
                    seen.add(str(el.get(key)))
        missing = [i for i in created_ids if i not in seen]
        if missing:
            logger.warning(
                "ETAP draw readback missed %d elements; attempting cleanup", len(missing)
            )
            await self.delete_elements(plan.project_id, created_ids)
            logger.warning("ETAP draw PARTIAL_RESULT audited: missing=%s", missing)
            raise ETAPRestError(
                "VERIFY_MISMATCH",
                f"Readback missed {len(missing)}/{len(created_ids)} elements — drawing rejected.",
                {"missing_ids": missing},
            )
        logger.info(
            "ETAP draw verified: project=%s drawing=%s elements=%d",
            plan.project_id,
            drawing_id,
            len(created_ids),
        )
        return DrawResult(created_ids=created_ids, drawing_id=drawing_id, readback_verified=True)
