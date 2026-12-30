"""tests/test_guide_corpus_v2.py — the deployed ETAP User Guide corpus (H6, format v2).

Covers the private-channel deployment delivered for audit item H6 ("corpus deployment
is an owner decision" → decided 2026-12-30):

1. ``build_guide_corpus.build`` turns per-page text + bookmarks into sharded chunks
   whose citation metadata (PDF page, printed page label, chapter, numbered section)
   is exact, with the front matter excluded.
2. ``ETAPGuideRAG`` loads the shards (and still loads legacy inline manifests) and
   ``search`` returns the citation keys the expert agent / chat retrieval read.
3. Those hits become ``[Chapter … p. N]`` block lines and parsed citations.
4. ``fetch_corpus`` verifies every shard against the manifest SHA-256 and skips
   cleanly when no build secret is mounted.
5. Dockerfile + CD parity: the guide package is copied into the image, the corpus
   fetch step exists, and the CD stages every COPY source.

Everything here uses SYNTHETIC text — the proprietary guide text never enters CI.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

import agents.etap_expert_agent as exa
import api.chat_retrieval as cr
from etap_user_guide import fetch_corpus
from etap_user_guide.build_guide_corpus import build, chapter_map, clean_page, extract_pdf
from etap_user_guide.etap_guide_rag import ETAPGuideRAG, _terms

REPO = Path(__file__).resolve().parent.parent

OUTLINE = [
    [0, "Table of Contents", 1],
    [0, "Chapter 1 - Widget Setup", 3],
    [1, "Chapter 1", 3],
    [1, "Widget Setup", 3],
    [2, "1.1 Widget Toolbar", 3],
    [3, "1.1.1 Run Widget Study", 4],
    [0, "Chapter 2 - Gadget Analysis", 7],
    [2, "2.1 Gadget Toolbar", 7],
]


_FILLER = (
    "Lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt ut labore et dolore magna aliqua. "
    * 14
)


def _page(body: str, header: tuple[str, ...] = (), label: str = "1-1") -> str:
    """A synthetic guide page: running header, body (padded past the chunk target so each
    page yields its own chunk), then the ETAP footer."""
    head = "\n".join(f"{h}\n\n" for h in header)
    return f"{head}{body}\n\n{_FILLER}\n\nETAP\n\n{label}\n\nETAP 21 User Guide\n\n"


PAGES = [
    "ETAP 21 User Guide\n\nETAP\n\n0-1\n\nETAP 21 User Guide",  # 1 cover
    "Table of Contents\n\nChapter 1 Widget Setup\n\nETAP\n\n0-2\n\nETAP 21 User Guide",  # 2 TOC
    _page(
        "1.1 Widget Toolbar\n\nThe widget toolbar lists every study button. Press Run to execute.",
        ("Widget Setup", "Widget Toolbar"),
        "1-1",
    ),  # 3
    _page(
        "The Run Widget Study button executes the configured widget study and reports convergence.",
        ("Widget Setup", "Run Widget Study"),
        "1-2",
    ),  # 4
    _page(
        "Widget study results appear in the alert view after the run completes.",
        ("Widget Setup", "Run Widget Study"),
        "1-3",
    ),  # 5
    "",  # 6 image-only page
    _page(
        "2.1 Gadget Toolbar\n\nThe gadget analysis toolbar calculates gadget duty currents.",
        ("Gadget Analysis", "Gadget Toolbar"),
        "2-1",
    ),  # 7
    _page(
        "Gadget duty results are compared against the device rating.",
        ("Gadget Analysis", "Gadget Toolbar"),
        "2-2",
    ),  # 8
]


@pytest.fixture
def corpus(tmp_path: Path) -> tuple[Path, dict]:
    out = tmp_path / "index"
    manifest = build(PAGES, OUTLINE, "0" * 32, out, source="SYNTHETIC GUIDE.pdf")
    return tmp_path, manifest


# ── 1. builder ───────────────────────────────────────────────────────────────
def test_clean_page_strips_only_known_header_and_footer_lines():
    body, label = clean_page(PAGES[2], {"widget setup", "widget toolbar"})
    assert label == "1-1"
    assert "widget toolbar lists every study button" in body
    assert "ETAP 21 User Guide" not in body and "1-1" not in body
    assert not body.startswith("Widget Setup")  # running header removed …
    assert "1.1 Widget Toolbar" in body  # … but the numbered heading is body text and stays


def test_builder_emits_sharded_manifest_with_exact_citations(corpus):
    root, manifest = corpus
    assert manifest["format_version"] == 2
    assert manifest["source_md5"] == "0" * 32
    assert manifest["excluded"] == [
        {
            "title": "Table of Contents",
            "pages": [1, 2],
            "reason": "front matter (cover + table of contents)",
        }
    ]
    assert [d["shard"] for d in manifest["documents"]] == ["chapters/ch1.json", "chapters/ch2.json"]
    assert manifest["total_documents"] == 2 and manifest["total_chunks"] == sum(
        d["chunk_count"] for d in manifest["documents"]
    )
    for doc in manifest["documents"]:
        data = (root / "index" / doc["shard"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == doc["sha256"]
        assert len(json.loads(data)["chunks"]) == doc["chunk_count"]

    ch1 = json.loads((root / "index/chapters/ch1.json").read_text())
    assert ch1["chapter"] == "Chapter 1 - Widget Setup" and ch1["pages"] == [3, 6]
    assert len(ch1["chunks"]) == len(ch1["chunk_meta"]) == 3  # one per text page (3, 4, 5)
    pages = {m["page"]: m for m in ch1["chunk_meta"]}
    assert (
        pages[3]["page_end"] == 3
        and pages[3]["page_label"] == "1-1"
        and pages[3]["section"] == "1.1 Widget Toolbar"
    )
    assert pages[4]["page_label"] == "1-2" and pages[4]["section"] == "1.1.1 Run Widget Study"
    assert pages[5]["page_end"] == 5
    assert 6 not in pages  # image-only page yields nothing


def test_chapter_map_uses_top_level_bookmarks_only():
    chapters = chapter_map(OUTLINE)
    assert [(c["title"], c["start"], c["end"], c["kind"]) for c in chapters] == [
        ("Table of Contents", 1, 2, "front"),
        ("Chapter 1 - Widget Setup", 3, 6, "chapter"),
        ("Chapter 2 - Gadget Analysis", 7, None, "chapter"),
    ]


def test_extract_pdf_requires_pdftotext(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: None)
    with pytest.raises(SystemExit, match="pdftotext"):
        extract_pdf(tmp_path / "x.pdf", tmp_path)


# ── 2./3. loader, search, citations ──────────────────────────────────────────
def test_loader_reads_shards_and_search_returns_citation_keys(corpus, monkeypatch):
    root, manifest = corpus
    rag = ETAPGuideRAG(guide_path=root)
    assert len(rag.chunks) == manifest["total_chunks"] == 5  # text pages 3,4,5,7,8
    assert rag.manifest["format_version"] == 2
    assert all("chapter" in m and "page" in m for m in rag.chunk_metadata)

    top = rag.search("how do I run the widget study?", top_k=3)
    assert top and top[0]["chapter"] == "Chapter 1 - Widget Setup"
    assert top[0]["page"] == 4 and top[0]["page_label"] == "1-2"
    assert top[0]["section"] == "1.1.1 Run Widget Study"
    assert "Run Widget Study button executes" in top[0]["content"]
    # legacy keys preserved for the existing callers
    assert (
        top[0]["chunk"] == top[0]["content"]
        and top[0]["metadata"]["document"] == "SYNTHETIC GUIDE.pdf"
    )

    # Inflection fallback and stop-word immunity
    assert rag.search("studies")[0]["chapter"].startswith("Chapter 1")
    assert rag.search("how do I the a of") == []


def test_hits_flow_into_expert_block_and_chat_citations(corpus, monkeypatch):
    root, _ = corpus
    monkeypatch.setattr(exa, "_GUIDE_RAG_SINGLETON", ETAPGuideRAG(guide_path=root))
    monkeypatch.setattr(exa, "_GUIDE_RAG_TRIED", True)

    block, prov = exa._format_guide_block("run widget study")
    assert prov["status"] == "hits" and prov["chunks_loaded"] == 5
    assert block.startswith("ETAP User Guide (authoritative, etap_user_guide corpus):\n")
    assert "  - [Chapter 1 - Widget Setup p. 4] " in block

    hits, prov = cr._guide_hits("run widget study")
    assert prov["status"] == "hits"
    assert hits[0]["citations"][0] == {
        "source": "ETAP User Guide",
        "chapter": "Chapter 1 - Widget Setup",
        "page": 4,
    }
    result = cr.retrieve_for_chat("run widget study")
    assert result.status == "hits" and result.provenance["layer"] == "guide"
    assert cr.data_envelope(result).startswith("REFERENCE DATA")

    answer = exa.ETAPExpertAgent().answer("run widget study")
    assert answer["guide_retrieval"]["status"] == "hits"
    assert "ETAP Guide corpus not deployed" not in answer["response"]


def test_legacy_inline_manifest_still_loads(tmp_path):
    (tmp_path / "index").mkdir()
    (tmp_path / "index/master_index.json").write_text(
        json.dumps(
            {
                "created_at": "2026-06-01",
                "documents": [
                    {
                        "filename": "02 - AC Networks.pdf",
                        "source": "02 - AC Networks.pdf",
                        "chunk_count": 1,
                        "pages": 10,
                        "characters": 50,
                        "chunks": ["The AC network editor builds bus and branch data."],
                    }
                ],
            }
        )
    )
    rag = ETAPGuideRAG(guide_path=tmp_path)
    assert len(rag.chunks) == 1
    hit = rag.search("AC network editor")[0]
    assert (
        hit["chapter"] == "02 - AC Networks.pdf"
        and hit["page"] is None
        and hit["content"].startswith("The AC network")
    )


def test_missing_index_means_not_deployed(tmp_path):
    rag = ETAPGuideRAG(guide_path=tmp_path)
    assert rag.chunks == [] and rag.manifest == {} and rag.search("anything") == []


def test_default_guide_path_is_the_package_directory():
    rag = ETAPGuideRAG()
    assert rag.index_dir == (Path(cr.__file__).resolve().parents[1] / "etap_user_guide" / "index")


def test_terms_drop_stop_words_and_split_hyphenated_compounds():
    assert _terms("How do I run the Short-Circuit study?") == ["run", "short", "circuit", "study"]


# ── 4. build-time fetch ──────────────────────────────────────────────────────
def _fake_dataset(corpus_root: Path):
    """Serve the synthetic corpus as if it were the private HF dataset."""
    manifest = json.loads((corpus_root / "index/master_index.json").read_text())

    def _download(url: str, token: str | None, retries: int = 3) -> bytes:
        assert token == "secret-token", "the bearer token must be forwarded"
        name = url.split("/resolve/main/")[1]
        if name.endswith("master_index.json"):
            return json.dumps(manifest).encode()
        return (corpus_root / name).read_bytes()

    return _download


def test_fetch_downloads_and_verifies_every_shard(corpus, tmp_path, monkeypatch):
    root, manifest = corpus
    monkeypatch.setattr(fetch_corpus, "_download", _fake_dataset(root))
    dest = tmp_path / "image" / "index"
    dest.parent.mkdir()
    got = fetch_corpus.fetch(dest, "acme/guide", "main", "secret-token")
    assert got["total_documents"] == 2
    assert sorted(p.name for p in (dest / "chapters").iterdir()) == ["ch1.json", "ch2.json"]
    assert not list(tmp_path.glob("guide-corpus-*")), "staging directory must be cleaned up"
    assert len(ETAPGuideRAG(guide_path=dest.parent).chunks) == manifest["total_chunks"]


def test_fetch_rejects_a_tampered_shard(corpus, tmp_path, monkeypatch):
    root, _ = corpus
    (root / "index/chapters/ch2.json").write_bytes(b"{}")  # corrupted after the manifest was built
    monkeypatch.setattr(fetch_corpus, "_download", _fake_dataset(root))
    dest = tmp_path / "image" / "index"
    dest.parent.mkdir()
    with pytest.raises(fetch_corpus.FetchError, match="sha256 mismatch for chapters/ch2.json"):
        fetch_corpus.fetch(dest, "acme/guide", "main", "secret-token")
    assert not dest.exists(), "nothing partial may be left behind"


def test_fetch_cli_skips_without_build_secret_and_fails_closed_on_errors(
    tmp_path, monkeypatch, capsys
):
    assert (
        fetch_corpus.main(
            ["--dest", str(tmp_path / "index"), "--token-file", str(tmp_path / "absent")]
        )
        == 0
    )
    assert "corpus NOT deployed" in capsys.readouterr().out
    assert not (tmp_path / "index").exists()

    secret = tmp_path / "secret"
    secret.write_text("secret-token\n")

    def _boom(url: str, token: str | None, retries: int = 3) -> bytes:
        raise fetch_corpus.FetchError("401 for https://huggingface.co/datasets/acme/guide")

    monkeypatch.setattr(fetch_corpus, "_download", _boom)
    assert fetch_corpus.main(["--dest", str(tmp_path / "index"), "--token-file", str(secret)]) == 1
    assert "FAILED: 401" in capsys.readouterr().err


# ── 5. Dockerfile + CD parity ────────────────────────────────────────────────
@pytest.mark.parametrize("dockerfile", ["Dockerfile", "Dockerfile.hf", "Dockerfile.staging"])
def test_dockerfiles_ship_the_guide_package_and_fetch_the_private_corpus(dockerfile):
    src = (REPO / dockerfile).read_text()
    assert "COPY --chown=user:user etap_user_guide/ /app/etap_user_guide/" in src
    assert "RUN --mount=type=secret,id=HF_CORPUS_TOKEN,required=false" in src
    assert "etap_user_guide/fetch_corpus.py" in src
    # The step must also succeed WITHOUT the secret (local / CI builds): nothing under
    # index/ exists then, so the ownership fix-up may only target the package directory.
    # (Regression: a chown on /app/etap_user_guide/index broke every secretless build.)
    run_step = src.split("RUN --mount=type=secret,id=HF_CORPUS_TOKEN", 1)[1].split("\n\n", 1)[0]
    assert run_step.rstrip().endswith("chown -R user:user /app/etap_user_guide")
    assert "chown -R user:user /app/etap_user_guide/index" not in run_step
    assert run_step.index("fetch_corpus.py") < run_step.index("chown")


def test_fetch_cli_end_to_end_over_http_installs_a_readable_corpus(corpus, tmp_path, monkeypatch):
    """Real urllib downloads against a local HTTP mirror shaped like the HF resolve API."""
    import http.server
    import os
    import threading

    root, manifest = corpus
    mirror = tmp_path / "mirror" / "datasets" / "acme" / "guide" / "resolve" / "main" / "index"
    mirror.mkdir(parents=True)
    (mirror / "chapters").mkdir()
    (mirror / "master_index.json").write_text(json.dumps(manifest))
    for shard in ("ch1.json", "ch2.json"):
        (mirror / "chapters" / shard).write_bytes(
            (root / "index" / "chapters" / shard).read_bytes()
        )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("HF_ENDPOINT", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.chdir(tmp_path / "mirror")  # SimpleHTTPRequestHandler serves the CWD
    try:
        package = tmp_path / "app" / "etap_user_guide"
        package.mkdir(parents=True)
        secret = tmp_path / "HF_CORPUS_TOKEN"
        secret.write_text("secret-token\n")
        dest = package / "index"

        # Secret present → the exact command the Dockerfile runs installs a readable corpus.
        assert (
            fetch_corpus.main(
                ["--dest", str(dest), "--repo", "acme/guide", "--token-file", str(secret)]
            )
            == 0
        )
        assert (dest / "master_index.json").is_file() and sorted(
            p.name for p in (dest / "chapters").iterdir()
        ) == ["ch1.json", "ch2.json"]
        assert (dest.stat().st_mode & 0o777) == 0o755, (
            "runtime user must be able to traverse index/"
        )
        assert all((p.stat().st_mode & 0o777) == 0o644 for p in (dest / "chapters").iterdir())
        assert len(ETAPGuideRAG(guide_path=package).chunks) == manifest["total_chunks"]
        assert not list(package.glob("guide-corpus-*")), "no staging leftovers"

        # Secret absent → exit 0 and NOTHING is created: the subsequent Dockerfile chown
        # must therefore never target index/.
        shutil.rmtree(dest)
        assert (
            fetch_corpus.main(["--dest", str(dest), "--token-file", str(tmp_path / "absent")]) == 0
        )
        assert not dest.exists() and package.is_dir()
    finally:
        server.shutdown()
        server.server_close()
        monkeypatch.chdir(os.getcwd())


@pytest.mark.parametrize("workflow", ["cd.yml", "cd-staging.yml"])
def test_cd_stages_every_dockerfile_copy_source_including_the_guide_package(workflow):
    # Same rule as the CD drift-check gate: every COPY source basename must be staged.
    exempt = {"requirements.hf.txt", "app.py", "ui-dist", "DEPLOY_SHA", "DEPLOY_SHA*"}
    sources = set()
    for line in (REPO / "Dockerfile").read_text().splitlines():
        tokens = line.split()
        if tokens and tokens[0] == "COPY":
            sources.update(
                t.rstrip("/").split("/")[-1] for t in tokens[1:-1] if not t.startswith(("--", "/"))
            )
    sources -= exempt
    assert "etap_user_guide" in sources
    cp_lines = [
        ln
        for ln in (REPO / ".github/workflows" / workflow).read_text().splitlines()
        if ln.strip().startswith("cp ")
    ]
    missing = sorted(s for s in sources if not any(s in ln.split() for ln in cp_lines))
    assert not missing, f"{workflow} does not stage {missing}"


def test_guide_corpus_is_never_committed():
    ignored = [
        line
        for line in (REPO / ".gitignore").read_text().splitlines()
        if line.strip() == "etap_user_guide/index/"
    ]
    assert ignored, "the proprietary corpus directory must stay git-ignored"
