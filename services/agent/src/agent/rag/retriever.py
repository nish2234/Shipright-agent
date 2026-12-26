"""Hybrid retrieval: vector (pgvector cosine) + keyword (Postgres FTS) -> RRF -> cross-encoder rerank.

Tenant isolation: `tenant_id IN (:tenant, '_shared')` is added here from the request's tenant —
never from LLM output — and re-checked on every candidate before it is returned.

Candidate sources:
- SqlCandidateSource: production (kb.chunks in Postgres).
- MemoryCandidateSource: same contract in Python, for unit tests and offline evaluation.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import Text, and_, cast, func, select
from sqlalchemy.dialects.postgresql import TSQUERY
from sqlalchemy.orm import Session, aliased

from ..config import get_settings
from ..models import Passage
from .chunker import SourceDoc
from .embed import Embedder, Reranker, terms
from .models import Chunk, Document

SHARED = "_shared"
RRF_K = 60
MAX_QUERIES = 5


@dataclass(frozen=True)
class Candidate:
    chunk_key: str  # stable id for fusion (db id or citation+index)
    tenant_id: str
    corpus: str
    citation_id: str
    section_title: str
    section_path: str
    content: str

    @property
    def rerank_text(self) -> str:
        return f"{self.section_title}\n{self.content}"


class CandidateSource(Protocol):
    def vector_search(self, tenants: tuple[str, ...], corpora: tuple[str, ...] | None,
                      query_vec: list[float], k: int) -> list[Candidate]: ...

    def keyword_search(self, tenants: tuple[str, ...], corpora: tuple[str, ...] | None,
                       query: str, k: int) -> list[Candidate]: ...


def rrf(ranked_lists: Iterable[list[Candidate]], k: int = RRF_K) -> list[tuple[Candidate, float]]:
    """Reciprocal Rank Fusion: score = sum(1 / (k + rank)). Ties keep first-seen order."""
    scores: dict[str, float] = {}
    first: dict[str, Candidate] = {}
    for ranked in ranked_lists:
        for rank, cand in enumerate(ranked, start=1):
            scores[cand.chunk_key] = scores.get(cand.chunk_key, 0.0) + 1.0 / (k + rank)
            first.setdefault(cand.chunk_key, cand)
    order = sorted(scores, key=lambda key: -scores[key])
    return [(first[key], scores[key]) for key in order]


class Retriever:
    def __init__(self, source: CandidateSource, embedder: Embedder, reranker: Reranker, *,
                 candidates: int | None = None, rerank_pool: int | None = None, top_k: int | None = None):
        s = get_settings()
        self.source, self.embedder, self.reranker = source, embedder, reranker
        self.candidates = candidates or s.rag_candidates
        self.rerank_pool = rerank_pool or s.rag_rerank_pool
        self.top_k = top_k or s.rag_top_k

    def search(self, tenant_id: str, queries: list[str], *, corpora: tuple[str, ...] | None = None,
               top_k: int | None = None) -> list[Passage]:
        if not tenant_id or tenant_id == SHARED:
            raise ValueError("a real tenant id is required")
        tenants = (tenant_id, SHARED)
        qs = list(dict.fromkeys(q.strip() for q in queries if q and q.strip()))[:MAX_QUERIES]
        if not qs:
            return []

        lists: list[list[Candidate]] = []
        for q in qs:
            vec = self.embedder.embed_query(q)
            lists.append(self.source.vector_search(tenants, corpora, vec, self.candidates))
            lists.append(self.source.keyword_search(tenants, corpora, q, self.candidates))
        # defence in depth: the source already filters by tenant; re-check before anything leaves
        fused = [(c, s) for c, s in rrf(lists) if c.tenant_id in tenants][: self.rerank_pool]
        if not fused:
            return []

        texts = [c.rerank_text for c, _ in fused]
        best = [0.0] * len(fused)
        for q in qs:
            best = [max(b, s) for b, s in zip(best, self.reranker.score(q, texts), strict=True)]
        ranked = sorted(range(len(fused)), key=lambda i: (-best[i], -fused[i][1]))

        passages: list[Passage] = []
        seen: set[str] = set()
        for i in ranked:
            cand = fused[i][0]
            if cand.citation_id in seen:  # long sections have several chunks; cite each section once
                continue
            seen.add(cand.citation_id)
            passages.append(Passage(citation_id=cand.citation_id, corpus=cand.corpus,  # type: ignore[arg-type]
                                    section_path=cand.section_path, content=cand.content,
                                    score=round(best[i], 4)))
            if len(passages) >= (top_k or self.top_k):
                break
        return passages


# ---------- Postgres ----------

class SqlCandidateSource:
    def __init__(self, session_factory: Callable[[], Session]):
        self._session_factory = session_factory

    @staticmethod
    def _current_docs():
        """Latest version per (tenant, doc_id) that is already in effect."""
        newer = aliased(Document)
        latest = (
            select(func.max(newer.version))
            .where(newer.tenant_id == Document.tenant_id, newer.doc_id == Document.doc_id,
                   newer.effective_from <= func.current_date())
            .correlate(Document)
            .scalar_subquery()
        )
        return and_(Document.effective_from <= func.current_date(), Document.version == latest)

    def _base(self, tenants: tuple[str, ...], corpora: tuple[str, ...] | None):
        stmt = (
            select(Chunk.id, Chunk.tenant_id, Chunk.corpus, Chunk.citation_id, Chunk.section_title,
                   Chunk.section_path, Chunk.content)
            .join(Document, Chunk.document_id == Document.id)
            .where(Chunk.tenant_id.in_(tenants), self._current_docs())
        )
        return stmt.where(Chunk.corpus.in_(corpora)) if corpora else stmt

    def _run(self, stmt) -> list[Candidate]:
        with self._session_factory() as session:
            return [Candidate(str(r.id), r.tenant_id, r.corpus, r.citation_id, r.section_title,
                              r.section_path, r.content) for r in session.execute(stmt)]

    def vector_stmt(self, tenants, corpora, query_vec, k):
        return self._base(tenants, corpora).order_by(Chunk.embedding.cosine_distance(query_vec)).limit(k)

    def keyword_stmt(self, tenants, corpora, query, k):
        # plainto_tsquery ANDs terms; switching & -> | gives OR semantics, ranked by ts_rank_cd.
        tsq = cast(func.replace(cast(func.plainto_tsquery("english", query), Text), "&", "|"), TSQUERY)
        return (self._base(tenants, corpora).where(Chunk.tsv.op("@@")(tsq))
                .order_by(func.ts_rank_cd(Chunk.tsv, tsq).desc(), Chunk.id).limit(k))

    def vector_search(self, tenants, corpora, query_vec, k):
        return self._run(self.vector_stmt(tenants, corpora, query_vec, k))

    def keyword_search(self, tenants, corpora, query, k):
        return self._run(self.keyword_stmt(tenants, corpora, query, k))


# ---------- in-memory (tests / offline eval) ----------

class MemoryCandidateSource:
    """Same contract as SqlCandidateSource over SourceDocs held in memory."""

    def __init__(self, docs: list[SourceDoc], embedder: Embedder):
        latest: dict[tuple[str, str], SourceDoc] = {}
        for d in docs:
            key = (d.tenant_id, d.doc_id)
            if key not in latest or d.version > latest[key].version:
                latest[key] = d
        pairs = [(d, c) for d in latest.values() for c in d.chunks]
        vectors = embedder.embed_documents([embedding_text(d, c.section_title, c.content) for d, c in pairs])
        self._items: list[tuple[Candidate, list[float], set[str]]] = []
        for (d, c), vec in zip(pairs, vectors, strict=True):
            cand = Candidate(f"{c.citation_id}:{c.chunk_index}", d.tenant_id, d.corpus, c.citation_id,
                             c.section_title, c.section_path, c.content)
            self._items.append((cand, vec, set(terms(f"{c.section_title} {c.content}"))))

    def _filter(self, tenants, corpora):
        return [it for it in self._items
                if it[0].tenant_id in tenants and (not corpora or it[0].corpus in corpora)]

    def vector_search(self, tenants, corpora, query_vec, k):
        q_norm = math.sqrt(sum(b * b for b in query_vec)) or 1.0

        def cos(v: list[float]) -> float:
            dot = sum(a * b for a, b in zip(v, query_vec, strict=True))
            return dot / ((math.sqrt(sum(a * a for a in v)) * q_norm) or 1.0)

        items = sorted(self._filter(tenants, corpora), key=lambda it: -cos(it[1]))
        return [it[0] for it in items[:k]]

    def keyword_search(self, tenants, corpora, query, k):
        q = set(terms(query))
        scored = [(len(q & it[2]), it[0]) for it in self._filter(tenants, corpora)]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda s: -s[0])
        return [c for _, c in scored[:k]]


def embedding_text(doc: SourceDoc, section_title: str, content: str) -> str:
    """What gets embedded: document title + section heading give each chunk its context."""
    return f"{doc.title} — {section_title}\n{content}"
