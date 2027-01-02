"""etap_user_guide/benchmarks/run_arabic_questions.py — the Arabic question benchmark of the
guide brain (owner item 5): does a page of the expected chapter appear among the first five
hits of every question?

    python3 -m etap_user_guide.benchmarks.run_arabic_questions [--guide-path DIR] [--embedder NAME]

The corpus is proprietary and is read from wherever it is deployed (the Space image, a local
fetch); nothing of it is printed — only the question, the expected chapter and the pages found.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from etap_user_guide import etap_guide_rag as rag  # noqa: E402

QUESTIONS = Path(__file__).resolve().parent / "arabic_questions.json"


def chapter_pages(master: dict) -> dict[str, tuple[int, int]]:
    return {doc["chapter"]: (doc["pages"][0], doc["pages"][1]) for doc in master["documents"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--guide-path", default=None)
    parser.add_argument("--embedder", default=None, help="a multilingual sentence-transformers model (unset = lexical only)")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()
    guide_path = Path(args.guide_path) if args.guide_path else rag.DEFAULT_GUIDE_PATH
    master = json.loads((guide_path / "index" / "master_index.json").read_text(encoding="utf-8"))
    pages = chapter_pages(master)
    engine = rag.ETAPGuideRAG(guide_path=guide_path, embedder_name=args.embedder)
    questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))["questions"]
    rows, hits = [], 0
    for item in questions:
        expected = pages[item["chapter"]]
        found = engine.search(rag.bridge_query(item["q"]), top_k=args.top_k)
        found_pages = [h.get("page") for h in found]
        ok = any(p is not None and expected[0] <= p <= expected[1] for p in found_pages)
        hits += ok
        rows.append({"q": item["q"], "expected": item["chapter"], "expected_pages": list(expected), "pages": found_pages, "hit": ok})
        if not ok:
            print(f"MISS  {item['q']}  -> expected {item['chapter']} {expected}, got {found_pages}")
    summary = {"questions": len(questions), f"hit_at_{args.top_k}": hits, "rate": round(hits / len(questions), 4), "embedder": args.embedder or "lexical"}
    print(json.dumps(summary, ensure_ascii=False))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if hits == len(questions) else 1


if __name__ == "__main__":
    raise SystemExit(main())
