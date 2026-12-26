"""kb schema: RAG documents + chunks (pgvector + full-text search).

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql as pg

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "kb"
TSV_EXPR = "to_tsvector('english'::regconfig, section_title || ' ' || content)"


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("corpus", sa.String(16), nullable=False),
        sa.Column("doc_id", sa.String(200), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("source", sa.String(300), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_id", "doc_id", "version", name="documents_tenant_doc_version_key"),
        schema=S,
    )

    op.create_table(
        "chunks",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("document_id", sa.BigInteger(), sa.ForeignKey(f"{S}.documents.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("corpus", sa.String(16), nullable=False),
        sa.Column("citation_id", sa.String(300), nullable=False),
        sa.Column("section_title", sa.String(300), nullable=False),
        sa.Column("section_path", sa.String(500), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("embedding", Vector(768), nullable=False),
        sa.Column("tsv", pg.TSVECTOR(), sa.Computed(TSV_EXPR, persisted=True), nullable=True),
        schema=S,
    )
    op.create_index("ix_kb_chunks_document_id", "chunks", ["document_id"], schema=S)
    op.create_index("ix_kb_chunks_citation_id", "chunks", ["citation_id"], schema=S)
    op.create_index("ix_kb_chunks_tenant_corpus", "chunks", ["tenant_id", "corpus"], schema=S)
    op.create_index("ix_kb_chunks_embedding_hnsw", "chunks", ["embedding"], schema=S, postgresql_using="hnsw",
                    postgresql_ops={"embedding": "vector_cosine_ops"})
    op.create_index("ix_kb_chunks_tsv_gin", "chunks", ["tsv"], schema=S, postgresql_using="gin")


def downgrade() -> None:
    op.drop_table("chunks", schema=S)
    op.drop_table("documents", schema=S)
