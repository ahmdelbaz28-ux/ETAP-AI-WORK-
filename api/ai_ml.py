"""
AI/ML Endpoints API Router
==========================
Handles all AI/ML and predictive analytics endpoints.
Separated from main engineering service for better modularity.

Enhanced with:
- Prophet load forecasting
- XGBoost fault prediction with SHAP explanations
- PyOD multi-method anomaly detection
- GNN power grid analysis
- MLflow model tracking
- ML capabilities discovery
"""

import asyncio
import hmac
import logging
import math
from typing import Any

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from api._messages import MSG_INTERNAL_ERROR
from api.environment import auth_disabled_allowed
from api.rate_limit import get_authenticated_or_ip_key, limiter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["ai_ml"])

# SECURITY (F-589379238a / F-b1bb794625 — resource exhaustion): the ML endpoints
# accept attacker-chosen arrays and training budgets. Sibling endpoints cap
# inputs at 10000 points (predict_load / detect_anomalies); these constants
# extend the same ceilings to /predict/fault*, /gnn/predict and /rag/query.
_MAX_ML_ARRAY_POINTS = 10_000  # outer array length (matches sibling endpoints)
_MAX_ML_TOTAL_ELEMENTS = 1_000_000  # total nested element budget (rows x cols)
_MAX_GNN_EPOCHS = 200  # training-loop ceiling (ml.predictive loops range(epochs))
_MAX_RAG_QUERY_CHARS = 10_000
_MAX_RAG_TOP_K = 50


def _raise_if_oversized(name: str, value: Any) -> None:
    """Reject arrays larger than the 10000-point sibling cap (413 Payload Too Large).

    Checks the outer list length and, for nested (2-D) inputs, the total
    element count so a few-hundred-MB payload cannot slip through as
    ``[[...], [...], ...]``.
    """
    if not isinstance(value, list):
        return
    if len(value) > _MAX_ML_ARRAY_POINTS:
        raise HTTPException(  # NOSONAR HTTPException responses will be documented in API refactoring sprint
            status_code=413,
            detail=f"{name} array too large (max {_MAX_ML_ARRAY_POINTS} rows)",
        )
    total = 0
    for item in value[: _MAX_ML_ARRAY_POINTS]:
        if isinstance(item, list):
            total += len(item)
        else:
            total += 1
        if total > _MAX_ML_TOTAL_ELEMENTS:
            raise HTTPException(  # NOSONAR HTTPException responses will be documented in API refactoring sprint
                status_code=413,
                detail=f"{name} exceeds maximum of {_MAX_ML_TOTAL_ELEMENTS} total elements",
            )

# SECURITY AUDIT 2026-07-25 — Fix S-07: Add authentication to all AI/ML endpoints.
# Previously, these endpoints were accessible without any authentication, allowing
# unauthenticated users to trigger resource-intensive ML training and inference.


class AuthPrincipal:
    """Lightweight authentication result returned by the auth dependency.

    Provides the authenticated identity and auth method so callers can
    make authorization decisions (e.g. audit logging, rate-limit tiers).
    Replaces the previous ``None`` return that triggered SonarCloud S3516
    ("invariant return" — all reachable paths returned the same value).
    """

    __slots__ = ("auth_type", "identity")

    def __init__(self, auth_type: str, identity: str) -> None:
        self.auth_type = auth_type  # "api_key" or "jwt"
        self.identity = identity  # key fingerprint or user_id


async def _get_api_key_or_user(request: Request) -> AuthPrincipal:
    """Shared auth dependency for AI/ML endpoints (S-07).

    Accepts either:
    1. Valid X-API-Key header (server-to-server)
    2. Valid JWT Bearer token (user auth)
    3. Auth disabled mode (ENGINEERING_SERVICE_AUTH_DISABLED=true — dev/tests only)

    Returns an AuthPrincipal on success; raises HTTPException(401) on failure.
    """
    import os

    # Allow bypass only in explicit dev/test environments (C-02 fail-closed)
    if auth_disabled_allowed():
        return AuthPrincipal(auth_type="dev_bypass", identity="anonymous")

    # Check API key first — use constant-time comparison to prevent timing attacks
    api_key = request.headers.get("x-api-key", "")
    expected_key = os.getenv("ENGINEERING_SERVICE_API_KEY", "")
    if api_key and expected_key and hmac.compare_digest(api_key, expected_key):
        # Return fingerprint (first 8 chars) so callers know which auth method
        # was used — not the full key (security: never echo the secret back).
        return AuthPrincipal(auth_type="api_key", identity=api_key[:8] + "…")

    # Check JWT Bearer token
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header.split(" ", 1)[1]
        try:
            from api.dependencies import _validate_jwt_access_token

            jwt_secret = os.getenv("JWT_SECRET_KEY", "")
            payload = await _validate_jwt_access_token(
                token, require_sub=False, secret=jwt_secret or None, algorithms=["HS256"]
            )
            if payload.get("type") != "access":
                raise HTTPException(status_code=401, detail="Invalid token type")
            return AuthPrincipal(auth_type="jwt", identity=str(payload.get("sub", "unknown")))
        except HTTPException:
            raise
        except Exception:
            pass  # SECURITY: Intentional — JWT optional, API key is the fallback

    # No valid auth
    raise HTTPException(  # NOSONAR
        status_code=401,
        detail="Authentication required. Provide X-API-Key or Bearer token.",
    )


async def _require_internal_service_principal(request: Request) -> AuthPrincipal:
    """Internal service authorization dependency.

    Protects INTERNAL lifecycle capabilities (anomaly, predictive, fault analysis).
    Permits only verified internal service identities:
    1. Dedicated INTERNAL_SERVICE_KEY (ENGINEERING_SERVICE_API_KEY is strictly rejected).
       If INTERNAL_SERVICE_KEY is unconfigured, fail closed.
    2. JWT possessing an explicit global platform/system role ('system', 'internal',
       or 'admin' with explicit global platform admin scope).
       Ordinary customer JWTs and tenant administrators are rejected with HTTP 403 Forbidden.
    """
    import os

    # 1. Check internal service API key
    api_key = (request.headers.get("x-internal-service-key") or request.headers.get("x-api-key", "")).strip()
    if api_key:
        internal_key = os.getenv("INTERNAL_SERVICE_KEY", "").strip()
        if not internal_key:
            logger.error("Internal service route rejected: INTERNAL_SERVICE_KEY is not configured")
            raise HTTPException(
                status_code=503,
                detail="INTERNAL_SERVICE_KEY_UNCONFIGURED: Dedicated internal service key is not configured.",
            )
        if hmac.compare_digest(api_key, internal_key):
            return AuthPrincipal(auth_type="internal_service", identity="service_principal:internal")
        # Reject invalid API key immediately (never fall back to generic key or JWT)
        raise HTTPException(
            status_code=401,
            detail="INVALID_INTERNAL_CREDENTIALS: Invalid internal service API key.",
        )

    # 2. Check JWT Bearer token
    auth_header = request.headers.get("authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header.split(" ", 1)[1].strip()
        try:
            from api.dependencies import _validate_jwt_access_token

            jwt_secret = os.getenv("JWT_SECRET_KEY", "")
            payload = await _validate_jwt_access_token(
                token, require_sub=False, secret=jwt_secret or None, algorithms=["HS256"]
            )
            if payload.get("type") != "access":
                raise HTTPException(status_code=401, detail="Invalid token type")

            user_role = str(payload.get("role", "")).lower().strip()
            is_global_platform_admin = bool(
                payload.get("is_platform_admin")
                or payload.get("is_global_admin")
                or payload.get("scope") in ("platform", "internal")
                or str(payload.get("tenant_id") or "").lower() in ("system", "platform")
            )

            # System and internal service principals are always accepted
            if user_role in ("system", "internal"):
                return AuthPrincipal(
                    auth_type="jwt_internal",
                    identity=str(payload.get("sub", "service_principal:internal")),
                )

            # Admin role: strictly require verified global platform scope (tenant admins rejected)
            if user_role == "admin":
                if not is_global_platform_admin:
                    raise HTTPException(
                        status_code=403,
                        detail="INTERNAL_CAPABILITY: Tenant admin credentials are not authorized for internal platform ML capabilities. Global platform authorization required.",
                    )
                return AuthPrincipal(
                    auth_type="jwt_platform_admin",
                    identity=str(payload.get("sub", "platform_admin")),
                )

            # All customer roles (engineer, viewer, operator, etc.) are rejected
            raise HTTPException(
                status_code=403,
                detail="INTERNAL_CAPABILITY: Capability is an internal service capability and cannot be executed via public routes.",
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Internal route JWT validation failure: %s", exc)
            raise HTTPException(
                status_code=401,
                detail="Invalid or malformed authorization token.",
            ) from exc

    # Allow anonymous dev bypass ONLY when no credentials were provided and dev mode explicitly allows it
    if auth_disabled_allowed():
        return AuthPrincipal(auth_type="dev_bypass", identity="anonymous")

    raise HTTPException(
        status_code=401,
        detail="Authentication required. Provide valid internal service credentials.",
    )


@router.get("/ml/capabilities", dependencies=[Depends(_get_api_key_or_user)])
def ml_capabilities(request: Request):
    """Discover available ML/AI capabilities and their status."""
    try:
        from ml.predictive import get_ml_capabilities

        caps = get_ml_capabilities()
        return JSONResponse(content={"success": True, "data": caps})
    except Exception:
        # SECURITY AUDIT 2026-07-26 — S-23: Do not leak internal error details to clients.
        logger.exception("ml_capabilities_failed")
        return JSONResponse(
            status_code=500, content={"success": False, "errors": [MSG_INTERNAL_ERROR]}
        )


def _clean_nan(obj: Any) -> Any:
    """Recursively clean NaN/inf values from float/dict/list to ensure JSON compliance."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {k: _clean_nan(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean_nan(x) for x in obj]
    if isinstance(obj, tuple):
        return tuple(_clean_nan(x) for x in obj)
    return obj


@router.post("/predict/load", dependencies=[Depends(_require_internal_service_principal)])
async def predict_load(request: Request):
    """Predict future load using Prophet/LSTM/Linear LoadForecaster."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        body = await request.json()
        historical = body.get("historical_data") or body.get("data", [])
        horizon = body.get("horizon_hours", 24)
        method = body.get("method", "auto")  # auto, prophet, lstm, linear

        if not historical:
            raise HTTPException(  # NOSONAR
                status_code=400, detail="historical_data is required"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint
        if not isinstance(historical, list):
            raise HTTPException(  # NOSONAR
                status_code=400, detail="historical_data must be an array"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint
        if len(historical) > 10000:
            raise HTTPException(  # NOSONAR HTTPException responses will be documented in API refactoring sprint
                status_code=400,
                detail="historical_data array too large (max 10000 points)",
            )
        if not isinstance(horizon, int) or horizon < 1 or horizon > 168:
            raise HTTPException(  # NOSONAR
                status_code=400, detail="horizon_hours must be between 1 and 168"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint

        from ml.predictive import LoadForecaster

        lf = LoadForecaster(method=method)
        data = np.array(historical, dtype=float)
        train_result = lf.train(data)
        predictions = lf.predict(horizon_hours=horizon)
        metrics = lf.evaluate(data) if hasattr(lf, "evaluate") else {}

        return JSONResponse(
            content=_clean_nan(
                {
                    "success": True,
                    "data": {
                        "predictions": predictions.tolist()
                        if hasattr(predictions, "tolist")
                        else list(predictions),
                        "horizon_hours": horizon,
                        "input_points": len(historical),
                        "method": train_result.get("method", "unknown"),
                        "metrics": metrics,
                    },
                    "trace_id": trace_id,
                }
            ),
        )

    except HTTPException:
        raise
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("predict_load_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.post("/predict/fault", dependencies=[Depends(_require_internal_service_principal)])
async def predict_fault(request: Request):
    """Predict fault type using XGBoost/RandomForest with optional SHAP explanation."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        body = await request.json()
        features = body.get("features", [])
        use_xgboost = body.get("use_xgboost", True)
        explain = body.get("explain", False)

        if not features:
            raise HTTPException(  # NOSONAR
                status_code=400, detail="features array is required"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint
        if not isinstance(features, list):
            raise HTTPException(  # NOSONAR
                status_code=400, detail="features must be an array"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint
        # F-b1bb794625: enforce the same 10000-element cap as sibling endpoints
        _raise_if_oversized("features", features)

        from ml.predictive import FaultPredictor

        FaultPredictor(use_xgboost=use_xgboost)

        # For prediction-only (no training needed in production, use pre-trained)
        # For now, return capability info
        X = np.array(features, dtype=float)
        if X.ndim == 1:
            X = X.reshape(1, -1)

        result = {
            "features_received": X.shape,
            "use_xgboost": use_xgboost,
            "note": "Train the model first using /api/v1/predict/fault/train endpoint",
        }

        if explain:
            result["explanation_available"] = True

        return JSONResponse(
            content={
                "success": True,
                "data": result,
                "trace_id": trace_id,
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("predict_fault_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.post("/predict/fault/train", dependencies=[Depends(_require_internal_service_principal)])
async def train_fault_predictor(request: Request):
    """Train fault prediction model with XGBoost/RandomForest + Optuna + SHAP."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        body = await request.json()
        features = body.get("features", [])
        labels = body.get("labels", [])
        use_xgboost = body.get("use_xgboost", True)
        optimize = body.get("optimize", False)

        if not features or not labels:
            raise HTTPException(  # NOSONAR
                status_code=400, detail="features and labels are required"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint
        # F-b1bb794625: enforce the same 10000-element cap as sibling endpoints
        _raise_if_oversized("features", features)
        _raise_if_oversized("labels", labels)

        from ml.predictive import FaultPredictor

        fp = FaultPredictor(use_xgboost=use_xgboost, optimize=optimize)
        X = np.array(features, dtype=float)
        y = np.array(labels, dtype=int)
        result = fp.train(X, y)

        if body.get("explain", False):
            explanation = fp.explain(X[0])
            result["explanation"] = explanation

        result["feature_importance"] = fp.feature_importance()

        return JSONResponse(
            content={
                "success": True,
                "data": result,
                "trace_id": trace_id,
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("train_fault_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.post("/predict/anomaly", dependencies=[Depends(_require_internal_service_principal)])
async def detect_anomalies(request: Request):
    """Detect anomalies using Isolation Forest / PyOD multi-method detection."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        body = await request.json()
        data = body.get("data") or body.get("values") or body.get("historical_data", [])
        method = body.get("method", "iforest")  # iforest, pyod_iforest, pyod_knn, pyod_autoencoder
        contamination = body.get("contamination", 0.05)

        if not data:
            raise HTTPException(  # NOSONAR
                status_code=400, detail="data array is required"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint
        if not isinstance(data, list):
            raise HTTPException(  # NOSONAR
                status_code=400, detail="data must be an array"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint
        if len(data) > 10000:
            raise HTTPException(  # NOSONAR
                status_code=400, detail="data array too large (max 10000 points)"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint

        from ml.predictive import AnomalyDetector

        ad = AnomalyDetector(contamination=contamination, method=method)
        X = np.array(data, dtype=float)
        if X.ndim == 1:
            X = X.reshape(-1, 1)

        # Train on the data first (unsupervised)
        ad.train(X)
        result = ad.detect(X)

        return JSONResponse(
            content={
                "success": True,
                "data": result,
                "trace_id": trace_id,
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("anomaly_detection_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.post("/gnn/predict", dependencies=[Depends(_get_api_key_or_user)])
@limiter.limit("30/minute", key_func=get_authenticated_or_ip_key)  # F-589379238a: per-caller rate limit
async def gnn_predict(request: Request):
    """Predict using Graph Neural Network on power grid data."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        from ml.predictive import _HAS_TORCH, _HAS_TORCH_GEOMETRIC

        if not _HAS_TORCH or not _HAS_TORCH_GEOMETRIC:
            return JSONResponse(
                content={
                    "success": False,
                    "error": "GNN requires PyTorch and PyTorch Geometric",
                    "trace_id": trace_id,
                },
            )

        body = await request.json()
        node_features = body.get("node_features", [])
        edge_index = body.get("edge_index", [])
        targets = body.get("targets", [])
        model_type = body.get("model_type", "gcn")  # gcn or gat
        epochs = body.get("epochs", 100)

        if not node_features or not edge_index or not targets:
            raise HTTPException(  # NOSONAR HTTPException responses will be documented in API refactoring sprint
                status_code=400,
                detail="node_features, edge_index, and targets are required",
            )

        # F-589379238a: bound training budget and input arrays (fail closed)
        if not isinstance(epochs, int) or epochs < 1 or epochs > _MAX_GNN_EPOCHS:
            raise HTTPException(  # NOSONAR HTTPException responses will be documented in API refactoring sprint
                status_code=400,
                detail=f"epochs must be an integer between 1 and {_MAX_GNN_EPOCHS}",
            )
        _raise_if_oversized("node_features", node_features)
        _raise_if_oversized("edge_index", edge_index)
        _raise_if_oversized("targets", targets)

        from ml.predictive import PowerGridGNN

        gnn = PowerGridGNN(model_type=model_type)
        # F-589379238a: training loops range(epochs) synchronously — offload to
        # a worker thread so a single request cannot stall the event loop.
        result = await asyncio.to_thread(
            gnn.train_model,
            np.array(node_features, dtype=float),
            np.array(edge_index, dtype=np.int64),
            np.array(targets, dtype=float),
            epochs=epochs,
        )

        return JSONResponse(
            content={
                "success": True,
                "data": result,
                "trace_id": trace_id,
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("gnn_predict_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )


@router.post("/rag/query", dependencies=[Depends(_get_api_key_or_user)])
@limiter.limit("30/minute", key_func=get_authenticated_or_ip_key)  # F-589379238a: per-caller rate limit
async def rag_query(request: Request):
    """Query the engineering knowledge base with RAG (IEEE/IEC standards)."""
    trace_id = getattr(request.state, "trace_id", "unknown")
    try:
        body = await request.json()
        query = body.get("query", "")
        top_k = body.get("top_k", 5)

        if not query:
            raise HTTPException(  # NOSONAR
                status_code=400, detail="query is required"
            )  # NOSONAR HTTPException responses will be documented in API refactoring sprint
        # F-589379238a: bound query length and top_k (fail closed)
        if not isinstance(query, str) or len(query) > _MAX_RAG_QUERY_CHARS:
            raise HTTPException(  # NOSONAR HTTPException responses will be documented in API refactoring sprint
                status_code=400,
                detail=f"query must be a string of at most {_MAX_RAG_QUERY_CHARS} characters",
            )
        if not isinstance(top_k, int) or top_k < 1 or top_k > _MAX_RAG_TOP_K:
            raise HTTPException(  # NOSONAR HTTPException responses will be documented in API refactoring sprint
                status_code=400,
                detail=f"top_k must be an integer between 1 and {_MAX_RAG_TOP_K}",
            )

        from knowledge.rag_engine import EngineeringKnowledgeBase

        kb = EngineeringKnowledgeBase()
        # F-589379238a: retrieval performs embedding/network I/O — offload to a
        # worker thread so the event loop is never blocked by a slow provider.
        results = await asyncio.to_thread(kb.retrieve_knowledge, query, top_k=top_k)

        serialized_results = []
        if isinstance(results, list):
            import dataclasses

            for r in results:
                if dataclasses.is_dataclass(r) and not isinstance(r, type):
                    item = dataclasses.asdict(r)
                    if "document" in item and isinstance(item["document"], dict):
                        doc_created = item["document"].get("created_at")
                        if doc_created is not None:
                            item["document"]["created_at"] = str(doc_created)
                    serialized_results.append(item)
                elif isinstance(r, dict):
                    serialized_results.append(r)
                else:
                    serialized_results.append({
                        "content": getattr(r, "content", str(r)),
                        "score": getattr(r, "score", 0.0),
                        "source": getattr(r, "source", "unknown"),
                    })
        else:
            serialized_results = str(results)

        return JSONResponse(
            content={
                "success": True,
                "data": {
                    "query": query,
                    "results": serialized_results,
                    "top_k": top_k,
                    "standards_covered": [
                        "IEEE 1584-2018",
                        "IEC 60909",
                        "IEEE 519-2022",
                        "IEC 60255",
                        "IEEE 3002.7-2018 (motor starting)",
                        "IEEE 399",
                        "IEEE 80",
                    ],
                },
                "trace_id": trace_id,
            },
        )
    except HTTPException:
        raise
    except RuntimeError as e:
        if "embedding provider" in str(e).lower():
            from logging import getLogger

            logger = getLogger("engineering_service")
            logger.warning("rag_query_unavailable error=%s", str(e), extra={"trace_id": trace_id})
            return JSONResponse(
                status_code=503,
                content={"success": False, "errors": ["RAG embedding provider unavailable"], "trace_id": trace_id},
            )
        raise
    except Exception as e:
        from logging import getLogger

        logger = getLogger("engineering_service")
        logger.exception("rag_query_failed error=%s", str(e), extra={"trace_id": trace_id})
        return JSONResponse(
            status_code=500,
            content={"success": False, "errors": [MSG_INTERNAL_ERROR], "trace_id": trace_id},
        )
