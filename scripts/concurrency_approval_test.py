"""Multi-worker concurrency stress verification for RedisApprovalStore (P0-1).

Spawns N parallel OS worker processes racing via asyncio + Redis Lua consume-once
against total = workers * approvals unique approvals created upfront, proving:
    0 lost, 0 duplicate, <total> consumed

Usage:
    python scripts/concurrency_approval_test.py --workers 3 --approvals 100
"""

from __future__ import annotations

import argparse
import asyncio
import multiprocessing
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cad_bim.transport.pairing_manager import RedisApprovalStore


async def _seed_approvals(redis_url: str, prefix: str, total: int, ttl_sec: int = 120) -> list[str]:
    store = RedisApprovalStore(redis_url=redis_url, key_prefix=prefix)
    action_ids = [f"apr_{i:04d}_{uuid.uuid4().hex[:8]}" for i in range(total)]
    try:
        for idx, action_id in enumerate(action_ids):
            ok = await store.atomic_create(
                action_id,
                {"action_id": action_id, "seq": idx, "tenant_id": "tenant_conc"},
                ttl_sec=ttl_sec,
            )
            if not ok:
                raise RuntimeError(f"Failed to seed approval {action_id}")
    finally:
        await store.close()
    return action_ids


async def _worker_consume_all(redis_url: str, prefix: str, worker_id: str, action_ids: list[str]) -> list[str]:
    store = RedisApprovalStore(redis_url=redis_url, key_prefix=prefix)
    consumed: list[str] = []
    try:
        # Interleave requests in semaphore-bounded async batches so all workers race on every key
        sem = asyncio.Semaphore(25)

        async def _try_one(aid: str) -> None:
            async with sem:
                res = await store.atomic_consume(aid, consumer_id=worker_id)
                if res is not None:
                    consumed.append(aid)

        await asyncio.gather(*(_try_one(aid) for aid in action_ids))
    finally:
        await store.close()
    return consumed


def _worker_entrypoint(
    redis_url: str,
    prefix: str,
    worker_id: str,
    action_ids: list[str],
    barrier: multiprocessing.synchronize.Barrier,
    out_queue: multiprocessing.Queue,
) -> None:
    barrier.wait(timeout=15.0)
    consumed = asyncio.run(_worker_consume_all(redis_url, prefix, worker_id, action_ids))
    out_queue.put((worker_id, consumed))


def main() -> int:
    parser = argparse.ArgumentParser(description="Multi-worker Redis ApprovalStore concurrency verification")
    parser.add_argument("--workers", type=int, default=3, help="Number of parallel OS worker processes")
    parser.add_argument("--approvals", type=int, default=100, help="Approvals per worker multiplier")
    parser.add_argument(
        "--redis-url",
        default=os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
        help="Redis URL (defaults to REDIS_URL env var or redis://127.0.0.1:6379/0)",
    )
    args = parser.parse_args()

    total = args.workers * args.approvals
    prefix = f"ahmedetap:conc:{uuid.uuid4().hex[:8]}:"

    action_ids = asyncio.run(_seed_approvals(args.redis_url, prefix, total))

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(args.workers)
    out_queue: multiprocessing.Queue = ctx.Queue()

    procs = [
        ctx.Process(
            target=_worker_entrypoint,
            args=(args.redis_url, prefix, f"worker_{w}", action_ids, barrier, out_queue),
        )
        for w in range(args.workers)
    ]
    for p in procs:
        p.start()

    per_worker: dict[str, list[str]] = {}
    for _ in range(args.workers):
        wid, items = out_queue.get(timeout=60.0)
        per_worker[wid] = items

    for p in procs:
        p.join(timeout=15.0)
        if p.exitcode != 0:
            raise RuntimeError(f"Worker process {p.name} exited with {p.exitcode}")

    all_consumed = [aid for items in per_worker.values() for aid in items]
    unique_consumed = set(all_consumed)
    duplicates = len(all_consumed) - len(unique_consumed)
    lost = total - len(unique_consumed)

    summary_counts = ", ".join(f"{wid}={len(items)}" for wid, items in sorted(per_worker.items()))
    print(f"Workers: {args.workers} ({summary_counts})")
    print(f"✅ {lost} lost, {duplicates} duplicate, {len(all_consumed)} consumed (expected={total})")

    if lost != 0 or duplicates != 0 or len(all_consumed) != total:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
