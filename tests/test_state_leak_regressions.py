"""tests/test_state_leak_regressions.py — owner round 2027-01-01, item 10 (flaky tests).

The full suite run in random order (seed 10101, 2027-01-01) failed five tests that pass
alone. Each one is a process-wide state leak, reproduced here at its source:

* ``security/rasp.py`` kept a reference to the module-level ``_DEFAULT_RULES``; ``add_rule``
  on a default engine changed the default rule set for the rest of the process.
* Two test modules ``importlib.reload(api.feature_flags)``; ``services/study_executor.py``
  had bound ``FEATURE_FLAGS`` at import time and kept reading the old dict, so a flag
  disabled afterwards was never seen.
"""

from __future__ import annotations

import importlib
import re

import pytest


def test_adding_a_rule_to_a_default_engine_does_not_change_the_default_rules():
    from security.rasp import _DEFAULT_RULES, RASPAction, RASPEngine, RASPRule

    expected = len(_DEFAULT_RULES)
    engine = RASPEngine()
    engine.add_rule(
        RASPRule(name="leak_probe", pattern=re.compile(r"LEAK_PROBE"), action=RASPAction.BLOCK)
    )
    assert len(engine._rules) == expected + 1
    assert len(_DEFAULT_RULES) == expected  # the module default is untouched
    assert RASPEngine(rules=[])._rules == []  # an explicit empty list is honoured, not replaced


def test_an_explicit_rule_list_is_not_aliased():
    from security.rasp import RASPAction, RASPEngine, RASPRule

    mine = [RASPRule(name="only", pattern=re.compile(r"ONLY"), action=RASPAction.BLOCK)]
    engine = RASPEngine(rules=mine)
    engine.add_rule(RASPRule(name="extra", pattern=re.compile(r"X"), action=RASPAction.BLOCK))
    assert [rule.name for rule in mine] == ["only"]


def test_the_executor_sees_a_flag_disabled_after_a_feature_flags_reload(monkeypatch):
    """``tests/test_feature_flags.py`` reloads ``api.feature_flags``; a flag disabled by a
    later test lives in the reloaded module's dict and must still stop the study."""
    import api.feature_flags
    import services.study_executor
    from services.study_executor import (
        SpecializedExecutionUnavailableError,
        StudyExecutor,
        StudyRequest,
    )

    importlib.reload(api.feature_flags)
    monkeypatch.setitem(
        api.feature_flags.FEATURE_FLAGS,
        "load_flow",
        {"enabled": False, "status": "disabled", "description": "Disabled in test"},
    )
    monkeypatch.setattr(services.study_executor, "is_feature_enabled", lambda key: False)
    request = StudyRequest.model_construct(study_type="load_flow")
    with pytest.raises(SpecializedExecutionUnavailableError, match="currently disabled in production"):
        StudyExecutor()._validate_request(request)


# ── distributed counters: Redis paths that disagree with the memory fallback ─────


class _RecordingRedis:
    """A Redis stub that records the EXPIRE argument and can fail on demand."""

    def __init__(self) -> None:
        self.store: dict[str, int] = {}
        self.expire_args: list[tuple[str, object]] = []
        self.fail = False

    def incrby(self, key: str, amount: int = 1) -> int:
        if self.fail:
            raise RuntimeError("redis down")
        self.store[key] = self.store.get(key, 0) + amount
        return self.store[key]

    def expire(self, key: str, seconds: int) -> None:
        if self.fail:
            raise RuntimeError("redis down")
        self.expire_args.append((key, seconds))

    def get(self, key: str):
        if self.fail:
            raise RuntimeError("redis down")
        return self.store.get(key)


def test_the_counter_window_reaches_redis_as_whole_seconds(monkeypatch):
    """``client.expire(key, 60.0)`` is refused by Redis ("value is not an integer or out of
    range"), so every first increment of a float-window key degraded to the memory counter
    while the key itself stayed in Redis without a TTL (seen in the E2E job, 2027-01-01)."""
    import api.distributed_counters as dc

    stub = _RecordingRedis()
    monkeypatch.setattr(dc, "_get_redis_client", lambda: stub)
    monkeypatch.setattr(dc, "_MEMORY_COUNTERS", {})
    assert dc.incr_with_ttl("chatrl:probe", 60.0) == 1
    (key, seconds), *rest = stub.expire_args
    assert (key, rest) == ("chatrl:probe", []) and seconds == 60 and type(seconds) is int


def test_get_counter_falls_back_to_memory_when_redis_fails(monkeypatch):
    """incr_with_ttl degrades to the memory counter on a Redis error; get_counter used to
    return 0 instead, so a spend recorded during a Redis failure was not seen by the cap."""
    import api.distributed_counters as dc

    stub = _RecordingRedis()
    monkeypatch.setattr(dc, "_get_redis_client", lambda: stub)
    monkeypatch.setattr(dc, "_MEMORY_COUNTERS", {})
    stub.fail = True
    assert dc.incr_with_ttl("llmspend:probe", 86400, amount=125) == 125
    assert dc.get_counter("llmspend:probe", 86400) == 125


async def test_the_seeded_admin_is_restored_after_an_admin_wipe():
    """tests/test_admin_bootstrap.py deletes every admin to simulate a fresh database. The
    seeded test admin (tests/conftest.py, "test-admin-id") was deleted with them and never
    restored: 15 later tests on the same worker got 401 "User not found" in the random-order
    run of 2027-01-01 (seed 20202). The wipe now runs inside ``preserve_users``."""
    from sqlalchemy import delete, select

    from api.auth import User
    from api.database import async_session
    from tests.conftest import preserve_users

    async with async_session() as db:
        assert (await db.execute(select(User.id).where(User.id == "test-admin-id"))).first() is not None

    async with preserve_users():
        async with async_session() as db:
            await db.execute(delete(User).where(User.role == "admin"))
            await db.commit()

    async with async_session() as db:
        assert (await db.execute(select(User.id).where(User.id == "test-admin-id"))).first() is not None
