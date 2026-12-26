"""Live kb tests (make test-db): ingest + hybrid SQL retrieval against Postgres/pgvector.

Uses a throwaway tenant id so the real ingested KB is never modified, and the fake embedder so
no model files are needed. Everything for that tenant is deleted afterwards.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from agent.db import new_session
from agent.rag.chunker import SourceDoc, parse_markdown
from agent.rag.embed import HashEmbedder, OverlapReranker
from agent.rag.ingest import ingest
from agent.rag.models import Chunk, Document
from agent.rag.retriever import Retriever, SqlCandidateSource
from sqlalchemy import delete, func, select

pytestmark = pytest.mark.db

TENANT = "zz-rag-test"
OTHER = "zz-rag-other"
SCOPES = {(TENANT, "policy"), (OTHER, "policy")}
EMB = HashEmbedder()


def make_doc(tmp_path, tenant: str, body: str, *, doc_id: str = "policy/test", version: int = 1,
             effective: date | None = None) -> SourceDoc:
    path = tmp_path / f"{tenant}-{doc_id.replace('/', '_')}-v{version}.md"
    path.write_text(
        f"---\ntenant: {tenant}\ncorpus: policy\ndoc_id: {doc_id}\ntitle: Test Policy\nversion: {version}\n"
        f"effective_from: {(effective or date(2026, 1, 1)).isoformat()}\n---\n\n{body}\n"
    )
    return parse_markdown(path, tmp_path)


@pytest.fixture
def session(live_db):
    def wipe(s):
        s.execute(delete(Document).where(Document.tenant_id.in_([TENANT, OTHER])))
        s.commit()

    with new_session() as s:
        wipe(s)  # leftovers from an interrupted run
        yield s
        s.rollback()
        wipe(s)


def count(session, model, tenant: str = TENANT) -> int:
    return session.scalar(select(func.count()).select_from(model).where(model.tenant_id == tenant))


def test_ingest_is_incremental(session, tmp_path):
    body = "## Damaged Items\nReport damage within 7 days.\n\n## Exchanges\nSwap sizes."
    a = make_doc(tmp_path, TENANT, body)
    b = make_doc(tmp_path, TENANT, "## Lost Packages\nOpen a carrier claim.", doc_id="policy/b")

    r1 = ingest(session, EMB, [a, b], SCOPES)
    assert (len(r1.plan.insert), r1.chunks_embedded) == (2, 3)
    assert count(session, Chunk) == 3

    r2 = ingest(session, EMB, [a, b], SCOPES)
    assert len(r2.plan.unchanged) == 2 and r2.chunks_embedded == 0

    a2 = make_doc(tmp_path, TENANT, "## Damaged Items\nReport damage within 14 days.")
    r3 = ingest(session, EMB, [a2], SCOPES)
    assert len(r3.plan.replace) == 1 and r3.plan.delete == [(TENANT, "policy/b", 1)]
    assert count(session, Document) == 1 and count(session, Chunk) == 1
    content = session.scalar(select(Chunk.content).where(Chunk.tenant_id == TENANT))
    assert "14 days" in content


def test_sql_retrieval_tenant_filter_and_current_version(session, tmp_path):
    docs = [
        make_doc(tmp_path, TENANT, "## Damaged Items\nDamaged tent refund within 7 days."),
        make_doc(tmp_path, TENANT, "## Damaged Items\nFuture rule: damaged tent refund within 3 days.",
                 version=2, effective=date.today() + timedelta(days=30)),
        make_doc(tmp_path, OTHER, "## Damaged Items\nOther tenant damaged tent refund rule."),
    ]
    ingest(session, EMB, docs, SCOPES)

    r = Retriever(SqlCandidateSource(new_session), EMB, OverlapReranker(), top_k=5)
    got = r.search(TENANT, ["damaged tent refund"], corpora=("policy",))
    cids = [p.citation_id for p in got]
    assert cids == [f"{TENANT}/policy/test#damaged-items@v1"]  # v2 not yet effective, OTHER excluded
    assert "7 days" in got[0].content


def test_keyword_search_uses_or_semantics(session, tmp_path):
    ingest(session, EMB, [make_doc(tmp_path, TENANT, "## Warranty\nStove igniter replacement.")], SCOPES)
    src = SqlCandidateSource(new_session)
    # "igniter" matches, "teleport" does not: AND would return nothing, OR returns the chunk
    hits = src.keyword_search((TENANT,), ("policy",), "igniter teleport", 5)
    assert [h.citation_id for h in hits] == [f"{TENANT}/policy/test#warranty@v1"]
