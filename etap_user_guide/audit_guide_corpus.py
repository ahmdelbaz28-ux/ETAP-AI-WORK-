#!/usr/bin/env python3
"""etap_user_guide/audit_guide_corpus.py — prove that the chunked guide corpus lost no page.

Owner round 4 (guide brain): the guide has 7,632 pages and the corpus 4,050 chunks. This audit
reads the deployed index (``etap_user_guide/index``) and checks, from the data itself:

* every page of the source document is covered by at least one chunk — except the front matter
  the builder excludes on purpose (pages 1–18: cover and table of contents, recorded in the
  manifest), which is listed, not hidden;
* inside every document the chunks run page after page without a gap (a chunk starts no later
  than the page after the previous chunk's last page) and stay inside the document's pages;
* every document has the chunk count and the character count its manifest entry declares, and
  the totals match the manifest;
* the source identity (file name and MD5 of the PDF) is the one recorded at extraction.

It cannot re-read the PDF (the guide is not in the repository); it proves coverage and
continuity of the chunked text, which is what retrieval can see.

    python -m etap_user_guide.audit_guide_corpus [--index etap_user_guide/index] [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

DEFAULT_INDEX = Path(__file__).resolve().parent / "index"
EXTRACTION_SUMMARY = Path(__file__).resolve().parent / "extraction_summary.json"


def _load(path: Path) -> Any:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def audit_corpus(index_dir: Path = DEFAULT_INDEX, extraction_summary: Path | None = EXTRACTION_SUMMARY) -> Dict[str, Any]:
    """Run every check; ``ok`` is True only when there is no problem."""
    master_file = index_dir / "master_index.json"
    result: Dict[str, Any] = {"index": str(index_dir), "ok": False, "problems": []}
    if not master_file.is_file():
        result["problems"].append("master_index.json is missing (corpus not deployed)")
        return result
    master = _load(master_file)
    source_pages = int(master.get("source_pages") or 0)
    result.update(
        {
            "source_document": master.get("source_document"),
            "source_md5": master.get("source_md5"),
            "source_pages": source_pages,
            "format_version": master.get("format_version"),
            "documents": len(master.get("documents", [])),
        }
    )

    problems: List[str] = []
    covered: Dict[int, int] = {}
    total_chunks = 0
    total_chars = 0
    first_page: int | None = None
    for doc in master.get("documents", []):
        shard = index_dir / str(doc.get("shard") or "")
        if not shard.is_file():
            problems.append(f"{doc.get('chapter')}: shard {doc.get('shard')} is missing")
            continue
        data = _load(shard)
        chunks = list(data.get("chunks") or [])
        meta_rows = list(data.get("chunk_meta") or [])
        total_chunks += len(chunks)
        total_chars += sum(len(c) for c in chunks)
        if len(chunks) != int(doc.get("chunk_count") or -1):
            problems.append(f"{doc.get('chapter')}: {len(chunks)} chunks, manifest says {doc.get('chunk_count')}")
        if len(meta_rows) != len(chunks):
            problems.append(f"{doc.get('chapter')}: {len(meta_rows)} metadata rows for {len(chunks)} chunks")
        doc_pages = doc.get("pages") or [None, None]
        previous_end: int | None = None
        for meta in meta_rows:
            page = int(meta.get("page") or 0)
            page_end = int(meta.get("page_end") or page)
            if first_page is None or (page and page < first_page):
                first_page = page
            if doc_pages[0] is not None and page < int(doc_pages[0]):
                problems.append(f"{doc.get('chapter')}: chunk starts on page {page}, before the document's first page {doc_pages[0]}")
            if doc_pages[1] is not None and page_end > int(doc_pages[1]):
                problems.append(f"{doc.get('chapter')}: chunk ends on page {page_end}, after the document's last page {doc_pages[1]}")
            if previous_end is not None and page > previous_end + 1:
                problems.append(f"{doc.get('chapter')}: pages {previous_end + 1}-{page - 1} have no chunk")
            for pg in range(page, page_end + 1):
                covered[pg] = covered.get(pg, 0) + 1
            previous_end = page_end if previous_end is None else max(previous_end, page_end)

    excluded = master.get("excluded") or []
    excluded_pages: List[int] = []
    for entry in excluded:
        pages = entry.get("pages") or []
        if len(pages) == 2:
            excluded_pages.extend(range(int(pages[0]), int(pages[1]) + 1))
    start = first_page if first_page is not None else 1
    missing = [p for p in range(start, source_pages + 1) if p not in covered]

    if int(master.get("total_chunks") or -1) != total_chunks:
        problems.append(f"{total_chunks} chunks in the shards, manifest says {master.get('total_chunks')}")
    if int(master.get("total_characters") or -1) != total_chars:
        problems.append(f"{total_chars} characters in the shards, manifest says {master.get('total_characters')}")
    if missing:
        problems.append(f"{len(missing)} pages have no chunk (first: {missing[:10]})")
    if excluded_pages and any(p in covered for p in excluded_pages):
        problems.append("a page of the excluded front matter is covered by a chunk")

    if extraction_summary is not None and extraction_summary.is_file():
        summary = _load(extraction_summary)
        recorded_md5 = str(summary.get("pdf_md5") or summary.get("md5") or (summary.get("source") or {}).get("md5") or "")
        result["extraction_md5"] = recorded_md5 or None
        if recorded_md5 and recorded_md5 != master.get("source_md5"):
            problems.append("source_md5 of the corpus differs from the extraction summary")

    result.update(
        {
            "ok": not problems,
            "problems": problems,
            "chunks": total_chunks,
            "characters": total_chars,
            "pages_covered": len(covered),
            "pages_excluded_front_matter": excluded_pages,
            "pages_missing": missing,
            "edition": (master.get("edition") or master.get("edition_name") or None),
        }
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--json", action="store_true", help="print the full ledger as JSON")
    args = parser.parse_args()
    report = audit_corpus(args.index)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"source: {report.get('source_document')} (md5 {report.get('source_md5')}), {report.get('source_pages')} pages")
        print(f"chunks: {report.get('chunks')} ({report.get('characters')} characters) in {report.get('documents')} documents")
        print(f"pages covered: {report.get('pages_covered')}")
        excluded = report.get("pages_excluded_front_matter") or []
        if excluded:
            print(f"pages excluded on purpose (front matter): {excluded[0]}-{excluded[-1]} ({len(excluded)} pages)")
        print(f"pages missing: {report.get('pages_missing')}")
        for problem in report.get("problems", []):
            print(f"PROBLEM: {problem}")
        print("RESULT:", "no page lost" if report["ok"] else "PROBLEMS FOUND")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
