"""
api/semantic_cache_redis.py — Distributed Semantic Cache using Redis.

Replaces in-memory SemanticCache for multi-instance horizontal scaling,
with seamless fallback to in-memory SemanticCache when Redis is unavailable.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from api.redis_client import get_redis
from api.semantic_cache import (
    CachedResult,
    CacheStats,
    _canonicalize_value,
)
from api.semantic_cache import (
    get_semantic_cache as _get_in_memory_cache,
)
from api.telemetry import tracker

logger = logging.getLogger(__name__)

# F-5702485060 (resource exhaustion): the shared Redis hash must not grow
# without bound and every fuzzy lookup must not JSON-parse the ENTIRE hash.
# - SEMANTIC_CACHE_REDIS_MAX_ENTRIES: hard cap per namespace; oldest entries
#   (by cached_at, tracked in a ZSET index) are evicted on insert.
# - SEMANTIC_CACHE_REDIS_MAX_SCAN: fuzzy vector lookups scan at most this many
#   candidates per lookup (bounded sample instead of a full-hash scan).
_DEFAULT_MAX_REDIS_ENTRIES = 5_000
_DEFAULT_MAX_SCAN_ENTRIES = 500


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


class DistributedSemanticCache:
    """Distributed Semantic Cache backed by Redis with cosine similarity and TTL management."""

    # F-2056e8afd8 (cache-key collision): only an IEEE-754-exact similarity may
    # be auto-served (mirrors SemanticCache.EXACT_SIMILARITY_TOLERANCE).
    EXACT_SIMILARITY_TOLERANCE = 1e-9

    def __init__(
        self,
        embedding_model: str = "text-embedding-3-small",
        similarity_threshold: float = 0.95,
        ttl_seconds: int = 86400,
        namespace: str = "semantic_cache",
    ) -> None:
        self.embedding_model = embedding_model
        self.threshold = similarity_threshold
        self.ttl = ttl_seconds
        self.namespace = namespace
        self._max_entries = _env_int("SEMANTIC_CACHE_REDIS_MAX_ENTRIES", _DEFAULT_MAX_REDIS_ENTRIES)
        self._max_scan_entries = _env_int(
            "SEMANTIC_CACHE_REDIS_MAX_SCAN", _DEFAULT_MAX_SCAN_ENTRIES
        )
        self._hits = 0
        self._misses = 0
        self._similarities: List[float] = []

    def _make_cache_key(
        self,
        system_data: Any,
        parameters: Dict[str, Any],
        agent_handle: str,
        tenant_id: Optional[str] = None,
        provider: Optional[str] = None,
        capability_id: Optional[str] = None,
        capability_version: Optional[str] = None,
        executor_kind: Optional[str] = None,
        solver: Optional[str] = None,
        engine_version: Optional[str] = None,
        standards_hash: Optional[str] = None,
        **kwargs: Any,
    ) -> str:
        canonical_sys = _canonicalize_value(system_data or {})
        canonical_params = _canonicalize_value(parameters or {})
        payload = {
            "tenant_id": (tenant_id or "default").strip(),
            "provider": (provider or "native").strip().lower(),
            "agent_handle": agent_handle.strip().lower(),
            "capability_id": (capability_id or agent_handle).strip().lower(),
            "capability_version": str(capability_version or "1.0.0").strip(),
            "executor_kind": str(executor_kind or "native").strip().lower(),
            "solver": str(solver or "").strip().lower(),
            "engine_version": str(engine_version or "unknown").strip().lower(),
            "standards_hash": str(standards_hash or "").strip(),
            "system": canonical_sys,
            "parameters": canonical_params,
        }
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def _embed(self, system_text: str, param_text: str) -> np.ndarray:
        dim = 256
        vec = np.zeros(dim, dtype=np.float32)
        if system_text:
            s_clean = system_text.lower().strip()
            for i in range(max(1, len(s_clean) - 2)):
                tri = s_clean[i : i + 3]
                idx = int(hashlib.sha256(tri.encode("utf-8")).hexdigest(), 16) % 128
                vec[idx] += 1.0
        if param_text:
            p_clean = param_text.lower().strip()
            for i in range(max(1, len(p_clean) - 2)):
                tri = p_clean[i : i + 3]
                idx = 128 + (
                    int(hashlib.sha256(("p:" + tri).encode("utf-8")).hexdigest(), 16) % 128
                )
                vec[idx] += 2.0
        norm = np.linalg.norm(vec)
        if norm > 1e-6:
            vec = vec / norm
        return vec

    def _cosine_similarity(self, a: np.ndarray, b: np.ndarray) -> float:
        denom = np.linalg.norm(a) * np.linalg.norm(b)
        if denom < 1e-9:
            return 0.0
        return float(np.dot(a, b) / denom)

    def _is_degraded(self) -> bool:
        return not bool(os.getenv("OPENAI_API_KEY"))

    async def validate_redis_client(self) -> Any:
        """Validate and return connected Redis client or raise ConnectionError."""
        r = await get_redis()
        if r is None:
            raise ConnectionError("Redis client is unavailable")
        return r

    def format_cached_response(
        self,
        entry: Dict[str, Any],
        key: str,
        similarity: float,
        norm_handle: str,
    ) -> CachedResult:
        """Format and record telemetry for a cached hit."""
        self._hits += 1
        self._similarities.append(similarity)
        tokens_saved = entry.get("tokens_saved", 2000)
        tracker.record_cache_hit(tokens_saved, agent_handle=norm_handle)
        return CachedResult(
            result=copy.deepcopy(entry["result"]),
            tokens_saved=tokens_saved,
            similarity=round(similarity, 4),
            cached_at=entry["cached_at"],
            cache_key=key,
            metadata=copy.deepcopy(entry.get("metadata", {})),
        )

    async def _extract_hscan_items(self, r: Any, data: Any) -> List[Tuple[str, str]]:
        """Normalize HSCAN return payloads across Redis client variants."""
        if isinstance(data, dict):
            return list(data.items())
        if not isinstance(data, (list, tuple)):
            return []
        if data and isinstance(data[0], (list, tuple)):
            return [(k, v) for k, v in data]
        items: List[Tuple[str, str]] = []
        for k in data:
            val = await r.hget(f"{self.namespace}:entries", k)
            if val:
                items.append((k, val))
        return items

    @staticmethod
    def _matches_identity_scope(
        entry: Dict[str, Any],
        norm_handle: str,
        norm_tenant: str,
        norm_provider: str,
        optional_checks: Tuple[Tuple[str, Optional[str], bool], ...],
    ) -> bool:
        """Return True when a cached entry matches tenant/provider/agent and identity scope."""
        if entry.get("agent_handle") != norm_handle:
            return False
        if entry.get("tenant_id", "default") != norm_tenant:
            return False
        if entry.get("provider", "native") != norm_provider:
            return False
        for field, expected, lower in optional_checks:
            if not expected or not entry.get(field):
                continue
            target = str(expected).strip().lower() if lower else str(expected).strip()
            if entry.get(field) != target:
                return False
        return True

    async def _scan_vector_similarity(
        self,
        r: Any,
        query_emb: np.ndarray,
        norm_handle: str,
        norm_tenant: str = "default",
        norm_provider: str = "native",
        capability_id: Optional[str] = None,
        capability_version: Optional[str] = None,
        executor_kind: Optional[str] = None,
        solver: Optional[str] = None,
        engine_version: Optional[str] = None,
        standards_hash: Optional[str] = None,
    ) -> Optional[Tuple[str, Dict[str, Any], float]]:
        """Scan cache entries to find best matching vector above threshold.

        F-5702485060: the scan is bounded to ``self._max_scan_entries``
        candidates so a large shared hash cannot turn every fuzzy lookup into
        an unbounded full-scan + JSON parse on the event loop.
        """
        cursor = 0
        best_match: Optional[Tuple[str, Dict[str, Any], float]] = None
        best_sim = 0.0
        scanned = 0
        optional_checks: Tuple[Tuple[str, Optional[str], bool], ...] = (
            ("capability_id", capability_id, True),
            ("capability_version", capability_version, False),
            ("executor_kind", executor_kind, True),
            ("solver", solver, True),
            ("engine_version", engine_version, True),
            ("standards_hash", standards_hash, False),
        )

        while True:
            cursor, data = await r.hscan(
                f"{self.namespace}:entries", cursor=cursor, count=100
            )
            items = await self._extract_hscan_items(r, data)
            scanned += len(items)

            for k, val_json in items:
                entry = json.loads(val_json)
                if not self._matches_identity_scope(
                    entry, norm_handle, norm_tenant, norm_provider, optional_checks
                ):
                    continue
                if time.time() - entry["cached_at"] > entry.get("ttl", self.ttl):
                    await r.hdel(f"{self.namespace}:entries", k)
                    await r.zrem(f"{self.namespace}:index", k)
                    continue
                sim = self._cosine_similarity(
                    query_emb, np.array(entry["embedding"], dtype=np.float32)
                )
                if sim >= self.threshold and sim > best_sim:
                    best_sim = sim
                    best_match = (k, entry, sim)

            if cursor == 0 or scanned >= self._max_scan_entries:
                break

        return best_match

    async def lookup(
        self,
        system_data: Any,
        parameters: Dict[str, Any],
        agent_handle: str,
        tenant_id: Optional[str] = None,
        provider: Optional[str] = None,
        capability_id: Optional[str] = None,
        capability_version: Optional[str] = None,
        executor_kind: Optional[str] = None,
        solver: Optional[str] = None,
        engine_version: Optional[str] = None,
        standards_hash: Optional[str] = None,
        allow_fuzzy: bool = False,
        **kwargs: Any,
    ) -> Optional[CachedResult]:
        norm_handle = agent_handle.strip().lower()
        norm_tenant = (tenant_id or "default").strip()
        norm_provider = (provider or "native").strip().lower()
        key = self._make_cache_key(
            system_data,
            parameters,
            norm_handle,
            tenant_id=norm_tenant,
            provider=norm_provider,
            capability_id=capability_id,
            capability_version=capability_version,
            executor_kind=executor_kind,
            solver=solver,
            engine_version=engine_version,
            standards_hash=standards_hash,
        )

        try:
            r = await self.validate_redis_client()

            # 1. Exact match
            entry_json = await r.hget(f"{self.namespace}:entries", key)
            if entry_json:
                entry = json.loads(entry_json)
                if time.time() - entry["cached_at"] <= entry.get("ttl", self.ttl):
                    return self.format_cached_response(entry, key, 1.0, norm_handle)
                await r.hdel(f"{self.namespace}:entries", key)

            # 2. Vector similarity (only if not degraded)
            if not self._is_degraded():
                sys_str = json.dumps(_canonicalize_value(system_data), sort_keys=True)
                param_str = json.dumps(_canonicalize_value(parameters), sort_keys=True)
                query_emb = self._embed(sys_str, param_str)

                best_match = await self._scan_vector_similarity(
                    r,
                    query_emb,
                    norm_handle,
                    norm_tenant=norm_tenant,
                    norm_provider=norm_provider,
                    capability_id=capability_id,
                    capability_version=capability_version,
                    executor_kind=executor_kind,
                    solver=solver,
                    engine_version=engine_version,
                    standards_hash=standards_hash,
                )
                if best_match:
                    matched_key, entry, sim = best_match
                    # F-2056e8afd8: exact-match gate — fuzzy (similarity < 1.0)
                    # vector hits are only served to advisory surfaces that
                    # explicitly opt in via allow_fuzzy=True.
                    if allow_fuzzy or sim >= 1.0 - self.EXACT_SIMILARITY_TOLERANCE:
                        return self.format_cached_response(entry, matched_key, sim, norm_handle)

            self._misses += 1
            tracker.record_cache_miss(agent_handle=norm_handle)
            return None
        except Exception as exc:
            logger.debug("Redis semantic cache lookup failed, falling back to memory: %s", exc)
            return await _get_in_memory_cache().lookup(
                system_data,
                parameters,
                agent_handle,
                tenant_id=norm_tenant,
                provider=norm_provider,
                capability_id=capability_id,
                capability_version=capability_version,
                executor_kind=executor_kind,
                solver=solver,
                engine_version=engine_version,
                standards_hash=standards_hash,
            )

    async def store(
        self,
        system_data: Any,
        parameters: Dict[str, Any],
        agent_handle: str,
        result: Any,
        metadata: Optional[Dict[str, Any]] = None,
        custom_ttl: Optional[int] = None,
        tenant_id: Optional[str] = None,
        provider: Optional[str] = None,
        capability_id: Optional[str] = None,
        capability_version: Optional[str] = None,
        executor_kind: Optional[str] = None,
        solver: Optional[str] = None,
        engine_version: Optional[str] = None,
        standards_hash: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        norm_handle = agent_handle.strip().lower()
        norm_tenant = (tenant_id or "default").strip()
        norm_provider = (provider or "native").strip().lower()
        key = self._make_cache_key(
            system_data,
            parameters,
            norm_handle,
            tenant_id=norm_tenant,
            provider=norm_provider,
            capability_id=capability_id,
            capability_version=capability_version,
            executor_kind=executor_kind,
            solver=solver,
            engine_version=engine_version,
            standards_hash=standards_hash,
        )
        meta = metadata or {}
        tokens_used = meta.get("tokens_used", 2000)

        sys_str = json.dumps(_canonicalize_value(system_data), sort_keys=True)
        param_str = json.dumps(_canonicalize_value(parameters), sort_keys=True)
        emb = self._embed(sys_str, param_str)

        res_dict = result.model_dump() if hasattr(result, "model_dump") else copy.deepcopy(result)

        entry = {
            "result": res_dict,
            "tokens_saved": tokens_used,
            "cached_at": time.time(),
            "embedding": emb.tolist(),
            "agent_handle": norm_handle,
            "tenant_id": norm_tenant,
            "provider": norm_provider,
            "capability_id": (capability_id or norm_handle).strip().lower(),
            "capability_version": str(capability_version or "1.0.0").strip(),
            "executor_kind": str(executor_kind or "native").strip().lower(),
            "solver": str(solver or "").strip().lower(),
            "engine_version": str(engine_version or "unknown").strip().lower(),
            "standards_hash": str(standards_hash or "").strip(),
            "ttl": custom_ttl or self.ttl,
            "metadata": meta,
        }

        try:
            r = await self.validate_redis_client()

            await r.hset(f"{self.namespace}:entries", key, json.dumps(entry))
            await r.expire(f"{self.namespace}:entries", self.ttl)

            # F-5702485060: bounded store — maintain a cached_at-indexed ZSET so
            # the oldest entries can be evicted without a full-hash scan.
            index_key = f"{self.namespace}:index"
            await r.zadd(index_key, {key: entry["cached_at"]})
            await r.expire(index_key, self.ttl)
            try:
                count = int(await r.zcard(index_key))
            except (TypeError, ValueError):
                count = 0
            if count > self._max_entries:
                overflow = count - self._max_entries
                oldest = await r.zrange(index_key, 0, overflow - 1)
                if oldest:
                    await r.hdel(f"{self.namespace}:entries", *oldest)
                    await r.zrem(index_key, *oldest)
        except Exception as exc:
            logger.debug("Redis semantic cache store failed, falling back to memory: %s", exc)
            await _get_in_memory_cache().store(
                system_data,
                parameters,
                agent_handle,
                result,
                metadata,
                custom_ttl,
                tenant_id=norm_tenant,
                provider=norm_provider,
                capability_id=capability_id,
                capability_version=capability_version,
                executor_kind=executor_kind,
                solver=solver,
                engine_version=engine_version,
                standards_hash=standards_hash,
            )

    def get_stats(self) -> CacheStats:
        total_lookups = self._hits + self._misses
        if total_lookups == 0:
            mem_stats = _get_in_memory_cache().get_stats()
            if (mem_stats.hits + mem_stats.misses) > 0:
                return mem_stats

        hit_rate = (self._hits / total_lookups) if total_lookups > 0 else 0.0
        avg_sim = (sum(self._similarities) / len(self._similarities)) if self._similarities else 0.0
        return CacheStats(
            hit_rate=round(hit_rate, 4),
            total_entries=0,
            memory_usage=0,
            avg_similarity=round(avg_sim, 4),
            hits=self._hits,
            misses=self._misses,
        )

    async def clear(self) -> None:
        try:
            r = await get_redis()
            if r is not None:
                await r.delete(f"{self.namespace}:entries", f"{self.namespace}:index")
        except Exception as exc:
            logger.debug("Redis clear failed: %s", exc)
        self._hits = 0
        self._misses = 0
        self._similarities.clear()
        _get_in_memory_cache().clear()


_distributed_semantic_cache: Optional[DistributedSemanticCache] = None


def get_distributed_semantic_cache() -> DistributedSemanticCache:
    """Retrieve global DistributedSemanticCache singleton."""
    global _distributed_semantic_cache
    if _distributed_semantic_cache is None:
        _distributed_semantic_cache = DistributedSemanticCache()
    return _distributed_semantic_cache


def reset_distributed_semantic_cache() -> None:
    """Reset global DistributedSemanticCache singleton."""
    global _distributed_semantic_cache
    _distributed_semantic_cache = None
