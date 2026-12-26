"""ORM models for the `kb` schema (docs/ARCHITECTURE.md §8).

One row in `documents` per (tenant, doc_id, version); one row in `chunks` per section chunk.
`tsv` is a generated column, so keyword search always matches what was embedded.
"""

from __future__ import annotations

from datetime import date, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

SCHEMA = "kb"
EMBED_DIM = 768  # gemini-embedding-001 with output_dimensionality=768 (HNSW max is 2000)
TSV_EXPR = "to_tsvector('english'::regconfig, section_title || ' ' || content)"


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "doc_id", "version", name="documents_tenant_doc_version_key"),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))  # tenant or "_shared"
    corpus: Mapped[str] = mapped_column(String(16))  # policy | carrier | product | case
    doc_id: Mapped[str] = mapped_column(String(200))  # e.g. policy/returns-and-refunds, product/ACM-TENT-X2
    title: Mapped[str] = mapped_column(String(300))
    source: Mapped[str] = mapped_column(String(300))  # file path or "business-api:/v1/products/<sku>"
    version: Mapped[int] = mapped_column(Integer)
    effective_from: Mapped[date] = mapped_column(Date)
    content_hash: Mapped[str] = mapped_column(String(64))
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    chunks: Mapped[list[Chunk]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True
    )


class Chunk(Base):
    __tablename__ = "chunks"
    __table_args__ = (
        Index("ix_kb_chunks_tenant_corpus", "tenant_id", "corpus"),
        Index("ix_kb_chunks_embedding_hnsw", "embedding", postgresql_using="hnsw",
              postgresql_ops={"embedding": "vector_cosine_ops"}),
        Index("ix_kb_chunks_tsv_gin", "tsv", postgresql_using="gin"),
    )
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    corpus: Mapped[str] = mapped_column(String(16))
    citation_id: Mapped[str] = mapped_column(String(300), index=True)
    section_title: Mapped[str] = mapped_column(String(300))
    section_path: Mapped[str] = mapped_column(String(500))
    chunk_index: Mapped[int] = mapped_column(Integer)  # order within the document
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBED_DIM))
    tsv: Mapped[str | None] = mapped_column(TSVECTOR, Computed(TSV_EXPR, persisted=True))

    document: Mapped[Document] = relationship(back_populates="chunks")
