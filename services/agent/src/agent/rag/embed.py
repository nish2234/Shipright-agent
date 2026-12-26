"""Embeddings via the Gemini API + a local cross-encoder reranker (fastembed).

Embeddings: `gemini-embedding-001` with task types RETRIEVAL_DOCUMENT / RETRIEVAL_QUERY, truncated
to EMBED_DIM (768) via output_dimensionality and L2-normalised (required below the native 3072-d).
Needs GOOGLE_API_KEY and network access to Gemini. 429/5xx are retried with backoff.

Rerank: local MiniLM cross-encoder, loaded offline-first from FASTEMBED_CACHE_DIR
(`local_files_only=True`) so the service never downloads models at runtime.
`make models-download` fills the cache once.

`HashEmbedder` / `OverlapReranker` are deterministic, dependency-free stand-ins used by unit tests
so retrieval logic is testable without network or model files.

CLI:
    python -m agent.rag.embed download      # fetch the reranker into the cache (needs internet)
    python -m agent.rag.embed check-rerank  # reranker from cache only (works offline)
    python -m agent.rag.embed check-embed   # one Gemini embedding call (needs GOOGLE_API_KEY + network)
    python -m agent.rag.embed check         # both
"""

from __future__ import annotations

import hashlib
import math
import re
import sys
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any, Protocol

from ..config import get_settings
from .models import EMBED_DIM

WORD = re.compile(r"[a-z0-9]+")
_STOPWORDS_TEXT = (
    "a an and are as at be but by can do does for from has have how i if in is it its my of on or "
    "our so that the their them they this to was we what when where which who will with you your"
)
STOPWORDS = frozenset(_STOPWORDS_TEXT.split())
RETRYABLE = {429, 500, 502, 503, 504}


class ModelUnavailable(RuntimeError):
    """An embedding/rerank model can't be used (missing key, unreachable API, files not cached)."""


class Embedder(Protocol):
    name: str  # stored with ingested docs: a model/dimension change forces re-embedding
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class Reranker(Protocol):
    def score(self, query: str, documents: list[str]) -> list[float]:
        """Relevance in [0, 1] per document (higher = more relevant)."""
        ...


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def l2_normalise(v: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


# ---------- Gemini embeddings ----------

class GeminiEmbedder:
    dim = EMBED_DIM

    def __init__(self, model_name: str | None = None, *, client: Any = None,
                 batch_size: int | None = None, max_retries: int | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        s = get_settings()
        self.model = model_name or s.embedding_model
        self.name = f"{self.model}@{EMBED_DIM}"
        self.batch_size = batch_size or s.embedding_batch_size
        self.max_retries = s.embedding_max_retries if max_retries is None else max_retries
        self._sleep = sleep
        self._query_cache: dict[str, list[float]] = {}
        if client is None:
            if not s.google_api_key:
                raise ModelUnavailable("GOOGLE_API_KEY is not set (.env); needed for Gemini embeddings.")
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=s.google_api_key,
                                  http_options=types.HttpOptions(timeout=int(s.embedding_timeout_s * 1000)))
        self._client = client

    def _call(self, texts: list[str], task_type: str) -> list[list[float]]:
        from google.genai import errors, types

        config = types.EmbedContentConfig(task_type=task_type, output_dimensionality=EMBED_DIM)
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._client.models.embed_content(model=self.model, contents=texts, config=config)
                break
            except errors.APIError as e:
                if e.code not in RETRYABLE or attempt == self.max_retries:
                    msg = f"Gemini embed_content failed: {e.code} {e.status or ''}".strip()
                    raise ModelUnavailable(msg) from e
                self._sleep(min(2 ** attempt, 30))
            except Exception as e:  # network/proxy/DNS: not retried, fail fast with a hint
                raise ModelUnavailable(
                    f"can't reach Gemini ({type(e).__name__}); check your connection, then `make embed-check`"
                ) from e
        vectors = [list(emb.values or []) for emb in resp.embeddings or []]
        if len(vectors) != len(texts) or any(len(v) != EMBED_DIM for v in vectors):
            raise ModelUnavailable(f"{self.model} returned {len(vectors)} vectors, expected {len(texts)}"
                                   f" x {EMBED_DIM}-d")
        return [l2_normalise(v) for v in vectors]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch_size):
            out += self._call(texts[i:i + self.batch_size], "RETRIEVAL_DOCUMENT")
        return out

    def embed_query(self, text: str) -> list[float]:
        if text not in self._query_cache:
            if len(self._query_cache) > 1024:
                self._query_cache.clear()
            self._query_cache[text] = self._call([text], "RETRIEVAL_QUERY")[0]
        return self._query_cache[text]


# ---------- local cross-encoder (fastembed) ----------

class CrossEncoderReranker:
    def __init__(self, model_name: str | None = None, *, offline: bool | None = None):
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        s = get_settings()
        name = model_name or s.rerank_model
        offline = s.fastembed_offline if offline is None else offline
        s.fastembed_cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._model = TextCrossEncoder(model_name=name, cache_dir=str(s.fastembed_cache_dir),
                                           local_files_only=offline)
        except Exception as e:  # fastembed raises ValueError/OSError variants
            if offline:
                raise ModelUnavailable(
                    f"{name} is not in {s.fastembed_cache_dir}. Run `make models-download`."
                ) from e
            raise

    def score(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        return [_sigmoid(float(x)) for x in self._model.rerank(query, documents)]


@lru_cache
def get_embedder() -> Embedder:
    return GeminiEmbedder()


@lru_cache
def get_reranker() -> Reranker:
    return CrossEncoderReranker()


# ---------- deterministic stand-ins (tests) ----------

def terms(text: str) -> list[str]:
    """Lowercase word tokens without stopwords, with a light plural strip ("refunds" -> "refund")."""
    out = []
    for w in WORD.findall(text.lower()):
        if w in STOPWORDS:
            continue
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


class HashEmbedder:
    """Bag-of-words hashed into EMBED_DIM dims, L2-normalised. Cosine similarity ~ term overlap."""

    name = f"hash-bow@{EMBED_DIM}"
    dim = EMBED_DIM

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for t in terms(text):
            h = int(hashlib.md5(t.encode()).hexdigest(), 16)
            v[h % self.dim] += 1.0 if (h >> 9) % 2 else -1.0
        return l2_normalise(v)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


class OverlapReranker:
    """Fraction of query terms present in the document."""

    def score(self, query: str, documents: list[str]) -> list[float]:
        q = set(terms(query))
        if not q:
            return [0.0 for _ in documents]
        return [len(q & set(terms(d))) / len(q) for d in documents]


# ---------- CLI ----------

QUERY = "my item arrived damaged, can I get a refund?"
DOCS = ["Damaged items: report within 30 days with a photo for a refund or replacement.",
        "Care: dry the tent fully before storage. Do not machine wash."]


def _check_rerank(offline: bool) -> bool:
    s = get_settings()
    try:
        scores = CrossEncoderReranker(offline=offline).score(QUERY, DOCS)
    except Exception as e:  # noqa: BLE001
        print(f"❌ rerank model: {type(e).__name__}: {e}")
        return False
    size_mb = sum(p.stat().st_size for p in s.fastembed_cache_dir.rglob("*") if p.is_file()) / 1e6
    ok = scores[0] > scores[1]
    print(f"{'✅' if ok else '❌'} rerank model:    {s.rerank_model} "
          f"(relevant {scores[0]:.2f} vs irrelevant {scores[1]:.2f}; cache {size_mb:.0f} MB)")
    return ok


def _check_embed() -> bool:
    try:
        e = GeminiEmbedder()
        q = e.embed_query(QUERY)
        d = e.embed_documents(DOCS)
    except ModelUnavailable as err:
        print(f"❌ embedding model: {err}")
        return False
    sims = [sum(a * b for a, b in zip(q, v, strict=True)) for v in d]
    ok = sims[0] > sims[1]
    print(f"{'✅' if ok else '❌'} embedding model: {e.name} (cosine relevant {sims[0]:.2f} vs "
          f"irrelevant {sims[1]:.2f})")
    return ok


def main(argv: list[str] | None = None) -> int:
    cmd = (argv or sys.argv[1:] or ["check"])[0]
    checks: dict[str, Callable[[], bool]] = {
        "download": lambda: _check_rerank(offline=False),
        "check-rerank": lambda: _check_rerank(offline=True),
        "check-embed": _check_embed,
        "check": lambda: all([_check_rerank(offline=True), _check_embed()]),
    }
    if cmd not in checks:
        print(f"usage: python -m agent.rag.embed [{'|'.join(checks)}]", file=sys.stderr)
        return 2
    return 0 if checks[cmd]() else 1


if __name__ == "__main__":
    sys.exit(main())
