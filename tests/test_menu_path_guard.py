"""tests/test_menu_path_guard.py — a menu path reaches the reader only from a retrieved passage.

Owner round 4 (guide brain): the answer may mention a menu path only when the path is in the
menu-path index or in a retrieved passage. There is no index yet, so the retrieved guide
passages are the only source: a path the model invents is withheld while the answer streams,
a path a retrieved passage contains is released, and a comparison such as "voltage > 1 kV"
is not a path at all.
"""

from __future__ import annotations

import time

import httpx
import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

import api.chat_retrieval as cr
import api.chat_stream as chat_stream
from api.chat_trust import (
    PATH_WITHHELD,
    HeldSegment,
    MenuPathHoldbackFilter,
    normalize_menu_path,
    verify_menu_paths,
)
from api.dependencies import JWT_ALGORITHM, JWT_SECRET_KEY
from tests.test_chat_trust_boundary import _events, _openai_sse

PASSAGE = "ETAP User Guide (authoritative):\n  - [Ch. 3 Load Flow p. 88] Open the study with Load Flow > Run Load Flow, then read the report."


# ── the filter ─────────────────────────────────────────────────────────────────


def _collect(deltas: list[str]) -> tuple[str, list[str]]:
    f = MenuPathHoldbackFilter()
    out = "".join(f.feed(d) for d in deltas)
    out += f.flush()
    return out, [s.text for s in f.segments]


@pytest.mark.parametrize("path", ["Load Flow > Run Load Flow", "Load Flow › Run Load Flow", "Library > Quick Pick"])
def test_a_menu_path_is_held_and_replaced_by_a_marker(path):
    # a lower-case word right before the path stays prose; the path itself is held
    emitted, held = _collect([f"open {path} to start."])
    assert held == [path]
    assert path not in emitted
    assert "⟦n1⟧" in emitted and emitted.startswith("open ") and emitted.endswith(" to start.")


def test_a_capitalised_word_right_before_the_path_is_held_with_it():
    # "Open" cannot be told apart from a first item by its spelling; it is held with the path
    # and the verifier decides on the path with or without it (see the verifier tests)
    emitted, held = _collect(["Open Load Flow > Run Load Flow to start."])
    assert held == ["Open Load Flow > Run Load Flow"]
    assert "Load Flow" not in emitted


def test_a_path_split_across_deltas_is_caught_whole():
    emitted, held = _collect(["open Load Flow >", " Run Load Flow", " to start."])
    assert held == ["Load Flow > Run Load Flow"]
    assert "Run Load Flow" not in emitted


def test_the_last_path_of_the_answer_is_caught_at_flush():
    emitted, held = _collect(["Start with Load Flow > Run Load Flow"])
    assert held == ["Load Flow > Run Load Flow"]
    assert "Load Flow" not in emitted


@pytest.mark.parametrize(
    "text",
    [
        "Keep the voltage > 1 kV at every bus.",
        "The voltage must be > 1 kV",
        "a > b is a comparison, not a path",
        "IEEE 1584 > NFPA 70E in scope",  # second item starts with a digit → not a path
        "No separator here at all",
    ],
)
def test_a_comparison_is_not_a_menu_path(text):
    emitted, held = _collect([text])
    assert held == [] and emitted == text


def test_indices_are_sequential_from_the_start_index():
    f = MenuPathHoldbackFilter(start_index=1_000_000)
    f.feed("Load Flow > Run then Library > Quick Pick")
    f.flush()
    assert [s.index for s in f.segments] == [1_000_001, 1_000_002]


# ── the verifier ───────────────────────────────────────────────────────────────


def test_normalisation_is_case_and_separator_insensitive():
    assert normalize_menu_path("load   flow  ›  run") == normalize_menu_path("Load Flow > Run")
    assert normalize_menu_path(" Load  Flow →\tRun ") == "load flow > run"


def test_a_path_in_a_retrieved_passage_is_released():
    verdicts = verify_menu_paths([HeldSegment(index=7, text="Load Flow › Run Load Flow")], [PASSAGE])
    assert verdicts["7"]["masked"] is False
    assert verdicts["7"]["text"] == "Load Flow › Run Load Flow"
    assert verdicts["7"]["bindings"] == [{"label": "guide_path", "source_index": 0}]


def test_a_leading_word_held_with_the_path_does_not_hide_a_documented_path():
    verdicts = verify_menu_paths([HeldSegment(index=7, text="Open Load Flow > Run Load Flow")], [PASSAGE])
    assert verdicts["7"]["masked"] is False
    assert verdicts["7"]["text"] == "Open Load Flow > Run Load Flow"


def test_a_leading_word_does_not_rescue_an_undocumented_path():
    verdicts = verify_menu_paths([HeldSegment(index=7, text="Open Load Flow > Run Short Circuit")], [PASSAGE])
    assert verdicts["7"]["masked"] is True


def test_a_path_no_passage_contains_is_withheld():
    verdicts = verify_menu_paths([HeldSegment(index=7, text="Load Flow > Run Short Circuit")], [PASSAGE])
    assert verdicts["7"]["masked"] is True
    assert verdicts["7"]["text"] == PATH_WITHHELD
    assert verdicts["7"]["unverified"] == ["Load Flow > Run Short Circuit"]


def test_without_a_retrieved_passage_every_path_is_withheld():
    verdicts = verify_menu_paths([HeldSegment(index=7, text="Load Flow > Run Load Flow")], [])
    assert verdicts["7"]["masked"] is True


# ── the chat stream ────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def client():
    from api.routes import app

    with TestClient(app) as c:
        yield c


def _headers() -> dict[str, str]:
    now = time.time()
    token = pyjwt.encode({"sub": "test-user-id", "type": "access", "iat": int(now), "exp": int(now + 600)}, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)
    from api.csrf import generate_csrf_token

    return {"Authorization": f"Bearer {token}", "X-CSRF-Token": generate_csrf_token()}


def _stream(client, monkeypatch, block: str | None, answer: list[str]) -> dict:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234567890")
    monkeypatch.setenv("ENGINEERING_SERVICE_CACHE_DISABLED", "true")
    chat_stream.reset_chat_rate_limiter()
    if block is None:
        monkeypatch.setattr(cr, "_guide_hits", lambda q: ([], {"status": "no_hits"}))
    else:
        monkeypatch.setattr(
            cr, "_guide_hits", lambda q: ([{"text": block, "citations": [{"source": "ETAP User Guide", "chapter": "Ch. 3", "page": 88}]}], {"status": "hits", "hits": 1})
        )
    monkeypatch.setattr(
        chat_stream,
        "_build_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=_openai_sse(*answer)))),
    )
    resp = client.post(
        "/api/v1/chat/stream",
        headers=_headers(),
        json={"session_id": f"sess-path-{int(time.time()*1000)}", "provider": "openai", "model": "gpt-5.5",
              "messages": [{"role": "user", "content": "How do I run a load flow?"}]},
    )
    assert resp.status_code == 200, resp.text
    events = _events(resp.text)
    streamed = "".join(d.get("delta", "") for e, d in events if e == "token")
    done = next(d for e, d in events if e == "done")
    return {"streamed": streamed, "done": done}


def test_the_stream_withholds_a_path_that_no_passage_contains(client, monkeypatch):
    r = _stream(client, monkeypatch, PASSAGE, ["Start with Load Flow > Run Short Circuit to begin."])
    assert "Run Short Circuit" not in r["streamed"]
    assert "⟦n1000001⟧" in r["streamed"]
    release = r["done"]["numeric_release"]["1000001"]
    assert release["masked"] is True and release["text"] == PATH_WITHHELD
    assert r["done"]["answer_unvalidated"] is True
    assert "1 menu path(s)" in r["done"]["unvalidated_reason"]


def test_the_stream_releases_a_path_that_a_passage_contains(client, monkeypatch):
    r = _stream(client, monkeypatch, PASSAGE, ["Open the study with Load Flow › Run Load Flow and read the report."])
    assert "⟦n1000001⟧" in r["streamed"]
    release = r["done"]["numeric_release"]["1000001"]
    assert release["masked"] is False
    assert release["text"] == "Load Flow › Run Load Flow"
    assert "answer_unvalidated" not in r["done"]


def test_the_stream_withholds_every_path_when_nothing_was_retrieved(client, monkeypatch):
    r = _stream(client, monkeypatch, None, ["Use Library > Quick Pick for the elements."])
    assert "Quick Pick" not in r["streamed"]
    assert r["done"]["numeric_release"]["1000001"]["masked"] is True


def test_an_answer_without_a_path_is_untouched(client, monkeypatch):
    r = _stream(client, monkeypatch, PASSAGE, ["Keep the voltage > 1 kV at every bus of the network."])
    # the number is held by the numeric filter (marker ⟦n1⟧); the comparison is not a path
    assert "⟦n1⟧" in r["streamed"]
    assert "⟦n1000001⟧" not in r["streamed"]
    assert r["done"]["numeric_release"].keys() == {"1"}


@pytest.mark.asyncio
async def test_a_failure_after_a_path_was_held_delivers_the_prose_and_not_the_path(monkeypatch):
    """The provider drops after a path was held: the prose around it reaches the reader, the
    path has no verdict and is withheld, the error frame follows, and nothing is retried."""
    from unittest.mock import AsyncMock, patch

    import api.chat_stream as cs
    from api.chat_trust import MASK

    async def flaky_adapter(client, provider_cfg, body):
        yield "Open Load Flow > Run Short Circuit to begin"
        raise cs.UpstreamProviderError(503, "dropped mid stream")

    cfg = cs.ProviderConfig(id="openai", model="gpt-4o", api_key="sk-mid-fail-test-1234", base_url="https://api.openai.com/v1")
    alt = cs.ProviderConfig(id="anthropic", model="claude-3-7-sonnet", api_key="sk-ant-alt-test-1234", base_url="https://api.anthropic.com/v1", api_type="anthropic")
    monkeypatch.setattr(cs, "_needs_guide_retrieval", lambda messages: False, raising=False)
    with patch.dict("api.chat_stream._UPSTREAM_ADAPTERS", {"openai": flaky_adapter}):
        with patch("api.chat_stream._build_http_client") as mock_client:
            mock_client.return_value.__aenter__ = AsyncMock()
            mock_client.return_value.__aexit__ = AsyncMock(return_value=False)
            raw = [ev async for ev in cs._chat_event_stream("sess-path-fail", [cs.ChatMessageIn(role="user", content="start")], cfg, fallback_configs=[alt])]
    events = _events("".join(raw))
    streamed = "".join(d.get("delta", "") for e, d in events if e == "token")
    assert "Run Short Circuit" not in streamed
    assert streamed.endswith(" to begin") and MASK in streamed
    assert "⟦" not in streamed
    assert [e for e, _ in events].count("error") == 1
    assert not any(e == "provider_switched" for e, _ in events)
