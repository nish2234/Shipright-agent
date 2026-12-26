"""Ingest tenants/*/kb/**/*.md + business-api GET /v1/products -> kb.documents / kb.chunks.

Incremental and idempotent (safe to re-run):
- unchanged doc (same content hash + same embedding model) -> skipped, no embedding work
- changed doc                                              -> chunks replaced
- doc no longer in the source                              -> deleted (pruned)
Products are pruned per tenant only if that tenant's product fetch succeeded, so a business-api
outage never wipes the product corpus.

Usage:
    python -m agent.rag.ingest              # files + products (business-api must be running)
    python -m agent.rag.ingest --no-products
    python -m agent.rag.ingest --dry-run    # parse + chunk only: no DB, no models
    python -m agent.rag.ingest --full       # re-embed everything
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..clients.business_api import BusinessApiClient
from ..config import get_settings
from ..policy.loader import tenant_ids
from .chunker import SourceDoc, discover_markdown, product_doc, sha256
from .embed import Embedder
from .models import Chunk, Document
from .retriever import embedding_text

DocKey = tuple[str, str, int]  # (tenant_id, doc_id, version)
Scope = tuple[str, str]  # (tenant_id, corpus) whose contents this run is authoritative for


@dataclass
class SyncPlan:
    insert: list[SourceDoc] = field(default_factory=list)
    replace: list[SourceDoc] = field(default_factory=list)
    unchanged: list[DocKey] = field(default_factory=list)
    delete: list[DocKey] = field(default_factory=list)


@dataclass
class IngestReport:
    plan: SyncPlan
    chunks_embedded: int = 0
    warnings: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        p = self.plan
        out = [f"inserted={len(p.insert)} replaced={len(p.replace)} unchanged={len(p.unchanged)} "
               f"deleted={len(p.delete)} chunks_embedded={self.chunks_embedded}"]
        by_scope = Counter((d.tenant_id, d.corpus) for d in [*p.insert, *p.replace])
        out += [f"  {t}/{c}: {n} doc(s) (re)embedded" for (t, c), n in sorted(by_scope.items())]
        out += [f"  {t}/{d}@v{v}: deleted" for t, d, v in sorted(p.delete)]
        out += [f"⚠️  {w}" for w in self.warnings]
        return out


def stored_hash(doc: SourceDoc, embedder_name: str) -> str:
    return sha256(f"{embedder_name}\n{doc.content_hash}")


def plan_sync(existing: dict[DocKey, tuple[str, str]], incoming: Iterable[SourceDoc],
              scopes: set[Scope], embedder_name: str, *, full: bool = False) -> SyncPlan:
    """Pure diff. `existing` maps key -> (stored hash, corpus). Only keys inside `scopes` are pruned."""
    plan = SyncPlan()
    seen: set[DocKey] = set()
    for doc in incoming:
        seen.add(doc.key)
        current = existing.get(doc.key)
        if current is None:
            plan.insert.append(doc)
        elif full or current[0] != stored_hash(doc, embedder_name):
            plan.replace.append(doc)
        else:
            plan.unchanged.append(doc.key)
    plan.delete = sorted(k for k, (_, corpus) in existing.items()
                         if k not in seen and (k[0], corpus) in scopes)
    return plan


def apply_plan(session: Session, plan: SyncPlan, embedder: Embedder) -> int:
    """Executes the plan in one transaction. Returns the number of chunks embedded.

    All embedding calls happen first (one batched pass), so an API failure leaves the DB untouched.
    """
    todo = [*plan.insert, *plan.replace]
    texts = [embedding_text(d, c.section_title, c.content) for d in todo for c in d.chunks]
    flat = embedder.embed_documents(texts) if texts else []
    if len(flat) != len(texts) or any(len(v) != embedder.dim for v in flat):
        raise ValueError(f"{embedder.name} returned vectors of the wrong count/size")

    gone = [*plan.delete, *(d.key for d in plan.replace)]
    for tenant, doc_id, version in gone:  # chunks go with the document (ON DELETE CASCADE)
        session.execute(delete(Document).where(Document.tenant_id == tenant, Document.doc_id == doc_id,
                                               Document.version == version))
    session.flush()
    embedded = 0
    for doc in todo:
        vectors, flat = flat[:len(doc.chunks)], flat[len(doc.chunks):]
        row = Document(tenant_id=doc.tenant_id, corpus=doc.corpus, doc_id=doc.doc_id, title=doc.title,
                       source=doc.source, version=doc.version, effective_from=doc.effective_from,
                       content_hash=stored_hash(doc, embedder.name))
        row.chunks = [
            Chunk(tenant_id=doc.tenant_id, corpus=doc.corpus, citation_id=c.citation_id,
                  section_title=c.section_title, section_path=c.section_path, chunk_index=c.chunk_index,
                  content=c.content, content_hash=c.content_hash, embedding=vec)
            for c, vec in zip(doc.chunks, vectors, strict=True)
        ]
        session.add(row)
        embedded += len(doc.chunks)
    session.commit()
    return embedded


def existing_docs(session: Session) -> dict[DocKey, tuple[str, str]]:
    rows = session.execute(select(Document.tenant_id, Document.doc_id, Document.version,
                                  Document.content_hash, Document.corpus))
    return {(r.tenant_id, r.doc_id, r.version): (r.content_hash, r.corpus) for r in rows}


# ---------- sources ----------

def markdown_sources(tenants_dir: Path) -> tuple[list[SourceDoc], set[Scope]]:
    docs = discover_markdown(tenants_dir)
    scopes = {(t, c) for t in [*tenant_ids(tenants_dir), "_shared"] for c in ("policy", "carrier")}
    return docs, scopes


async def product_sources(tenants: list[str]) -> tuple[list[SourceDoc], set[Scope], list[str]]:
    docs: list[SourceDoc] = []
    scopes: set[Scope] = set()
    warnings: list[str] = []
    for tenant in tenants:
        try:
            async with BusinessApiClient(tenant) as api:
                products = await api.list_products()
        except Exception as e:  # noqa: BLE001 - any failure: keep existing product docs
            warnings.append(f"{tenant}: products skipped ({type(e).__name__}: {e}); existing kept")
            continue
        docs += [product_doc(tenant, p) for p in products]
        scopes.add((tenant, "product"))
    return docs, scopes, warnings


def ingest(session: Session, embedder: Embedder, docs: list[SourceDoc], scopes: set[Scope], *,
           full: bool = False, warnings: list[str] | None = None) -> IngestReport:
    plan = plan_sync(existing_docs(session), docs, scopes, embedder.name, full=full)
    report = IngestReport(plan=plan, warnings=list(warnings or []))
    report.chunks_embedded = apply_plan(session, plan, embedder)
    return report


# ---------- CLI ----------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m agent.rag.ingest")
    ap.add_argument("--no-products", action="store_true", help="skip business-api products")
    ap.add_argument("--dry-run", action="store_true", help="parse + chunk only (no DB, no models)")
    ap.add_argument("--full", action="store_true", help="re-embed every document")
    args = ap.parse_args(argv)

    s = get_settings()
    docs, scopes = markdown_sources(s.tenants_dir)
    warnings: list[str] = []
    if not args.no_products and not args.dry_run:
        p_docs, p_scopes, warnings = asyncio.run(product_sources(tenant_ids(s.tenants_dir)))
        docs += p_docs
        scopes |= p_scopes

    if args.dry_run:
        counts = Counter((d.tenant_id, d.corpus) for d in docs)
        for (t, c), n in sorted(counts.items()):
            chunks = sum(len(d.chunks) for d in docs if (d.tenant_id, d.corpus) == (t, c))
            print(f"{t}/{c}: {n} doc(s), {chunks} chunk(s)")
        return 0

    from ..db import new_session
    from .embed import ModelUnavailable, get_embedder

    try:
        with new_session() as session:  # on failure nothing is committed
            report = ingest(session, get_embedder(), docs, scopes, full=args.full, warnings=warnings)
    except ModelUnavailable as e:
        print(f"❌ {e}")
        return 1
    print("\n".join(report.lines()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
