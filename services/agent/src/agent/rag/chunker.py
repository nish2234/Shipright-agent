"""Source documents -> chunks (pure: no DB, no models).

Policy/carrier markdown:
    YAML front matter (tenant, corpus, doc_id, title, version, effective_from), then `## ` sections.
    One chunk per section; sections over ~400 tokens are split on paragraphs with ~15% overlap.
    Citation id: `<tenant>/<doc_id>#<section-slug>@v<version>`. The section slug uses the same
    `slug()` as tenant.yaml `source:` fields, so rules and passages point at the same anchors.

Products (business-api GET /v1/products):
    One chunk per product. Citation id: `<tenant>/product/<SKU>#overview@v1`.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from ..policy.loader import slug

MAX_TOKENS = 400
OVERLAP = 0.15
REQUIRED_META = ("tenant", "corpus", "doc_id", "title", "version", "effective_from")
CORPORA = ("policy", "carrier", "product", "case")


class ChunkError(ValueError):
    pass


@dataclass(frozen=True)
class ChunkData:
    citation_id: str
    section_title: str
    section_path: str
    chunk_index: int
    content: str

    @property
    def content_hash(self) -> str:
        return sha256(self.content)


@dataclass
class SourceDoc:
    tenant_id: str
    corpus: str
    doc_id: str
    title: str
    version: int
    effective_from: date
    source: str
    body: str
    chunks: list[ChunkData] = field(default_factory=list)

    @property
    def content_hash(self) -> str:
        # title/version/effective date are part of what's retrievable, so they count
        return sha256(f"{self.title}\n{self.version}\n{self.effective_from}\n{self.body}")

    @property
    def key(self) -> tuple[str, str, int]:
        return self.tenant_id, self.doc_id, self.version


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def estimate_tokens(text: str) -> int:
    return int(len(text.split()) * 1.3) + 1


def citation_id(tenant_id: str, doc_id: str, section_slug: str, version: int) -> str:
    return f"{tenant_id}/{doc_id}#{section_slug}@v{version}"


# ---------- markdown ----------

def split_front_matter(text: str, source: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---\n"):
        raise ChunkError(f"{source}: missing YAML front matter")
    end = text.find("\n---", 4)
    if end == -1:
        raise ChunkError(f"{source}: unterminated front matter")
    meta = yaml.safe_load(text[4:end]) or {}
    missing = [k for k in REQUIRED_META if k not in meta]
    if missing:
        raise ChunkError(f"{source}: front matter missing {missing}")
    if meta["corpus"] not in CORPORA:
        raise ChunkError(f"{source}: unknown corpus {meta['corpus']!r}")
    return meta, text[end + 4:].lstrip("\n")


def _sections(body: str) -> list[tuple[str, str]]:
    """[(heading, text)] for each `## ` section; text before the first one is ignored (H1 title)."""
    sections: list[tuple[str, list[str]]] = []
    for line in body.splitlines():
        if line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
    return [(h, "\n".join(lines).strip()) for h, lines in sections if "\n".join(lines).strip()]


def split_long(text: str, max_tokens: int = MAX_TOKENS, overlap: float = OVERLAP) -> list[str]:
    """Split on blank-line paragraphs; carry the tail of the previous piece forward as overlap."""
    if estimate_tokens(text) <= max_tokens:
        return [text]
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    pieces: list[list[str]] = [[]]
    for para in paragraphs:
        current = pieces[-1]
        if current and estimate_tokens("\n\n".join([*current, para])) > max_tokens:
            pieces.append([para])
        else:
            current.append(para)
    out = ["\n\n".join(p) for p in pieces]
    budget = int(max_tokens * overlap / 1.3)  # overlap in words
    for i in range(1, len(out)):
        tail = " ".join(out[i - 1].split()[-budget:])
        out[i] = f"…{tail}\n\n{out[i]}"
    return out


def parse_markdown(path: Path, root: Path) -> SourceDoc:
    source = str(path.relative_to(root))
    meta, body = split_front_matter(path.read_text(), source)
    doc = SourceDoc(
        tenant_id=str(meta["tenant"]), corpus=meta["corpus"], doc_id=str(meta["doc_id"]),
        title=str(meta["title"]), version=int(meta["version"]),
        effective_from=meta["effective_from"] if isinstance(meta["effective_from"], date)
        else date.fromisoformat(str(meta["effective_from"])),
        source=source, body=body,
    )
    index = 0
    seen: set[str] = set()
    for heading, text in _sections(body):
        section_slug = slug(heading)
        if section_slug in seen:
            raise ChunkError(f"{source}: duplicate section heading '{heading}'")
        seen.add(section_slug)
        for piece in split_long(text):
            doc.chunks.append(ChunkData(
                citation_id=citation_id(doc.tenant_id, doc.doc_id, section_slug, doc.version),
                section_title=heading, section_path=f"{doc.title} > {heading}", chunk_index=index,
                content=piece,
            ))
            index += 1
    if not doc.chunks:
        raise ChunkError(f"{source}: no `## ` sections")
    return doc


def discover_markdown(tenants_dir: Path) -> list[SourceDoc]:
    """tenants/<tenant>/kb/**/*.md and tenants/_shared/kb/**/*.md. The folder must match front matter."""
    docs = []
    for path in sorted(tenants_dir.glob("*/kb/**/*.md")):
        doc = parse_markdown(path, tenants_dir)
        folder = path.relative_to(tenants_dir).parts[0]
        if doc.tenant_id != folder:
            raise ChunkError(f"{doc.source}: front matter tenant {doc.tenant_id!r} != folder {folder!r}")
        docs.append(doc)
    keys = [d.key for d in docs]
    if len(keys) != len(set(keys)):
        raise ChunkError("duplicate (tenant, doc_id, version) across kb files")
    return docs


# ---------- products ----------

def product_doc(tenant_id: str, product: dict[str, Any]) -> SourceDoc:
    sku = product["sku"]
    lines = [
        f"{product['name']} (SKU {sku}), category: {product['category']}, price ${product['price']}.",
        "Final sale: not eligible for refunds." if product.get("final_sale") else "",
        "Fragile item." if product.get("fragile") else "",
        f"Warranty ({product.get('warranty_months', 0)} months): {product.get('warranty_text', '')}",
        f"Care: {product.get('care_text', '')}",
        f"Known issues: {product.get('known_issues', '')}",
    ]
    body = "\n".join(line for line in lines if line.strip())
    doc_id = f"product/{sku}"
    doc = SourceDoc(
        tenant_id=tenant_id, corpus="product", doc_id=doc_id, title=product["name"], version=1,
        effective_from=date(2026, 1, 1), source=f"business-api:/v1/products/{sku}", body=body,
    )
    doc.chunks.append(ChunkData(
        citation_id=citation_id(tenant_id, doc_id, "overview", 1), section_title=product["name"],
        section_path=f"Product catalog > {product['name']}", chunk_index=0, content=body,
    ))
    return doc
