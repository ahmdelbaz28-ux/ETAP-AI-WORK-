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
import http.server
import json
import shutil
from pathlib import Path

import pytest

import agents.etap_expert_agent as exa
import api.chat_retrieval as cr
from etap_user_guide import fetch_corpus
from etap_user_guide.build_guide_corpus import (
    build,
    chapter_map,
    clean_page,
    extract_pdf,
    shard_name,
    split_long_paragraph,
)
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


@pytest.mark.parametrize("workflow", ["cd.yml", "cd-staging.yml"])
def test_cd_checks_the_guide_corpus_only_after_the_deployed_sha_is_confirmed(workflow):
    # Before /version confirms the deployed SHA the Space may still serve the previous
    # image, which legitimately reports 0 chunks (staging CD run 52734788878 failed that way).
    text = (REPO / ".github/workflows" / workflow).read_text()
    check = text.index("etap_guide_chunks_loaded=$GUIDE_CHUNKS")
    if workflow == "cd.yml":
        forensic = text.index("# 2) Authoritative Forensic SHA Check")
        assert forensic < text.index("\n          PY\n", forensic) < check
    else:
        verified = text.index('echo "Backend version strictly verified: matches deployment SHA $BACKEND_SHA"')
        assert verified < check


def test_guide_drive_file_id_is_secret_sourced_and_never_hardcoded():
    # The Drive file id is the only credential needed to download the proprietary
    # guide from the 'anyone with link' share. It must never live in the workflow
    # file (default or input) — runs 52728898365 / 52729525265 printed it unmasked.
    text = (REPO / ".github/workflows" / "guide-corpus-build.yml").read_text()
    assert "drive_file_id" not in text, "drive_file_id must not be a workflow input"
    assert "GUIDE_DRIVE_FILE_ID" in text, "the workflow must read the Drive file id from the GUIDE_DRIVE_FILE_ID secret"
    assert "secrets.GUIDE_DRIVE_FILE_ID" in text
    assert "::add-mask::$DRIVE_FILE_ID" in text, "the id must also be masked explicitly (defense in depth)"


@pytest.mark.parametrize("workflow", ["cd.yml", "cd-staging.yml"])
def test_cd_binds_the_shared_service_key_to_a_tenant_before_the_push(workflow):
    # P1-I: the shared ENGINEERING_SERVICE_API_KEY must resolve to a tenant or the
    # runtime fails closed (503) on service-key calls — CD run 1848 failed exactly
    # there at POST /api/v1/studies/run. The binding must be deployed BEFORE the
    # Space push, and LEGACY_SHARED_KEY_MODE must never be enabled to work around it.
    text = (REPO / ".github/workflows" / workflow).read_text()
    assert 'key="SERVICE_KEY_TENANT_ID"' in text, (
        f"{workflow} must set the SERVICE_KEY_TENANT_ID secret on the Space"
    )
    binding = text.index('key="SERVICE_KEY_TENANT_ID"')
    push_marker = (
        "Push staged set to HF Space"
        if workflow == "cd.yml"
        else "Push staged snapshot to dedicated Staging HF Space"
    )
    push = text.index(push_marker)
    assert binding < push, "the tenant binding must be set before the Space push"
    assert "LEGACY_SHARED_KEY_MODE" not in text, "the CD must never weaken P1-I with LEGACY_SHARED_KEY_MODE"


def test_guide_corpus_is_never_committed():
    ignored = [
        line
        for line in (REPO / ".gitignore").read_text().splitlines()
        if line.strip() in ("etap_user_guide/index/", "etap_user_guide/extract/")
    ]
    # index/ = manifest + chapter shards; extract/ = the builder's extraction
    # cache (pages.json) — both carry the full proprietary guide text.
    assert "etap_user_guide/index/" in ignored, "the proprietary corpus directory must stay git-ignored"
    assert "etap_user_guide/extract/" in ignored, "the builder extraction cache must stay git-ignored"


# ── 6. branch coverage for the builder / loader / fetch edge cases ────────────
def test_wrapped_lines_are_joined_but_list_items_stay_apart():
    from etap_user_guide.build_guide_corpus import paragraphs

    # wrapped lines AND label lists inside one block are joined; blank lines separate blocks
    assert paragraphs("Run Widget Study\nexecutes the configured study") == [
        "Run Widget Study executes the configured study"
    ]
    assert paragraphs("3-Phase Faults (IEC 60909)\nPanel/UPS Device Duty") == [
        "3-Phase Faults (IEC 60909) Panel/UPS Device Duty"
    ]
    assert paragraphs("First block\n\nSecond block\ncontinued") == [
        "First block",
        "Second block continued",
    ]
    long_par = " ".join(f"Sentence number {i} describes the widget study." for i in range(60))
    pieces = split_long_paragraph(long_par)
    assert len(pieces) > 1 and all(len(p) <= 2400 for p in pieces) and " ".join(pieces) == long_par


def test_shard_names_section_lookup_and_degenerate_outline():
    from etap_user_guide.build_guide_corpus import SectionIndex

    assert shard_name({"kind": "front", "number": None}) == "front_matter"
    assert shard_name({"kind": "appendix", "number": "A"}) == "appendixa"
    assert shard_name({"kind": "chapter", "number": "15"}) == "ch15"
    assert SectionIndex(OUTLINE).section_for(5, 6) is None  # page before the chapter start
    assert SectionIndex(OUTLINE).section_for(7, 7) == "2.1 Gadget Toolbar"


def test_build_rejects_an_outline_without_chapters_and_rebuilds_in_place(tmp_path):
    with pytest.raises(SystemExit, match="no top-level bookmarks"):
        build(PAGES, [], "0" * 32, tmp_path / "index")
    out = tmp_path / "index"
    first = build(PAGES, OUTLINE, "0" * 32, out)
    second = build(PAGES, OUTLINE, "0" * 32, out)  # existing shards/ directory is replaced
    assert first["total_chunks"] == second["total_chunks"]
    assert sorted(p.name for p in (out / "chapters").iterdir()) == ["ch1.json", "ch2.json"]


def test_builder_cli_reads_a_cached_extraction(tmp_path, monkeypatch, capsys):
    import sys

    from etap_user_guide import build_guide_corpus as bgc

    (tmp_path / "pages.json").write_text(json.dumps(PAGES))
    (tmp_path / "outline.json").write_text(json.dumps({"entries": OUTLINE, "md5": "0" * 32}))
    out = tmp_path / "idx"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_guide_corpus.py",
            "--pages",
            str(tmp_path / "pages.json"),
            "--outline",
            str(tmp_path / "outline.json"),
            "--out",
            str(out),
        ],
    )
    assert bgc.main() == 0
    assert (
        "corpus v2: 2 documents" in capsys.readouterr().out
        and (out / "master_index.json").is_file()
    )
    monkeypatch.setattr(sys, "argv", ["build_guide_corpus.py"])
    with pytest.raises(SystemExit) as exc:
        bgc.main()
    assert exc.value.code == 2  # argparse usage error: neither --pdf nor the cache pair


def test_extract_pdf_walks_the_bookmark_outline(tmp_path):
    pytest.importorskip("pypdf")
    if not shutil.which("pdftotext"):
        pytest.skip("poppler-utils (pdftotext) not installed")
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=612, height=792)
    writer.add_outline_item("Chapter 1 - Blank", 1)
    writer.add_outline_item("1.1 Section", 2)
    pdf = tmp_path / "blank.pdf"
    with pdf.open("wb") as fh:
        writer.write(fh)

    pages, outline, md5 = extract_pdf(pdf, tmp_path / "cache")
    assert len(pages) == 3 and md5 == hashlib.md5(pdf.read_bytes()).hexdigest()
    assert outline == [[0, "Chapter 1 - Blank", 2], [0, "1.1 Section", 3]]
    assert (tmp_path / "cache" / "pages.json").is_file() and (
        tmp_path / "cache" / "outline.json"
    ).is_file()


def test_loader_skips_missing_and_repairs_malformed_shards(tmp_path, caplog):
    index = tmp_path / "index"
    (index / "chapters").mkdir(parents=True)
    (index / "chapters" / "ok.json").write_text(
        json.dumps(
            {"chapter": "Chapter 1 - Ok", "chunks": ["alpha text"], "chunk_meta": []}
        )  # meta row missing
    )
    (index / "master_index.json").write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "filename": "g.pdf",
                        "source": "g.pdf",
                        "chapter": "Chapter 1 - Ok",
                        "shard": "chapters/ok.json",
                    },
                    {
                        "filename": "g.pdf",
                        "source": "g.pdf",
                        "chapter": "Chapter 2 - Gone",
                        "shard": "chapters/gone.json",
                    },
                ]
            }
        )
    )
    rag = ETAPGuideRAG(guide_path=tmp_path)
    assert rag.chunks == ["alpha text"]
    assert rag.chunk_metadata[0]["chapter"] == "Chapter 1 - Ok"  # document-level fallback citation
    assert len(rag.documents) == 2 and "shard missing" in caplog.text


class _Mirror(http.server.SimpleHTTPRequestHandler):
    """Serves the synthetic corpus; the first `fail_first` requests answer 500."""

    fail_first = 0
    hits = 0

    def do_GET(self):
        type(self).hits += 1
        if type(self).hits <= type(self).fail_first:
            self.send_response(500)
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, *args):
        pass


@pytest.fixture
def http_mirror(corpus, tmp_path, monkeypatch):
    import http.server
    import threading

    root, manifest = corpus
    base = tmp_path / "mirror" / "datasets" / "acme" / "guide" / "resolve" / "main" / "index"
    (base / "chapters").mkdir(parents=True)
    (base / "master_index.json").write_text(json.dumps(manifest))
    for shard in ("ch1.json", "ch2.json"):
        (base / "chapters" / shard).write_bytes((root / "index" / "chapters" / shard).read_bytes())
    (tmp_path / "mirror" / "datasets" / "acme" / "inline" / "resolve" / "main" / "index").mkdir(
        parents=True
    )
    (
        tmp_path
        / "mirror"
        / "datasets"
        / "acme"
        / "inline"
        / "resolve"
        / "main"
        / "index"
        / "master_index.json"
    ).write_text('{"documents": [{"filename": "inline.pdf", "chunks": ["a", "b"]}]}')
    (tmp_path / "mirror" / "datasets" / "acme" / "none" / "resolve" / "main" / "index").mkdir(
        parents=True
    )
    (
        tmp_path
        / "mirror"
        / "datasets"
        / "acme"
        / "none"
        / "resolve"
        / "main"
        / "index"
        / "master_index.json"
    ).write_text('{"documents": []}')
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Mirror)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("HF_ENDPOINT", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.chdir(tmp_path / "mirror")
    monkeypatch.setattr("time.sleep", lambda s: None)
    _Mirror.fail_first, _Mirror.hits = 0, 0
    yield tmp_path
    server.shutdown()
    server.server_close()


def test_fetch_http_errors_fail_fast_and_transient_errors_retry(http_mirror, monkeypatch):
    dest = http_mirror / "index"
    http_mirror.joinpath("index").parent.mkdir(exist_ok=True)
    # 404 is final: no retry, FetchError naming the status
    with pytest.raises(fetch_corpus.FetchError, match="404 for"):
        fetch_corpus.fetch(dest, "acme/missing", "main", "secret-token")
    assert _Mirror.hits == 1
    # 500 is transient: retried until the server recovers
    _Mirror.fail_first, _Mirror.hits = 2, 0
    got = fetch_corpus.fetch(dest, "acme/guide", "main", "secret-token")
    assert got["total_documents"] == 2 and _Mirror.hits == 5  # 2 failures + manifest + 2 shards
    # a manifest without documents, and a legacy inline-only manifest (nothing to download)
    with pytest.raises(fetch_corpus.FetchError, match="lists no documents"):
        fetch_corpus.fetch(dest, "acme/none", "main", "secret-token")
    assert fetch_corpus.fetch(dest, "acme/inline", "main", "secret-token")["_fetched_bytes"] == 0
    # legacy inline-only manifest: the manifest itself (which holds the text) is installed, no shards
    assert (dest / "master_index.json").is_file() and not any((dest / "chapters").iterdir())
    # an existing corpus is replaced atomically; an empty secret file means "not deployed"
    _Mirror.hits = 0
    fetch_corpus.fetch(dest, "acme/guide", "main", "secret-token")
    assert (dest / "chapters" / "ch1.json").is_file()
    empty = http_mirror / "empty-token"
    empty.write_text("")
    assert fetch_corpus.main(["--dest", str(dest), "--token-file", str(empty)]) == 0


def test_health_counts_legacy_inline_manifest_and_skips_malformed_entries(tmp_path):
    import api.shared_handlers as sh

    (tmp_path / "index").mkdir()
    (tmp_path / "extraction_summary.json").write_text('{"successful": 3}')
    (tmp_path / "index" / "master_index.json").write_text(
        json.dumps(
            {
                "documents": [
                    "not a dict",
                    {"filename": "old.pdf", "chunks": ["a", "b", "c"]},
                    {"shard": "chapters/x.json", "chunk_count": 99},
                ]
            }
        )
    )
    assert sh._compute_etap_guide_counts(tmp_path) == (
        3,
        3,
    )  # inline chunks counted; absent shard contributes 0


def test_extract_pdf_explains_a_missing_aes_provider(tmp_path, monkeypatch):
    """The guide is AES-256 encrypted: without `cryptography` pypdf raises DependencyError,
    which must surface as an actionable message rather than an internals traceback."""
    import pypdf

    def _boom(_):
        raise pypdf.errors.DependencyError("cryptography>=3.1 is required for AES algorithm")

    monkeypatch.setattr(pypdf, "PdfReader", _boom)
    # Hermetic on CI runners without poppler: the pdftotext pre-check must pass so the
    # pypdf path is reached (the real workflow installs poppler-utils).
    monkeypatch.setattr("shutil.which", lambda cmd: "/usr/bin/pdftotext")
    with pytest.raises(SystemExit, match=r"pypdf\[crypto\]"):
        extract_pdf(tmp_path / "guide.pdf", tmp_path)
