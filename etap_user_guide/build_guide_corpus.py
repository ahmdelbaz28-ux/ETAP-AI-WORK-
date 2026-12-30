"""etap_user_guide/build_guide_corpus.py — build the deployed ETAP User Guide corpus.

Takes the official ``ETAP USER GUIDE.PDF`` and produces the sharded, cited corpus
that :mod:`etap_user_guide.etap_guide_rag` loads at runtime (format_version 2):

    etap_user_guide/index/master_index.json          manifest (no guide text)
    etap_user_guide/index/chapters/<shard>.json      one shard per chapter / appendix

Every chunk carries exact citation metadata — PDF ``page``/``page_end``, the printed
``page_label`` (e.g. ``15-6``), the ``chapter`` title and the enclosing numbered
``section`` — so chat retrieval (H6) can cite chapter + page for real.

The guide text is proprietary (Operation Technology, Inc.). The generated ``index/``
is git-ignored and is distributed ONLY through the private HF dataset consumed by
``etap_user_guide/fetch_corpus.py`` at Docker build time. Never commit it.

Usage::

    python etap_user_guide/build_guide_corpus.py --pdf "ETAP USER GUIDE.PDF" \
        [--out etap_user_guide/index] [--pages extract/pages.json --outline extract/outline.json]

``--pages``/``--outline`` reuse a previous extraction (see :func:`extract_pdf`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

BUILDER = "etap_user_guide/build_guide_corpus.py"
FORMAT_VERSION = 2
SOURCE_DOCUMENT = "ETAP USER GUIDE.PDF"

#: Running footer of every guide page (bottom of the page, in this order).
_FOOTER_RE = re.compile(r"^(etap( 21 user guide)?|\d+-[0-9a-z]+|\d+)$", re.IGNORECASE)
_PAGE_LABEL_RE = re.compile(r"^(\d+)-([0-9A-Z]+)$")
_CHAPTER_RE = re.compile(r"^(Chapter|Appendix)\s+([A-Z]|\d+)\b\s*-?\s*(.*)$")
_SENTENCE_END = re.compile(r"[.!?](?=\s+[A-Z(\"'])|\.\s*$")

#: Chunking: flush at a paragraph boundary once this many characters accumulated.
TARGET_CHARS = 1600
#: A single paragraph longer than this is split at sentence boundaries.
MAX_PARAGRAPH = 2400
#: Numbered outline headings ("15.2 IEC Short-Circuit Toolbar", "C.1.1 Plug Types") — the
#: enclosing section for a citation. Button/figure bookmarks are deliberately ignored.
_NUMBERED_RE = re.compile(r"^(?:\d+|[A-Z])(?:\.\d+)+\s+\S")


# ── extraction ───────────────────────────────────────────────────────────────
def extract_pdf(pdf: Path, cache_dir: Path) -> tuple[list[str], list[list], str]:
    """Return (page_texts, outline entries ``[depth, title, page]``, md5) for ``pdf``.

    Poppler's ``pdftotext`` is used for the text layer: the guide is AES-256 encrypted
    with copy permissions cleared, which pdfplumber cannot open (the legacy
    ``extract_guide.py`` therefore recorded the guide as "failed"). The bookmark
    outline comes from pypdf, which needs ``cryptography`` for AES (``pypdf[crypto]``).
    """
    if shutil.which("pdftotext") is None:
        raise SystemExit("pdftotext (poppler-utils) is required to extract the guide")
    import pypdf  # noqa: PLC0415 — only needed when building from the PDF

    try:
        reader = pypdf.PdfReader(str(pdf))
    except pypdf.errors.DependencyError as exc:  # AES-encrypted guide without `cryptography`
        raise SystemExit(
            "pypdf needs the `cryptography` package to open the AES-encrypted guide — "
            "install it with: pip install 'pypdf[crypto]'"
        ) from exc

    raw = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", str(pdf), "-"], capture_output=True, check=True
    ).stdout
    # pdftotext emits one form feed per page plus a trailing one. Keep exactly one entry
    # per PDF page (blank pages stay "" — dropping them would shift every page number).
    pages = raw.decode("utf-8", "replace").split("\f")[: len(reader.pages)]
    pages += [""] * (len(reader.pages) - len(pages))

    flat: list[list] = []

    def walk(items, depth: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, depth + 1)
            else:
                try:
                    flat.append(
                        [depth, str(item.title), reader.get_destination_page_number(item) + 1]
                    )
                except Exception:  # noqa: BLE001 — unresolved destination: keep the title, drop the page
                    flat.append([depth, str(item.title), None])

    walk(reader.outline, 0)
    md5 = hashlib.md5(pdf.read_bytes()).hexdigest()
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "pages.json").write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")
    (cache_dir / "outline.json").write_text(
        json.dumps({"entries": flat, "md5": md5, "pages": len(reader.pages)}, ensure_ascii=False),
        encoding="utf-8",
    )
    return pages, flat, md5


# ── page cleaning ────────────────────────────────────────────────────────────
def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def clean_page(text: str, titles: set[str]) -> tuple[str, str | None]:
    """Strip the running header/footer; return (body, printed page label or None).

    Header/footer lines are removed ONLY when they match the known shape (footer
    pattern from the bottom, or the chapter/section titles from the top) so body
    text is never lost.
    """
    lines = text.split("\n")
    page_label = None
    # Footer: walk up over blank lines and known footer items.
    end = len(lines)
    while end > 0:
        stripped = lines[end - 1].strip()
        if not stripped:
            end -= 1
            continue
        if _FOOTER_RE.match(stripped):
            m = _PAGE_LABEL_RE.match(stripped)
            if m and page_label is None:
                page_label = stripped
            end -= 1
            continue
        break
    # Header: up to 2 leading non-blank lines that repeat a bookmark title.
    start = 0
    removed = 0
    while start < end and removed < 2:
        stripped = lines[start].strip()
        if not stripped:
            start += 1
            continue
        if _norm(stripped) in titles and len(stripped) <= 80:
            start += 1
            removed += 1
            continue
        break
    body = "\n".join(lines[start:end]).strip()
    return body, page_label


def paragraphs(body: str) -> list[str]:
    """Paragraphs of a cleaned page: blank-line separated blocks.

    Hard-wrapped lines inside a block (PDF line breaks mid-sentence) and label lists
    (toolbar buttons, figure captions) are joined with single spaces — retrieval is
    lexical, so what matters is that each block's terms stay together.
    """
    blocks: list[str] = []
    current: list[str] = []
    for line in body.split("\n"):
        if line.strip():
            current.append(line.strip())
        elif current:
            blocks.append(" ".join(current))
            current = []
    if current:
        blocks.append(" ".join(current))
    return [b.strip() for b in blocks if b.strip()]


def split_long_paragraph(par: str, limit: int = MAX_PARAGRAPH) -> list[str]:
    """Split an over-long paragraph at sentence boundaries."""
    if len(par) <= limit:
        return [par]
    pieces: list[str] = []
    start = 0
    for m in _SENTENCE_END.finditer(par):
        if m.end() - start >= limit * 0.6:
            pieces.append(par[start : m.end()].strip())
            start = m.end()
    if start < len(par):
        pieces.append(par[start:].strip())
    return [p for p in pieces if p]


# ── chunking ─────────────────────────────────────────────────────────────────
def chunk_chapter(
    pages_text: list[tuple[int, str, str | None]], target: int = TARGET_CHARS
) -> list[dict]:
    """Chunks for one chapter. ``pages_text`` = [(pdf_page, body, page_label), ...].

    Accumulates paragraphs until ``target`` characters, then flushes at the paragraph
    boundary. Each chunk records the exact PDF page range it was drawn from.
    """
    chunks: list[dict] = []
    buf: list[str] = []
    size = 0
    first_page: int | None = None
    last_page: int | None = None
    first_label: str | None = None

    def flush() -> None:
        nonlocal buf, size, first_page, last_page, first_label
        if buf:
            chunks.append(
                {
                    "text": "\n".join(buf),
                    "page": first_page,
                    "page_end": last_page,
                    "page_label": first_label,
                }
            )
        buf, size, first_page, last_page, first_label = [], 0, None, None, None

    for page_no, body, label in pages_text:
        for par in paragraphs(body):
            for piece in split_long_paragraph(par):
                if first_page is None:
                    first_page, first_label = page_no, label
                buf.append(piece)
                size += len(piece) + 1
                last_page = page_no
                if size >= target:
                    flush()
    flush()
    return chunks


# ── outline → chapter / section map ─────────────────────────────────────────
def chapter_map(outline: list[list]) -> list[dict]:
    """Top-level bookmarks (depth 0) become documents: front matter + chapters + appendices."""
    chapters: list[dict] = []
    for depth, title, page in outline:
        if depth == 0 and page:
            m = _CHAPTER_RE.match(title)
            chapters.append(
                {
                    "title": " ".join(title.split()),
                    "number": (m.group(2) if m else None),
                    "start": int(page),
                    "kind": (
                        "appendix"
                        if m and m.group(1) == "Appendix"
                        else "chapter"
                        if m
                        else "front"
                    ),
                }
            )
    chapters.sort(key=lambda c: c["start"])
    for i, ch in enumerate(chapters):
        ch["end"] = (chapters[i + 1]["start"] - 1) if i + 1 < len(chapters) else None
    return chapters


def shard_name(ch: dict) -> str:
    if ch["kind"] == "front":
        return "front_matter"
    prefix = "appendix" if ch["kind"] == "appendix" else "ch"
    return f"{prefix}{str(ch['number']).lower()}"


class SectionIndex:
    """Deepest numbered outline heading in effect for a given page."""

    def __init__(self, outline: list[list]):
        self._entries = sorted(
            ((int(p), i, t) for i, (_d, t, p) in enumerate(outline) if p and _NUMBERED_RE.match(t)),
            key=lambda e: (e[0], e[1]),
        )
        self._pages = [e[0] for e in self._entries]

    def section_for(self, page: int, chapter_start: int) -> str | None:
        """Deepest numbered heading at/before ``page`` within the chapter (None on its first pages)."""
        import bisect  # noqa: PLC0415

        idx = bisect.bisect_right(self._pages, page) - 1
        if idx < 0 or self._entries[idx][0] < chapter_start:
            return None
        return self._entries[idx][2]


# ── build ────────────────────────────────────────────────────────────────────
def build(
    pages: list[str], outline: list[list], md5: str, out: Path, source: str = SOURCE_DOCUMENT
) -> dict:
    chapters = chapter_map(outline)
    if not chapters:
        raise SystemExit("outline has no top-level bookmarks — cannot map chapters")
    titles = {_norm(t) for _, t, _ in outline}
    sections = SectionIndex(outline)
    shards_dir = out / "chapters"
    if shards_dir.exists():
        shutil.rmtree(shards_dir)
    shards_dir.mkdir(parents=True)

    documents: list[dict] = []
    total_chunks = total_chars = 0
    excluded: list[dict] = []
    for ch in chapters:
        end = ch["end"] or len(pages)
        ch_pages = []
        for page_no in range(ch["start"], end + 1):
            body, label = clean_page(pages[page_no - 1], titles)
            if body:
                ch_pages.append((page_no, body, label))
        if ch["kind"] == "front":
            excluded.append(
                {
                    "title": ch["title"],
                    "pages": [ch["start"], end],
                    "reason": "front matter (cover + table of contents)",
                }
            )
            continue
        chunks = chunk_chapter(ch_pages)
        for c in chunks:
            c["section"] = sections.section_for(c["page"], ch["start"])
        shard = f"chapters/{shard_name(ch)}.json"
        payload = {
            "chapter": ch["title"],
            "chapter_number": ch["number"],
            "pages": [ch["start"], end],
            "chunk_count": len(chunks),
            "characters": sum(len(c["text"]) for c in chunks),
            "chunks": [c["text"] for c in chunks],
            "chunk_meta": [{k: v for k, v in c.items() if k != "text"} for c in chunks],
        }
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        (out / shard).write_bytes(data)
        documents.append(
            {
                "filename": source,
                "source": source,
                "chapter": ch["title"],
                "chapter_number": ch["number"],
                "pages": [ch["start"], end],
                "chunk_count": payload["chunk_count"],
                "characters": payload["characters"],
                "shard": shard,
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
            }
        )
        total_chunks += payload["chunk_count"]
        total_chars += payload["characters"]

    manifest = {
        "format_version": FORMAT_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "builder": BUILDER,
        "source_document": source,
        "source_md5": md5,
        "source_pages": len(pages),
        "total_documents": len(documents),
        "total_chunks": total_chunks,
        "total_characters": total_chars,
        "excluded": excluded,
        "documents": documents,
    }
    (out / "master_index.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--pdf", type=Path, help="official ETAP USER GUIDE.PDF")
    ap.add_argument("--pages", type=Path, help="cached extract/pages.json (skips pdftotext)")
    ap.add_argument("--outline", type=Path, help="cached extract/outline.json (skips pypdf)")
    ap.add_argument("--out", type=Path, default=Path("etap_user_guide/index"))
    ap.add_argument(
        "--cache", type=Path, default=Path("extract"), help="where --pdf extraction is cached"
    )
    args = ap.parse_args()

    if args.pages and args.outline:
        pages = json.loads(args.pages.read_text(encoding="utf-8"))
        cached = json.loads(args.outline.read_text(encoding="utf-8"))
        outline, md5 = cached["entries"], cached["md5"]
    elif args.pdf:
        pages, outline, md5 = extract_pdf(args.pdf, args.cache)
    else:
        ap.error("pass --pdf or both --pages and --outline")

    manifest = build(pages, outline, md5, args.out)
    sizes = sorted(d["bytes"] for d in manifest["documents"])
    print(
        f"corpus v{manifest['format_version']}: {manifest['total_documents']} documents, "
        f"{manifest['total_chunks']:,} chunks, {manifest['total_characters']:,} chars → {args.out}"
    )
    print(f"largest shard: {sizes[-1] / 1e6:.2f} MB (HF non-LFS limit 10 MB)")
    return 0 if sizes[-1] < 10_000_000 else 1


if __name__ == "__main__":
    sys.exit(main())
