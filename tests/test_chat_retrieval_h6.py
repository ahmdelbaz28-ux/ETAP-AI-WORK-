"""tests/test_chat_retrieval_h6.py — retrieval-grounded chat with real citations (H6)."""

from __future__ import annotations

import json
import time

import httpx
import jwt as pyjwt
import pytest
from fastapi.testclient import TestClient

import api.chat_retrieval as cr
import api.chat_stream as chat_stream
from api.dependencies import JWT_ALGORITHM, JWT_SECRET_KEY
from tests.test_chat_trust_boundary import _events, _openai_sse


def test_arabic_question_is_bridged_to_english_corpus_terms():
    q = cr.bridge_query("ما هو تيار القصر؟")
    assert "short circuit" in q and "ما هو تيار القصر" in q
    assert cr.bridge_query("What is short circuit?") == "What is short circuit?"


def test_nothing_deployed_is_reported_honestly(monkeypatch):
    monkeypatch.setattr(cr, "_guide_hits", lambda q: ([], {"status": "corpus_not_deployed"}))
    monkeypatch.setattr(cr, "_kb_hits", lambda q: ([], {"status": "kb_not_deployed", "files_scanned": 0}))
    r = cr.retrieve_for_chat("What is arc flash?")
    assert r.block == "" and r.citations == [] and r.status == "corpus_not_deployed"
    assert cr.data_envelope(r) is None


def test_guide_hits_become_citations_and_traceable_sources(monkeypatch):
    block = (
        "ETAP User Guide (authoritative, etap_user_guide corpus):\n"
        "  - [Ch. 18 Arc Flash p. 431] Open the Arc Flash Study Case and set the electrode configuration.\n"
        "  - [Ch. 15 Short-Circuit p. 280] Run the short-circuit study from the Study Case toolbar."
    )
    monkeypatch.setattr(cr, "_guide_hits", lambda q: ([{"text": block, "citations": [
        {"source": "ETAP User Guide", "chapter": "Ch. 18 Arc Flash", "page": 431},
        {"source": "ETAP User Guide", "chapter": "Ch. 15 Short-Circuit", "page": 280}]}], {"status": "hits", "hits": 2}))
    r = cr.retrieve_for_chat("Explain arc flash")
    assert r.status == "hits" and len(r.citations) == 2
    assert r.citations[0]["page"] == 431
    env = cr.data_envelope(r)
    assert env.startswith("REFERENCE DATA") and "END REFERENCE DATA" in env and "Ch. 18 Arc Flash" in env


def test_guide_hits_are_parsed_from_the_expert_block(monkeypatch):
    import agents.etap_expert_agent as exa

    class _RAG:
        chunks = ["c1"]

        def search(self, query, top_k=5):
            return [{"chapter": "Ch. 3 Load Flow", "page": 88, "content": "Open the Study Case toolbar."}]

    monkeypatch.setattr(exa, "_GUIDE_RAG_SINGLETON", _RAG())
    monkeypatch.setattr(exa, "_GUIDE_RAG_TRIED", True)
    hits, prov = cr._guide_hits("how do I run load flow")
    assert prov["status"] == "hits"
    assert hits[0]["citations"][0] == {"source": "ETAP User Guide", "chapter": "Ch. 3 Load Flow", "page": 88}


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


def test_chat_stream_supplies_retrieved_data_as_data_and_reports_citations(client, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234567890")
    monkeypatch.setenv("ENGINEERING_SERVICE_CACHE_DISABLED", "true")
    chat_stream.reset_chat_rate_limiter()
    block = "ETAP User Guide (authoritative):\n  - [Ch. 18 Arc Flash p. 431] The onset threshold is 1.2 cal/cm² for the boundary."
    monkeypatch.setattr(cr, "_guide_hits", lambda q: ([{"text": block, "citations": [{"source": "ETAP User Guide", "chapter": "Ch. 18 Arc Flash", "page": 431}]}], {"status": "hits", "hits": 1}))
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=_openai_sse("The boundary is where energy drops to ", "1.2 cal/cm²."))

    monkeypatch.setattr(chat_stream, "_build_http_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    resp = client.post(
        "/api/v1/chat/stream",
        headers=_headers(),
        json={"session_id": f"sess-h6-{int(time.time()*1000)}", "provider": "openai", "model": "gpt-5.5",
              "messages": [{"role": "user", "content": "What is the arc flash boundary?"}]},
    )
    assert resp.status_code == 200
    msgs = captured[0]["messages"]
    assert msgs[0]["role"] == "system"
    assert msgs[1]["content"].startswith("REFERENCE DATA") and "END REFERENCE DATA" in msgs[1]["content"]
    assert msgs[2]["content"] == "What is the arc flash boundary?"
    done = next(d for e, d in _events(resp.text) if e == "done")
    assert done["citations"] == [{"source": "ETAP User Guide", "chapter": "Ch. 18 Arc Flash", "page": 431}]
    assert done["retrieval"]["status"] == "hits"
    # Review round 2, item 1 (binding): a number is released only when it is bound to a TOOL
    # result (unit + quantity + source). A retrieved document is delivered as reference DATA
    # and cited, but it is not a tool result — its number stays withheld and the answer is
    # flagged, so a document can never stand in for a computed value.
    assert done["verification"]["status"] == "partially_verified"
    assert done["answer_unvalidated"] is True
    assert done["numeric_release"]["1"]["masked"] is True
    assert "1.2" not in done["numeric_release"]["1"]["text"]
