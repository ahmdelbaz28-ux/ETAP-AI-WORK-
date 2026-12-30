"""etap_user_guide/fetch_corpus.py — fetch the private ETAP User Guide corpus at Docker build time.

The guide text is proprietary, so the built corpus (``index/``) is NOT in any public
repository. It lives in a PRIVATE Hugging Face dataset and is downloaded here into the
image, with every shard verified against the SHA-256 recorded in the manifest.

Standard library only (the image has no ``huggingface_hub`` at this build stage).

Secret handling — the token is read from ``--token-file`` (a BuildKit secret mount)::

    RUN --mount=type=secret,id=HF_CORPUS_TOKEN,required=false \\
        python /app/etap_user_guide/fetch_corpus.py --token-file /run/secrets/HF_CORPUS_TOKEN

* Secret present  → download + verify; any failure exits non-zero so a broken corpus
  never ships silently.
* Secret absent   → exit 0 with "corpus not deployed": local/CI builds keep working and
  the platform keeps reporting ``corpus_not_deployed`` honestly.

Environment overrides: ``ETAP_GUIDE_CORPUS_REPO`` (dataset id), ``ETAP_GUIDE_CORPUS_REF``
(default ``main``), ``HF_ENDPOINT`` (default https://huggingface.co).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_REPO = "ahmdelbaz28/etap-user-guide-corpus"
MANIFEST = "index/master_index.json"


class FetchError(RuntimeError):
    """Raised when the corpus cannot be downloaded or verified."""


def _url(repo: str, ref: str, path: str) -> str:
    return f"{os.environ.get('HF_ENDPOINT', 'https://huggingface.co').rstrip('/')}/datasets/{repo}/resolve/{ref}/{urllib.parse.quote(path)}"


def _download(url: str, token: str | None, retries: int = 3) -> bytes:
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": "etap-guide-corpus/1"})
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310 — fixed https endpoint
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404):
                raise FetchError(f"{exc.code} for {url.split('/resolve/')[0]}") from exc
            last = exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
        if attempt < retries:
            import time  # noqa: PLC0415

            time.sleep(2 * attempt)
    raise FetchError(f"download failed after {retries} attempts: {last.__class__.__name__}")


def fetch(dest: Path, repo: str, ref: str, token: str | None) -> dict:
    """Download manifest + shards into ``dest`` atomically. Returns the manifest."""
    manifest = json.loads(_download(_url(repo, ref, MANIFEST), token))
    documents = manifest.get("documents") or []
    if not documents:
        raise FetchError("manifest lists no documents")

    staging = Path(tempfile.mkdtemp(prefix="guide-corpus-", dir=dest.parent))
    try:
        (staging / "chapters").mkdir()
        (staging / "master_index.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        total = 0
        for doc in documents:
            shard = doc.get("shard")
            if not shard:
                continue  # legacy inline document: text already inside the manifest
            data = _download(_url(repo, ref, f"index/{shard}"), token)
            digest = hashlib.sha256(data).hexdigest()
            if digest != doc.get("sha256"):
                raise FetchError(f"sha256 mismatch for {shard}")
            (staging / shard).write_bytes(data)
            total += len(data)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(staging), str(dest))
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    # mkdtemp created the staging dir as 0700 (root in a Docker build). The runtime
    # user must be able to traverse and read the installed corpus, so normalise modes.
    dest.chmod(0o755)
    for path in dest.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    manifest["_fetched_bytes"] = total
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--dest", type=Path, default=Path(__file__).resolve().parent / "index")
    ap.add_argument("--repo", default=os.environ.get("ETAP_GUIDE_CORPUS_REPO", DEFAULT_REPO))
    ap.add_argument("--ref", default=os.environ.get("ETAP_GUIDE_CORPUS_REF", "main"))
    ap.add_argument("--token-file", type=Path, default=Path("/run/secrets/HF_CORPUS_TOKEN"))
    args = ap.parse_args(argv)

    if not args.token_file.is_file():
        print(
            f"[guide-corpus] no build secret at {args.token_file} — corpus NOT deployed (retrieval will report corpus_not_deployed)"
        )
        return 0
    token = args.token_file.read_text(encoding="utf-8").strip()
    if not token:
        print("[guide-corpus] build secret is empty — corpus NOT deployed")
        return 0

    args.dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        manifest = fetch(args.dest, args.repo, args.ref, token)
    except FetchError as exc:
        print(f"[guide-corpus] FAILED: {exc}", file=sys.stderr)
        return 1
    print(
        f"[guide-corpus] fetched {manifest.get('total_documents')} documents / "
        f"{manifest.get('total_chunks')} chunks ({manifest.get('_fetched_bytes', 0) / 1e6:.1f} MB) from {args.repo}@{args.ref}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
