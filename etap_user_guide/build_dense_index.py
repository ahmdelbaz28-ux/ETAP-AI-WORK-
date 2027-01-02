"""etap_user_guide/build_dense_index.py — encode the guide corpus with the multilingual
embedder BEFORE the first question (image build or a warm-up step).

Measured 2027-01-02 on 2 CPUs with intfloat/multilingual-e5-small on the deployed corpus
(61 documents / 4050 chunks): the first search encodes the whole corpus in 930 s with a peak
of 1.68 GB; every later search answers in about 0.1 s from the cached vectors (6.2 MB). A
production Space must therefore build the index before it serves questions.

    ETAP_GUIDE_EMBEDDER=intfloat/multilingual-e5-small \\
        python3 -m etap_user_guide.build_dense_index [--guide-path DIR]

Nothing of the corpus is printed.
"""
from __future__ import annotations

import argparse
import os
import resource
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from etap_user_guide import etap_guide_rag as rag  # noqa: E402


def _rss_mb() -> int:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--guide-path", default=None)
    parser.add_argument("--embedder", default=os.environ.get(rag.DENSE_EMBEDDER_ENV) or None)
    args = parser.parse_args()
    if not args.embedder:
        print(f"{rag.DENSE_EMBEDDER_ENV} is not set: nothing to build (lexical search only)")
        return 0
    guide_path = Path(args.guide_path) if args.guide_path else rag.DEFAULT_GUIDE_PATH
    started = time.time()
    engine = rag.ETAPGuideRAG(guide_path=guide_path, embedder_name=args.embedder)
    engine.search("load flow", top_k=1)  # encodes the corpus once and caches the vectors
    cache = guide_path / "index" / f"embeddings-{engine.dense.slug}.npy"
    print(f"dense index built in {time.time() - started:.0f} s, peak RSS {_rss_mb()} MB, cache {cache.name}")
    return 0 if cache.is_file() else 1


if __name__ == "__main__":
    raise SystemExit(main())
