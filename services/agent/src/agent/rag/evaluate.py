"""Retrieval eval over evals/retrieval/golden.yaml: Recall@k, MRR, cross-tenant leakage.

Backends:
    memory  KB markdown + product seed fixtures held in memory (no DB).
    db      kb.chunks in Postgres, i.e. what `make ingest` produced (needs DATABASE_URL reachable).
Models:
    real    Gemini embeddings (GOOGLE_API_KEY + network) + local MiniLM cross-encoder
            (`make models-download` once)
    fake    HashEmbedder + OverlapReranker: checks plumbing only, scores are not meaningful

Usage:
    python -m agent.rag.evaluate --backend memory --models real
    python -m agent.rag.evaluate --backend db --min-recall 0.8 --min-mrr 0.6
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from ..config import get_settings
from ..policy.loader import tenant_ids
from .chunker import SourceDoc, discover_markdown, product_doc
from .embed import Embedder, HashEmbedder, ModelUnavailable, OverlapReranker, Reranker
from .retriever import SHARED, MemoryCandidateSource, Retriever, SqlCandidateSource

ROOT = Path(__file__).resolve().parents[5]
GOLDEN = ROOT / "evals" / "retrieval" / "golden.yaml"
REPORTS = ROOT / "evals" / "reports"
FIXTURES = ROOT / "services" / "business_api" / "src" / "business_api" / "seed" / "fixtures"


@dataclass
class CaseResult:
    tenant: str
    query: str
    expected: list[str]
    retrieved: list[str]
    recall: float
    reciprocal_rank: float
    leaked: list[str] = field(default_factory=list)


@dataclass
class EvalReport:
    backend: str
    models: str
    k: int
    recall_at_k: float
    mrr: float
    leakage: int
    cases: list[CaseResult]

    def passed(self, min_recall: float, min_mrr: float) -> bool:
        return self.leakage == 0 and self.recall_at_k >= min_recall and self.mrr >= min_mrr


def load_golden(path: Path = GOLDEN) -> list[dict]:
    cases = yaml.safe_load(path.read_text()) or []
    for i, c in enumerate(cases):
        if not {"tenant", "query", "expected"} <= c.keys() or not c["expected"]:
            raise ValueError(f"{path.name}[{i}]: needs tenant, query and a non-empty expected list")
    return cases


def fixture_products(tenant: str, fixtures: Path = FIXTURES) -> list[dict]:
    """Seed fixtures mapped to the business-api Product shape (stand-in for GET /v1/products)."""
    path = fixtures / tenant / "products.yaml"
    if not path.is_file():
        return []
    raw = yaml.safe_load(path.read_text()).get("products", [])
    return [{**p, "warranty_text": p.get("warranty", ""), "care_text": p.get("care", "")} for p in raw]


def memory_docs(tenants_dir: Path) -> list[SourceDoc]:
    docs = discover_markdown(tenants_dir)
    for tenant in tenant_ids(tenants_dir):
        docs += [product_doc(tenant, p) for p in fixture_products(tenant)]
    return docs


def evaluate(retriever: Retriever, cases: list[dict], *, k: int, backend: str, models: str) -> EvalReport:
    results: list[CaseResult] = []
    for c in cases:
        tenant, expected = c["tenant"], list(c["expected"])
        got = [p.citation_id for p in retriever.search(tenant, [c["query"]], top_k=k)]
        leaked = [cid for cid in got if cid.split("/", 1)[0] not in (tenant, SHARED)]
        rank = next((i for i, cid in enumerate(got, start=1) if cid in expected), None)
        results.append(CaseResult(
            tenant=tenant, query=c["query"], expected=expected, retrieved=got,
            recall=sum(e in got for e in expected) / len(expected),
            reciprocal_rank=1.0 / rank if rank else 0.0, leaked=leaked,
        ))
    n = len(results) or 1
    return EvalReport(
        backend=backend, models=models, k=k,
        recall_at_k=round(sum(r.recall for r in results) / n, 4),
        mrr=round(sum(r.reciprocal_rank for r in results) / n, 4),
        leakage=sum(len(r.leaked) for r in results), cases=results,
    )


def print_report(report: EvalReport) -> None:
    for r in report.cases:
        mark = "✅" if r.recall == 1 else ("🟡" if r.recall > 0 else "❌")
        print(f"{mark} [{r.tenant}] {r.query}  (recall {r.recall:.2f}, RR {r.reciprocal_rank:.2f})")
        if r.recall < 1:
            print(f"     missing: {[e for e in r.expected if e not in r.retrieved]}")
            print(f"     got:     {r.retrieved}")
        if r.leaked:
            print(f"     🚨 LEAKED: {r.leaked}")
    print(f"\nbackend={report.backend} models={report.models} cases={len(report.cases)}")
    print(f"Recall@{report.k}: {report.recall_at_k:.3f}   MRR: {report.mrr:.3f}   leakage: {report.leakage}")


def _models(kind: str) -> tuple[Embedder, Reranker]:
    if kind == "fake":
        return HashEmbedder(), OverlapReranker()
    from .embed import get_embedder, get_reranker

    return get_embedder(), get_reranker()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m agent.rag.evaluate")
    ap.add_argument("--backend", choices=("memory", "db"), default="memory")
    ap.add_argument("--models", choices=("real", "fake"), default="real")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--min-recall", type=float, default=0.0)
    ap.add_argument("--min-mrr", type=float, default=0.0)
    ap.add_argument("--golden", type=Path, default=GOLDEN)
    args = ap.parse_args(argv)

    try:
        embedder, reranker = _models(args.models)
        if args.backend == "memory":  # embeds the whole KB in memory (one batched pass)
            source = MemoryCandidateSource(memory_docs(get_settings().tenants_dir), embedder)
        else:
            from ..db import new_session

            source = SqlCandidateSource(new_session)
        report = evaluate(Retriever(source, embedder, reranker), load_golden(args.golden),
                          k=args.k, backend=args.backend, models=args.models)
    except ModelUnavailable as e:
        print(f"❌ {e}")
        return 1
    print_report(report)

    REPORTS.mkdir(parents=True, exist_ok=True)
    out = REPORTS / f"retrieval-{args.backend}-{args.models}.json"
    out.write_text(json.dumps(asdict(report), indent=2))
    print(f"report: {out.relative_to(ROOT)}")
    ok = report.passed(args.min_recall, args.min_mrr)
    if not ok:
        print(f"❌ below thresholds (recall>={args.min_recall}, mrr>={args.min_mrr}, leakage==0)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
