"""RAG unit tests: chunker, fakes, RRF, retriever (in-memory), ingest diff, eval. No DB, no models."""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path

import pytest
from agent.config import get_settings
from agent.rag.chunker import (
    ChunkError,
    discover_markdown,
    parse_markdown,
    product_doc,
    split_long,
)
from agent.rag.embed import EMBED_DIM, HashEmbedder, OverlapReranker, terms
from agent.rag.evaluate import evaluate, fixture_products, load_golden, memory_docs
from agent.rag.ingest import plan_sync, stored_hash
from agent.rag.retriever import Candidate, MemoryCandidateSource, Retriever, SqlCandidateSource, rrf
from sqlalchemy.dialects import postgresql

TENANTS = get_settings().tenants_dir
EMB = HashEmbedder()


def write_doc(root: Path, tenant: str, body: str, *, doc_id: str = "policy/test", version: int = 1,
              effective: str = "2026-01-01", folder: str | None = None) -> Path:
    path = root / (folder or tenant) / "kb" / f"{doc_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntenant: {tenant}\ncorpus: policy\ndoc_id: {doc_id}\ntitle: Test Policy\n"
        f"version: {version}\neffective_from: {effective}\n---\n\n# Test Policy\n\n{body}\n"
    )
    return path


@pytest.fixture(scope="module")
def kb_docs():
    return discover_markdown(TENANTS)


@pytest.fixture(scope="module")
def retriever():
    docs = memory_docs(TENANTS)
    return Retriever(MemoryCandidateSource(docs, EMB), EMB, OverlapReranker(), top_k=5)


# ---------- chunker ----------

def test_real_kb_chunks_and_citation_format(kb_docs):
    by_tenant = {d.tenant_id for d in kb_docs}
    assert by_tenant == {"_shared", "acme-outdoor", "luxe-home"}
    cids = {c.citation_id for d in kb_docs for c in d.chunks}
    assert "acme-outdoor/policy/returns-and-refunds#damaged-items@v1" in cids
    assert "luxe-home/policy/returns-and-refunds#final-sale-items@v1" in cids
    assert "_shared/carrier/swiftship-claims-and-sla#delivered-but-not-received@v1" in cids
    for d in kb_docs:
        assert [c.chunk_index for c in d.chunks] == list(range(len(d.chunks)))
        assert all(c.content.strip() for c in d.chunks)


def test_parse_markdown_sections(tmp_path):
    path = write_doc(tmp_path, "t1", "## Damaged Items\nReport in 7 days.\n\n## Refund Limits\nUp to $50.")
    doc = parse_markdown(path, tmp_path)
    assert [c.citation_id for c in doc.chunks] == [
        "t1/policy/test#damaged-items@v1", "t1/policy/test#refund-limits@v1"]
    assert doc.chunks[0].section_path == "Test Policy > Damaged Items"
    assert doc.chunks[0].content == "Report in 7 days."


@pytest.mark.parametrize("text, error", [
    ("no front matter", "missing YAML front matter"),
    ("---\ntenant: t1\n", "unterminated"),
    ("---\ntenant: t1\n---\n## A\nx", "front matter missing"),
])
def test_front_matter_errors(tmp_path, text, error):
    path = tmp_path / "t1" / "kb" / "x.md"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    with pytest.raises(ChunkError, match=error):
        parse_markdown(path, tmp_path)


def test_duplicate_heading_and_no_sections(tmp_path):
    with pytest.raises(ChunkError, match="duplicate section"):
        parse_markdown(write_doc(tmp_path, "t1", "## A\nx\n\n## A\ny"), tmp_path)
    with pytest.raises(ChunkError, match="no `## ` sections"):
        parse_markdown(write_doc(tmp_path, "t1", "just text", doc_id="policy/other"), tmp_path)


def test_folder_must_match_front_matter(tmp_path):
    write_doc(tmp_path, "t1", "## A\nx", folder="t2")
    with pytest.raises(ChunkError, match="!= folder"):
        discover_markdown(tmp_path)


def test_split_long_overlaps_and_respects_budget():
    paragraphs = [" ".join(f"w{p}_{i}" for i in range(60)) for p in range(10)]  # ~78 tokens each
    pieces = split_long("\n\n".join(paragraphs), max_tokens=200)
    assert len(pieces) > 1
    for prev, cur in zip(pieces, pieces[1:], strict=False):
        assert cur.startswith("…")
        assert prev.split()[-1] in cur.split("\n\n")[0]  # tail of previous piece carried forward
    assert split_long("short text") == ["short text"]


def test_product_doc():
    doc = product_doc("luxe-home", {"sku": "LUX-THROW-CSH", "name": "Cashmere Throw", "category": "textiles",
                                    "price": "190.00", "final_sale": True, "warranty_months": 0,
                                    "care_text": "Dry clean", "known_issues": "None reported."})
    assert doc.corpus == "product" and doc.doc_id == "product/LUX-THROW-CSH"
    assert doc.chunks[0].citation_id == "luxe-home/product/LUX-THROW-CSH#overview@v1"
    assert "Final sale" in doc.body


def test_fixture_products_map_to_api_shape():
    products = fixture_products("acme-outdoor")
    assert products and all("warranty_text" in p and "care_text" in p for p in products)


# ---------- fakes ----------

def test_terms_and_fakes():
    assert terms("The Refunds for my packages") == ["refund", "package"]
    v = EMB.embed_query("damaged tent refund")
    assert len(v) == EMBED_DIM and math.isclose(sum(x * x for x in v), 1.0, rel_tol=1e-9)
    assert EMB.embed_query("x y") == EMB.embed_documents(["x y"])[0]
    assert OverlapReranker().score("damaged tent", ["a damaged tent", "a chair"]) == [1.0, 0.0]


# ---------- Gemini embedder (fake client; no network) ----------

class FakeModels:
    def __init__(self, fail_with: list[int] | None = None):
        self.calls: list[tuple[list[str], str, int]] = []
        self.fail_with = list(fail_with or [])

    def embed_content(self, *, model, contents, config):
        from google.genai import errors, types

        if self.fail_with:
            raise errors.ClientError(self.fail_with.pop(0), {"error": {"status": "RESOURCE_EXHAUSTED"}})
        self.calls.append((list(contents), config.task_type, config.output_dimensionality))
        return types.EmbedContentResponse(embeddings=[
            types.ContentEmbedding(values=[3.0, 4.0] + [0.0] * (config.output_dimensionality - 2))
            for _ in contents])


class FakeClient:
    def __init__(self, **kw):
        self.models = FakeModels(**kw)


def test_gemini_embedder_batches_normalises_and_sets_task_type():
    from agent.rag.embed import GeminiEmbedder

    client = FakeClient()
    e = GeminiEmbedder(client=client, batch_size=2)
    vecs = e.embed_documents(["a", "b", "c", "d", "e"])
    assert [len(c[0]) for c in client.models.calls] == [2, 2, 1]
    assert {c[1] for c in client.models.calls} == {"RETRIEVAL_DOCUMENT"}
    assert {c[2] for c in client.models.calls} == {EMBED_DIM}
    assert len(vecs) == 5 and vecs[0][:2] == pytest.approx([0.6, 0.8])  # L2-normalised

    e.embed_query("q")
    e.embed_query("q")  # cached
    assert client.models.calls[-1][1] == "RETRIEVAL_QUERY" and len(client.models.calls) == 4
    assert e.name == f"gemini-embedding-001@{EMBED_DIM}"


def test_gemini_embedder_retries_rate_limits_then_gives_up():
    from agent.rag.embed import GeminiEmbedder, ModelUnavailable

    sleeps: list[float] = []
    e = GeminiEmbedder(client=FakeClient(fail_with=[429, 503]), max_retries=3, sleep=sleeps.append)
    assert len(e.embed_query("q")) == EMBED_DIM and sleeps == [1, 2]

    e = GeminiEmbedder(client=FakeClient(fail_with=[429, 429]), max_retries=1, sleep=sleeps.append)
    with pytest.raises(ModelUnavailable, match="429"):
        e.embed_query("q")
    e = GeminiEmbedder(client=FakeClient(fail_with=[400]), sleep=sleeps.append)
    with pytest.raises(ModelUnavailable, match="400"):  # not retryable
        e.embed_query("q")


def test_gemini_embedder_needs_api_key():
    from agent.rag.embed import GeminiEmbedder, ModelUnavailable

    with pytest.raises(ModelUnavailable, match="GOOGLE_API_KEY"):
        GeminiEmbedder()  # conftest pins GOOGLE_API_KEY=""


# ---------- RRF ----------

def cand(key: str, tenant: str = "t1") -> Candidate:
    return Candidate(key, tenant, "policy", f"{tenant}/policy/x#{key}@v1", key, key, key)


def test_rrf_rewards_agreement():
    a, b, c = cand("a"), cand("b"), cand("c")
    fused = rrf([[a, b, c], [b, c]])
    assert [x.chunk_key for x, _ in fused] == ["b", "c", "a"]
    assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61)


# ---------- retriever ----------

def test_damaged_item_query_finds_tenant_policy(retriever):
    got = [p.citation_id for p in retriever.search("acme-outdoor", ["item arrived damaged refund"])]
    assert got[0] == "acme-outdoor/policy/returns-and-refunds#damaged-items@v1"


@pytest.mark.parametrize("tenant, other", [("acme-outdoor", "luxe-home"), ("luxe-home", "acme-outdoor")])
def test_tenant_isolation(retriever, tenant, other):
    queries = ["damaged item refund", "final sale clearance", "tent pole", "vase bubbles", "lost package"]
    for q in queries:
        for p in retriever.search(tenant, [q], top_k=10):
            assert not p.citation_id.startswith(f"{other}/"), (q, p.citation_id)


def test_shared_carrier_docs_are_visible_to_every_tenant(retriever):
    for tenant in ("acme-outdoor", "luxe-home"):
        got = retriever.search(tenant, ["ParcelGo lost package claim"], corpora=("carrier",))
        assert got and all(p.citation_id.startswith("_shared/carrier/") for p in got)


def test_invalid_tenant_and_empty_queries(retriever):
    with pytest.raises(ValueError):
        retriever.search("_shared", ["x"])
    with pytest.raises(ValueError):
        retriever.search("", ["x"])
    assert retriever.search("acme-outdoor", ["", "  "]) == []


def test_latest_version_only_and_section_dedupe(tmp_path):
    long = "\n\n".join(" ".join(["refund"] * 120) for _ in range(4))  # one section -> several chunks
    write_doc(tmp_path, "t1", "## Refunds\nold rule refund", version=1)
    write_doc(tmp_path, "t1", f"## Refunds\n{long}", doc_id="policy/test-v2", version=1)
    docs = discover_markdown(tmp_path)
    v2 = parse_markdown(write_doc(tmp_path / "v2", "t1", "## Refunds\nnew rule refund", version=2),
                        tmp_path / "v2")
    r = Retriever(MemoryCandidateSource([*docs, v2], EMB), EMB, OverlapReranker(), top_k=5)
    cids = [p.citation_id for p in r.search("t1", ["refund rule"])]
    assert "t1/policy/test#refunds@v2" in cids and "t1/policy/test#refunds@v1" not in cids
    assert cids.count("t1/policy/test-v2#refunds@v1") == 1


def test_sql_statements_filter_tenant_version_and_corpus():
    src = SqlCandidateSource(lambda: None)  # type: ignore[arg-type,return-value]
    dialect = postgresql.dialect()
    vec = str(src.vector_stmt(("acme-outdoor", "_shared"), ("policy",), [0.0] * EMBED_DIM, 20)
              .compile(dialect=dialect))
    kw = str(src.keyword_stmt(("acme-outdoor", "_shared"), None, "damaged tent", 20).compile(dialect=dialect))
    for sql in (vec, kw):
        assert "kb.chunks.tenant_id IN" in sql
        assert "max(documents_1.version)" in sql and "CURRENT_DATE" in sql
    assert "<=>" in vec and "kb.chunks.corpus IN" in vec
    assert "plainto_tsquery" in kw and "ts_rank_cd" in kw and "@@" in kw


# ---------- ingest diff ----------

def test_plan_sync(kb_docs):
    acme = next(d for d in kb_docs if d.tenant_id == "acme-outdoor")
    luxe = next(d for d in kb_docs if d.tenant_id == "luxe-home")
    scopes = {("acme-outdoor", "policy"), ("luxe-home", "policy")}
    existing = {
        acme.key: (stored_hash(acme, EMB.name), "policy"),          # unchanged
        luxe.key: ("stale", "policy"),                              # changed -> replace
        ("acme-outdoor", "policy/removed", 1): ("h", "policy"),     # gone -> delete
        ("acme-outdoor", "product/ACM-X", 1): ("h", "product"),     # out of scope -> kept
    }
    plan = plan_sync(existing, [acme, luxe], scopes, EMB.name)
    assert plan.unchanged == [acme.key] and plan.replace == [luxe] and plan.insert == []
    assert plan.delete == [("acme-outdoor", "policy/removed", 1)]

    assert plan_sync(existing, [acme], scopes, "other-model").replace == [acme]  # model change
    assert plan_sync(existing, [acme], scopes, EMB.name, full=True).replace == [acme]
    assert plan_sync({}, [acme], scopes, EMB.name).insert == [acme]


def test_content_hash_tracks_metadata(kb_docs):
    doc = kb_docs[0]
    before = doc.content_hash
    doc_copy = type(doc)(**{**doc.__dict__, "effective_from": date(2030, 1, 1)})
    assert doc_copy.content_hash != before


# ---------- eval ----------

def test_golden_set_is_valid_and_resolves(kb_docs):
    cases = load_golden()
    assert len(cases) >= 20
    known = {c.citation_id for d in memory_docs(TENANTS) for c in d.chunks}
    for c in cases:
        assert set(c["expected"]) <= known, c["query"]
        assert all(e.split("/", 1)[0] in (c["tenant"], "_shared") for e in c["expected"])


def test_eval_with_fakes_has_no_leakage(retriever):
    report = evaluate(retriever, load_golden(), k=5, backend="memory", models="fake")
    assert report.leakage == 0
    assert report.recall_at_k >= 0.7  # plumbing regression guard; real-model bar is in make eval-retrieval
