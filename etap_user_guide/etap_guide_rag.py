"""
ETAP User Guide RAG Engine
===========================
Specialized RAG (Retrieval-Augmented Generation) engine for ETAP User Guide.

This engine:
1. Loads extracted text from ETAP guide
2. Creates embeddings for semantic search
3. Retrieves relevant information for queries
4. Provides authoritative answers based on official documentation

MANDATORY RULE:
- This guide is the PRIMARY reference for all ETAP operations
- All decisions must be validated against this guide
- No ETAP operation should proceed without consulting this guide
- If information is not found, explicitly state it
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

logger = logging.getLogger("etap_user_guide.etap_guide_rag")

# Try to import vector database libraries
try:
    import chromadb  # noqa: F401
    from chromadb.config import Settings  # noqa: F401

    CHROMA_AVAILABLE = True
except ImportError:
    CHROMA_AVAILABLE = False

try:
    from sentence_transformers import SentenceTransformer

    SENTENCE_TRANSFORMERS_AVAILABLE = True
except ImportError:
    SENTENCE_TRANSFORMERS_AVAILABLE = False

#: Default corpus location: the package directory (``index/`` sits next to this file), so
#: retrieval works regardless of the process CWD (Docker WORKDIR, gunicorn, pytest).
DEFAULT_GUIDE_PATH = Path(__file__).resolve().parent

#: Lexical retrieval (BM25-style over an inverted index built on first search).
_TERM_RE = re.compile(r"[a-z0-9]+")
_STOP_WORDS = frozenset(
    """a an and any are as at be but by can do does for from how i if in into is it its of on
    or that the this to use using what when where which who why will with you your etap please
    tell me about want need should could would does did done get set open click""".split()
)
_MIN_TERM_LEN = 2
_BM25_K1 = 1.5
_BM25_B = 0.75


def _terms(text: str) -> list[str]:
    """Lower-cased alphanumeric terms with stop-words removed (``short-circuit`` → ``short circuit``)."""
    return [
        t
        for t in _TERM_RE.findall(text.lower())
        if len(t) >= _MIN_TERM_LEN and t not in _STOP_WORDS
    ]


# ── Arabic questions over an English corpus ───────────────────────────────────
#: Arabic engineering term → English corpus term. The guide corpus is English (ETAP 21.0.1 EN);
#: an Arabic question is searched with these English terms added (owner round 4, guide brain).
AR_EN_GLOSSARY: tuple[tuple[str, str], ...] = (
    ("تيار القصر", "short circuit"),
    ("القصر", "short circuit"),
    ("القوس الكهربائي", "arc flash"),
    ("ومضة القوس", "arc flash"),
    ("وميض القوس", "arc flash"),
    ("الوميض", "arc flash"),
    ("تدفق الحمل", "load flow"),
    ("سريان الحمل", "load flow"),
    ("تدفق القدرة", "load flow"),
    ("الحماية", "protection"),
    ("المرحل", "relay"),
    ("مرحل", "relay"),
    ("المرحلات", "relay"),
    ("تنسيق الحماية", "protection coordination"),
    ("تنسيق", "coordination"),
    ("التأريض", "grounding"),
    ("شبكة التأريض", "ground grid"),
    ("المحول", "transformer"),
    ("محول", "transformer"),
    ("الجهد", "voltage"),
    ("هبوط الجهد", "voltage drop"),
    ("التيار", "current"),
    ("القدرة", "power"),
    ("التوافقيات", "harmonics"),
    ("التشوهات التوافقية", "harmonics"),
    ("المحرك", "motor"),
    ("محرك", "motor"),
    ("بدء المحرك", "motor starting"),
    ("إقلاع المحرك", "motor starting"),
    ("الكابل", "cable"),
    ("كابل", "cable"),
    ("حجم الكابل", "cable sizing"),
    ("اختيار الكابل", "cable sizing"),
    ("الشبكة", "network"),
    ("المحطة", "substation"),
    ("القاطع", "circuit breaker"),
    ("قاطع الدائرة", "circuit breaker"),
    ("الاستقرار", "stability"),
    ("الاستقرار العابر", "transient stability"),
    ("البطارية", "battery"),
    ("تخزين الطاقة", "energy storage"),
    ("الطاقة المتجددة", "renewable"),
    ("الطاقة الشمسية", "solar"),
    ("محاكاة", "simulation"),
    ("دراسة", "study"),
    ("التقرير", "report"),
    ("المخطط أحادي الخط", "one-line diagram"),
    ("مخطط أحادي الخط", "one-line diagram"),
    ("مكتبة العناصر", "library"),
    ("تدفق القدرة الأمثل", "optimal power flow"),
    ("التحكم", "control"),
    ("التحميل", "load"),
    ("الحمل", "load"),
    ("الأحمال", "loads"),
    ("الطاقة", "energy"),
    ("قاطع", "breaker"),
    ("الخط", "line"),
    ("الناقل", "bus"),
    ("المولد", "generator"),
    ("المولدات", "generators"),
    ("خط النقل", "transmission line"),
    ("خطوط النقل", "transmission lines"),
    ("التوزيع", "distribution"),
    ("جودة الطاقة", "power quality"),
    ("المراقبة", "monitoring"),
    ("الإنذارات", "alarms"),
    ("الأعطال", "faults"),
    ("تحليل الأعطال", "fault analysis"),
    ("العزل", "insulation"),
    ("الحرارة", "temperature"),
    ("الدائرة", "circuit"),
    ("الدوائر", "circuits"),
    ("المقاومة", "resistance"),
    ("المفاعلة", "reactance"),
    ("الممانعة", "impedance"),
    ("الفقد", "loss"),
    ("الكفاءة", "efficiency"),
    ("العابر", "transient"),
    ("التردد", "frequency"),
    ("معامل القدرة", "power factor"),
    # owner item 5 (2027-01-02): the owner's four terms, then the terms of the Arabic
    # question benchmark (etap_user_guide/benchmarks/arabic_questions.json)
    ("الموتور", "motor"),
    ("موتور", "motor"),
    ("بدء التشغيل", "motor starting"),
    ("بدء تشغيل", "motor starting"),
    ("تشغيل الموتور", "motor starting"),
    ("تسارع المحرك", "motor acceleration"),
    ("تسارع الموتور", "motor acceleration"),
    ("قضيب التأريض", "ground rod"),
    ("قضيب التجميع", "busbar"),
    ("قضيب تجميع", "busbar"),
    ("قضيب", "busbar"),
    ("التوصيل", "connection"),
    ("توصيل", "connection"),
    ("التوصيلات", "connections"),
    ("توصيلات", "wiring"),
    ("الطباعة", "printing"),
    ("أطبع", "print"),
    ("أصدّر", "export"),
    ("المشروع", "project"),
    ("قاعدة البيانات", "database"),
    ("المستخدم", "user"),
    ("الصلاحية", "permission"),
    ("الصلاحيات", "permissions"),
    ("الخيارات", "options preferences"),
    ("التفضيلات", "preferences"),
    ("شريط القوائم", "menu bar"),
    ("القوائم", "menus"),
    ("النموذج الديناميكي", "dynamic model"),
    ("النماذج الديناميكية", "dynamic models"),
    ("يحدده المستخدم", "user-defined"),
    ("تقدير المعاملات", "parameter estimation"),
    ("المعاملات", "parameters"),
    ("التيار المستمر", "DC"),
    ("اللوحة", "panel"),
    ("اللوحات", "panel"),
    ("الاستيراد", "import"),
    ("أستورد", "import"),
    ("نظام التحكم", "control system diagram"),
    ("المزامنة", "synchronization"),
    ("أزامن", "synchronize"),
    ("الخريطة", "map"),
    ("الجغرافية", "geographical"),
    ("تأريض النظام", "system grounding"),
    ("الموصل الواقي", "protective conductor"),
    ("الصدمة", "shock"),
    ("القنوات", "raceway"),
    ("المدفوعة", "underground"),
    ("السحب", "pulling"),
    ("التشابك", "interlock"),
    ("التعشيق", "interlock"),
    ("التبديل", "switching"),
    ("المفاتيح", "switching"),
    ("الطوارئ", "contingency"),
    ("السكربت", "script"),
    ("سكربت", "script"),
    ("بايثون", "python"),
    ("استقرار الجهد", "voltage stability"),
    ("كود الشبكة", "grid code"),
    ("المعايير", "standards"),
    ("التاب", "tap"),
    ("المكثف", "capacitor"),
    ("المكثفات", "capacitor"),
    ("الموثوقية", "reliability"),
    ("مكتبة", "library"),
    ("مقطع الكابل", "cable sizing ampacity"),
    ("سعة الكابل", "cable ampacity"),
    ("الضبط", "tuning"),
    ("أقيّم", "assessment"),
    ("قيّم", "assessment"),
    ("المعيار", "standard"),
    ("النموذج", "model"),
    ("أكواد الكهرباء", "electrical code"),
    ("حسب الدولة", "by country"),
)
_ARABIC_RE = re.compile(r"[\u0600-\u06FF]")
_AR_DIACRITICS = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_AR_LETTER_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})


def normalize_arabic(text: str) -> str:
    """One spelling per word: no diacritics or tatweel, unified alef / ya / ta marbuta."""
    return _AR_DIACRITICS.sub("", text or "").translate(_AR_LETTER_MAP)


def has_arabic(text: str) -> bool:
    return bool(_ARABIC_RE.search(text or ""))


def bridge_query(question: str) -> str:
    """The question with the English corpus terms of every Arabic glossary term it contains.

    The guide corpus is English, so an Arabic question finds nothing on its own words; the
    English terms are added (never substituted) so both halves of the search see them.
    """
    if not has_arabic(question):
        return question
    normalized = normalize_arabic(question)
    extra = [en for ar, en in AR_EN_GLOSSARY if normalize_arabic(ar) in normalized]
    return (question + " " + " ".join(dict.fromkeys(extra))).strip()


# ── hybrid retrieval (owner round 4: BM25 + multilingual embeddings) ──────────
#: Multilingual embedder for the dense half of the hybrid search. Unset → lexical search only.
#: ``intfloat/multilingual-e5-small`` or ``BAAI/bge-m3`` are multilingual (an Arabic question
#: matches the English corpus); the previous ``all-MiniLM-L6-v2`` is English-only and was never
#: called.
DENSE_EMBEDDER_ENV = "ETAP_GUIDE_EMBEDDER"
_RRF_K = 60
_CANDIDATES = 50


class DenseIndex:
    """Chunk embeddings of one multilingual model, cached next to the corpus."""

    def __init__(self, model_name: str, cache_dir: Path, embedder=None):
        self.model_name = model_name
        self.cache_dir = cache_dir
        self._embedder = embedder
        self._model = None

    @property
    def slug(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.model_name.lower()).strip("-")

    def _load_model(self):
        if self._embedder is None:
            if not SENTENCE_TRANSFORMERS_AVAILABLE:
                raise RuntimeError("sentence-transformers is not installed")
            self._embedder = SentenceTransformer(self.model_name)
        return self._embedder

    def _cache_files(self) -> tuple[Path, Path]:
        return self.cache_dir / f"embeddings-{self.slug}.npy", self.cache_dir / f"embeddings-{self.slug}.json"

    def _prefix(self, text: str, kind: str) -> str:
        # E5 models expect "query: " / "passage: "; bge-m3 and most others take plain text.
        return f"{kind}: {text}" if "e5" in self.slug else text

    def build(self, chunks: list[str]) -> DenseIndex:
        """Load the cached embeddings of exactly these chunks, or encode and cache them."""
        import numpy as np

        emb_file, meta_file = self._cache_files()
        if emb_file.is_file() and meta_file.is_file():
            with open(meta_file, encoding="utf-8") as f:
                meta = json.load(f)
            if meta.get("model") == self.model_name and meta.get("chunks") == len(chunks):
                vectors = np.load(emb_file)
                if vectors.shape[0] == len(chunks):
                    self.vectors = vectors
                    return self
        embedder = self._load_model()
        vectors = embedder.encode(
            [self._prefix(c, "passage") for c in chunks],
            batch_size=32,
            show_progress_bar=False,
            normalize_embeddings=True,
        )
        self.vectors = np.asarray(vectors, dtype="float32")
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            np.save(emb_file, self.vectors)
            with open(meta_file, "w", encoding="utf-8") as f:
                json.dump({"model": self.model_name, "chunks": len(chunks), "dim": int(self.vectors.shape[1])}, f)
        except OSError as exc:
            logger.warning("ETAP Guide embeddings not cached: %s", exc)
        return self

    def encode_query(self, query: str):
        import numpy as np

        return np.asarray(
            self._load_model().encode([self._prefix(query, "query")], normalize_embeddings=True),
            dtype="float32",
        )[0]

    def scores(self, query: str) -> list[float]:
        """Cosine similarity of the query with every chunk (unit-length vectors)."""
        if not hasattr(self, "vectors"):
            return []
        return (self.vectors @ self.encode_query(query)).tolist()


class ETAPGuideRAG:
    """
    RAG Engine specialized for ETAP User Guide.

    This is the AUTHORITATIVE source for all ETAP operations.
    All agents MUST consult this engine before any ETAP operation.
    """

    # MANDATORY INSTRUCTIONS FOR ALL AGENTS
    MANDATORY_INSTRUCTIONS = """
    ╔════════════════════════════════════════════════════════════════════════════╗
    ║                    ETAP USER GUIDE - MANDATORY RULES                       ║
    ╠════════════════════════════════════════════════════════════════════════════╣
    ║                                                                            ║
    ║  1. This guide is the PRIMARY and AUTHORITATIVE reference for ALL ETAP     ║
    ║     operations. No other source takes precedence.                          ║
    ║                                                                            ║
    ║  2. BEFORE performing ANY ETAP operation, you MUST:                        ║
    ║     - Query this guide for the correct procedure                           ║
    ║     - Verify the steps match the official documentation                    ║
    ║     - Follow the exact sequence specified in the guide                     ║
    ║                                                                            ║
    ║  3. If this guide provides specific instructions:                          ║
    ║     - Follow them EXACTLY as written                                       ║
    ║     - Do NOT deviate or improvise                                          ║
    ║     - Do NOT use alternative methods unless explicitly allowed             ║
    ║                                                                            ║
    ║  4. If information is NOT FOUND in this guide:                             ║
    ║     - Explicitly state: "Not documented in ETAP User Guide"               ║
    ║     - Do NOT guess or assume                                               ║
    ║     - Recommend consulting ETAP support or additional documentation        ║
    ║                                                                            ║
    ║  5. When providing answers:                                                ║
    ║     - Cite the specific section/page from the guide                        ║
    ║     - Quote exact text when relevant                                       ║
    ║     - Provide step-by-step instructions as documented                      ║
    ║                                                                            ║
    ║  6. For troubleshooting:                                                   ║
    ║     - First check the guide for known issues                               ║
    ║     - Follow documented solutions                                          ║
    ║     - If not documented, state it clearly                                  ║
    ║                                                                            ║
    ║  7. VIOLATION of these rules is NOT PERMITTED.                             ║
    ║                                                                            ║
    ╚════════════════════════════════════════════════════════════════════════════╝
    """

    def __init__(self, guide_path: str | Path | None = None, embedder_name: str | None = None):
        """
        Initialize the ETAP Guide RAG engine.

        Args:
            guide_path: Root of the guide package (holds ``index/master_index.json``).
                Defaults to this package directory so retrieval does not depend on CWD.
        """
        self.guide_path = Path(guide_path) if guide_path is not None else DEFAULT_GUIDE_PATH
        self.chunks_dir = self.guide_path / "chunks"
        self.index_dir = self.guide_path / "index"

        # Storage for loaded content
        self.documents: list[dict] = []
        self.chunks: list[str] = []
        self.chunk_metadata: list[dict] = []
        self.manifest: dict = {}  # parsed master_index.json ({} when the corpus is not deployed)

        self.embeddings = None
        self.vector_db = None

        # Lexical inverted index (built lazily on first search)
        self._postings: dict[str, dict[int, int]] = {}
        self._df: Counter[str] = Counter()
        self._doc_len: list[int] = []
        self._avg_len = 0.0
        # Owner round 4 (guide brain): the dense half of the hybrid search. None unless a
        # multilingual embedder is configured (ETAP_GUIDE_EMBEDDER) or injected (tests).
        self.embedder_name = (
            embedder_name if embedder_name is not None else os.environ.get(DENSE_EMBEDDER_ENV, "").strip()
        )
        if self.embedder_name.lower() in ("none", "off", "bm25"):
            self.embedder_name = ""
        self.dense: DenseIndex | None = None
        self._dense_failed = False

        # Load the guide
        self._load_guide()

    # ── corpus loading ──────────────────────────────────────────────────────
    def _load_guide(self):
        """Load the deployed ETAP guide corpus (format v2 shards, or legacy inline chunks)."""
        master_index_file = self.index_dir / "master_index.json"
        if not master_index_file.exists():
            logger.info("ETAP Guide corpus not deployed: %s is missing", master_index_file)
            return

        with open(master_index_file, encoding="utf-8") as f:
            master_index = json.load(f)
        self.manifest = master_index

        for doc in master_index.get("documents", []):
            texts, meta_rows = self._load_document(doc)
            self.documents.append(
                {
                    "filename": doc.get("filename"),
                    "source": doc.get("source"),
                    "chapter": doc.get("chapter"),
                    "pages": doc.get("pages"),
                    "characters": doc.get("characters"),
                }
            )
            for idx, (text, meta) in enumerate(zip(texts, meta_rows)):
                self.chunks.append(text)
                self.chunk_metadata.append(
                    {
                        **meta,
                        "document": doc.get("filename"),
                        "chunk_index": idx,
                        "source": doc.get("source"),
                    }
                )

        if self.chunks:
            logger.info(
                "ETAP Guide corpus loaded: %d documents, %d chunks (format v%s, source md5 %s)",
                len(self.documents),
                len(self.chunks),
                master_index.get("format_version", 1),
                master_index.get("source_md5", "n/a"),
            )

    def _load_document(self, doc: dict) -> tuple[list[str], list[dict]]:
        """(chunk_texts, per-chunk citation metadata) for one manifest document."""
        shard = doc.get("shard")
        if shard:
            shard_file = self.index_dir / shard
            if not shard_file.is_file():
                logger.warning("ETAP Guide shard missing: %s", shard_file)
                return [], []
            with open(shard_file, encoding="utf-8") as f:
                data = json.load(f)
            texts = list(data.get("chunks") or [])
            meta_rows = list(data.get("chunk_meta") or [])
            if len(meta_rows) != len(
                texts
            ):  # malformed shard: fall back to document-level citation
                meta_rows = [{} for _ in texts]
            for meta in meta_rows:
                meta.setdefault("chapter", data.get("chapter") or doc.get("chapter"))
            return texts, meta_rows
        # Legacy (format v1): chunks inline, no per-chunk citation → cite the document.
        texts = list(doc.get("chunks") or [])
        return texts, [
            {"chapter": doc.get("chapter") or doc.get("doc_title") or doc.get("filename")}
            for _ in texts
        ]

    def _create_embeddings(self):
        """Create embeddings for all chunks using sentence transformers."""
        if not SENTENCE_TRANSFORMERS_AVAILABLE:
            print("Warning: sentence-transformers not available. Using simple search.")
            return

        print("Creating embeddings for semantic search...")

        try:
            # Load model
            model = SentenceTransformer("all-MiniLM-L6-v2")

            # Create embeddings in batches
            batch_size = 100
            all_embeddings = []

            for i in range(0, len(self.chunks), batch_size):
                batch = self.chunks[i : i + batch_size]
                batch_embeddings = model.encode(batch, show_progress_bar=True)
                all_embeddings.extend(batch_embeddings)

            self.embeddings = all_embeddings
            print(f"✓ Created {len(self.embeddings)} embeddings")

        except Exception as e:
            print(f"Error creating embeddings: {e}")

    def search(self, query: str, top_k: int = 5) -> list[dict]:
        """
        Search the ETAP guide for relevant information.

        Args:
            query: Search query
            top_k: Number of results to return

        Returns:
            List of search results with relevance scores
        """
        if not self.chunks:
            return []

        self._ensure_index()

        # BM25-style lexical ranking over the inverted index. A query term that is not
        # indexed is mapped to an indexed inflection (transformers → transformer,
        # switches → switch, studies → study).
        terms: list[str] = []
        for term in dict.fromkeys(_terms(query)):
            candidates = (
                [term, term[:-1], term[:-2], term[:-3] + "y"] if term.endswith("s") else [term]
            )
            terms.append(next((c for c in candidates if c in self._df), term))

        scores: dict[int, float] = defaultdict(float)
        n_docs = len(self.chunks)
        for term in terms:
            df = self._df[term]
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            for idx, tf in self._postings[term].items():
                norm = 1.0 - _BM25_B + _BM25_B * self._doc_len[idx] / self._avg_len
                scores[idx] += idf * tf * (_BM25_K1 + 1.0) / (tf + _BM25_K1 * norm)

        # Phrase bonus: the exact (normalized) query phrase inside the chunk.
        phrase = " ".join(_terms(query))
        if len(phrase) >= 6:
            for idx in scores:
                if phrase in " ".join(_terms(self.chunks[idx])):
                    scores[idx] *= 1.5

        lexical = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        if not self.embedder_name:
            return [self._hit(idx, score, lexical_score=score) for idx, score in lexical[:top_k]]

        # Hybrid: reciprocal-rank fusion of the lexical ranking with the dense (multilingual
        # embeddings) ranking. The dense index is built once; when the model cannot be loaded
        # the search stays lexical and says so.
        dense = self._dense_index()
        if dense is None:
            return [self._hit(idx, score, lexical_score=score) for idx, score in lexical[:top_k]]
        dense_ranked = sorted(enumerate(dense.scores(bridge_query(query))), key=lambda kv: (-kv[1], kv[0]))
        fused: dict[int, float] = defaultdict(float)
        for ranking in (lexical[:_CANDIDATES], dense_ranked[:_CANDIDATES]):
            for rank, (idx, _score) in enumerate(ranking):
                fused[idx] += 1.0 / (_RRF_K + rank + 1)
        ranked = sorted(fused.items(), key=lambda kv: (-kv[1], kv[0]))[:top_k]
        return [self._hit(idx, score, lexical_score=dict(lexical).get(idx, 0.0)) for idx, score in ranked]

    def _dense_index(self) -> DenseIndex | None:
        """The built dense index, or None when no embedder is configured or it cannot be loaded."""
        if not self.embedder_name or self._dense_failed:
            return None
        if self.dense is not None and hasattr(self.dense, "vectors"):
            return self.dense
        try:
            self.dense = DenseIndex(self.embedder_name, self.index_dir).build(self.chunks)
            logger.info("ETAP Guide hybrid retrieval ready (%s)", self.embedder_name)
            return self.dense
        except Exception as exc:  # noqa: BLE001 — the lexical search stays the fallback
            logger.warning("ETAP Guide dense retrieval unavailable (%s): %s", self.embedder_name, exc.__class__.__name__)
            self._dense_failed = True
            return None

    @property
    def retrieval_mode(self) -> str:
        """``hybrid`` when the dense index is in use, ``bm25`` for the lexical search alone."""
        return "hybrid" if (self.dense is not None and hasattr(self.dense, "vectors")) else "bm25"

    def _ensure_index(self) -> None:
        """Build the lexical inverted index once (term → {chunk_index: term_frequency})."""
        if self._postings:
            return
        postings: dict[str, dict[int, int]] = defaultdict(dict)
        df: Counter[str] = Counter()
        doc_len: list[int] = []
        for idx, chunk in enumerate(self.chunks):
            counts = Counter(_terms(chunk))
            doc_len.append(sum(counts.values()) or 1)
            for term, freq in counts.items():
                postings[term][idx] = freq
                df[term] += 1
        self._postings, self._df, self._doc_len = postings, df, doc_len
        self._avg_len = (sum(doc_len) / len(doc_len)) if doc_len else 0.0

    def _hit(self, idx: int, score: float, lexical_score: float | None = None) -> dict:
        """A search hit: legacy keys (chunk/score/metadata) plus the citation keys the
        expert agent and chat retrieval read (``chapter``/``page``/``content``). ``content`` is
        the whole chunk (about 1,600 characters of the guide); the caller fits it into its
        context budget — nothing is cut here."""
        meta = self.chunk_metadata[idx]
        return {
            "chunk": self.chunks[idx],
            "score": round(float(score), 6),
            "metadata": meta,
            "content": self.chunks[idx],
            "chapter": meta.get("chapter") or meta.get("document") or "ETAP User Guide",
            "page": meta.get("page"),
            "page_end": meta.get("page_end"),
            "page_label": meta.get("page_label"),
            "section": meta.get("section"),
            "lexical_score": None if lexical_score is None else round(float(lexical_score), 4),
            "retrieval_mode": self.retrieval_mode,
        }

    def lookup_chapter_reference(self, query: str, top_k: int = 5) -> list[dict]:
        """Lookup official ETAP 21 User Guide chapter titles and pages from indexed TOC."""
        index_path = Path(__file__).resolve().parent / "etap21_chapters_index.json"
        if not index_path.exists():
            return []
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        terms = [t for t in query.lower().split() if len(t) > 1]
        matches: list[dict] = []
        for entry in data.get("chapters", []):
            title = str(entry.get("title", ""))
            title_lower = title.lower()
            score = sum(1 for t in terms if t in title_lower)
            if score > 0:
                matches.append(
                    {
                        "title": title,
                        "page": entry.get("page"),
                        "score": score,
                        "source": data.get("source_document", "ETAP USER GUIDE.PDF"),
                    }
                )
        matches.sort(key=lambda m: (-m["score"], m.get("page") or 0))
        return matches[:top_k]

    def get_etap_procedure(  # NOSONAR
        self, operation: str
    ) -> dict:  # NOSONAR cognitive complexity; scheduled for refactoring sprint (extract helpers / early returns)
        """
        Get the official ETAP procedure for a specific operation.

        This is the AUTHORITATIVE source for ETAP operations.

        Args:
            operation: The ETAP operation to look up

        Returns:
            Dictionary with procedure details
        """
        # Search for the procedure
        results = self.search(operation, top_k=10)
        chapter_refs = self.lookup_chapter_reference(operation, top_k=3)

        if not results:
            return {
                "found": False,
                "operation": operation,
                "chapter_references": chapter_refs,
                "message": f"Procedure for '{operation}' not found in ETAP User Guide",
                "recommendation": "Consult ETAP support or additional documentation",
            }

        # Compile procedure from results
        procedure = {
            "found": True,
            "operation": operation,
            "sources": [],
            "steps": [],
            "notes": [],
            "warnings": [],
        }

        for result in results:
            chunk = result["chunk"]
            metadata = result["metadata"]

            procedure["sources"].append(
                {"document": metadata["document"], "relevance": result["score"]},
            )

            # Extract steps (lines starting with numbers or bullets)
            lines = chunk.split("\n")
            for line in lines:
                line = line.strip()
                if line and (line[0].isdigit() or line.startswith("-") or line.startswith("•")):
                    procedure["steps"].append(line)

                # Extract warnings
                if "warning" in line.lower() or "caution" in line.lower():
                    procedure["warnings"].append(line)

                # Extract notes
                if "note" in line.lower() or "important" in line.lower():
                    procedure["notes"].append(line)

        return procedure

    def validate_etap_operation(self, operation: str, proposed_steps: list[str]) -> dict:
        """
        Validate proposed ETAP operation steps against the official guide.

        Args:
            operation: The ETAP operation being performed
            proposed_steps: Steps proposed to be executed

        Returns:
            Validation result with compliance status
        """
        # Get official procedure
        official = self.get_etap_procedure(operation)

        if not official["found"]:
            return {
                "valid": False,
                "reason": "Operation not documented in ETAP User Guide",
                "recommendation": "Cannot validate - consult ETAP support",
            }

        # Compare proposed steps with official
        validation = {
            "valid": True,
            "operation": operation,
            "official_steps": official["steps"],
            "proposed_steps": proposed_steps,
            "compliance": [],
            "issues": [],
            "warnings": official["warnings"],
        }

        # Simple validation: check if key terms match
        official_text = " ".join(official["steps"]).lower()

        for step in proposed_steps:
            step_terms = set(step.lower().split())
            official_terms = set(official_text.split())

            overlap = len(step_terms & official_terms)

            if overlap > 0:
                validation["compliance"].append(
                    {"step": step, "matches": overlap, "status": "compliant"},
                )
            else:
                validation["compliance"].append(
                    {"step": step, "matches": 0, "status": "not_found_in_guide"},
                )
                validation["issues"].append(f"Step not found in guide: {step}")

        if validation["issues"]:
            validation["valid"] = False

        return validation

    def get_mandatory_instructions(self) -> str:
        """Get the mandatory instructions that must be followed by all agents."""
        return self.MANDATORY_INSTRUCTIONS

    def query(self, question: str) -> dict:
        """
        Answer a question about ETAP using the official guide.

        Args:
            question: Question to answer

        Returns:
            Answer with sources
        """
        # Search for relevant information
        results = self.search(question, top_k=5)

        if not results:
            return {
                "answered": False,
                "question": question,
                "answer": "Information not found in ETAP User Guide",
                "sources": [],
                "confidence": 0,
            }

        # Compile answer from results
        answer_parts = []
        sources = []

        for result in results:
            chunk = result["chunk"]
            metadata = result["metadata"]

            answer_parts.append(chunk)
            sources.append({"document": metadata["document"], "relevance": result["score"]})

        # Combine into coherent answer
        answer = "\n\n".join(answer_parts)

        return {
            "answered": True,
            "question": question,
            "answer": answer,
            "sources": sources,
            "confidence": results[0]["score"] if results else 0,
        }


def main():
    """Test the RAG engine."""
    print("=" * 70)
    print("ETAP User Guide RAG Engine - Test")
    print("=" * 70)
    print()

    # Initialize RAG engine
    rag = ETAPGuideRAG()

    # Display mandatory instructions
    print(rag.get_mandatory_instructions())
    print()

    # Test queries
    test_queries = [
        "How to create a new project in ETAP?",
        "How to run load flow analysis?",
        "How to add a bus to the one-line diagram?",
        "How to set up short circuit analysis?",
    ]

    print("Testing queries:")
    print("-" * 70)

    for query in test_queries:
        print(f"\nQuery: {query}")
        result = rag.query(query)

        if result["answered"]:
            print(f"✓ Answered (confidence: {result['confidence']:.2f})")
            print(f"  Sources: {len(result['sources'])} documents")
            print(f"  Answer preview: {result['answer'][:200]}...")
        else:
            print("✗ Not answered")

    print()
    print("=" * 70)
    print("RAG Engine Test Complete!")
    print("=" * 70)


if __name__ == "__main__":
    main()
