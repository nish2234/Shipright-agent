"""SQLAlchemy Core tables for the `agent` schema (docs/ARCHITECTURE.md §8).

Must match migrations/versions/0005_agent_tables.py (business_api/tests/test_migrations.py compares
columns, keys, indexes and constraint names; tests/test_case_store.py compares the CHECK clauses).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import get_args

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from ..api.schemas import CaseStatus, ExecStatus, ReviewStatus
from ..models import Decision

SCHEMA = "agent"

CASE_STATUSES: tuple[str, ...] = get_args(CaseStatus)
DECISIONS: tuple[str, ...] = get_args(Decision)
REVIEW_STATUSES: tuple[str, ...] = get_args(ReviewStatus)
EXEC_STATUSES: tuple[str, ...] = get_args(ExecStatus)
ROLES: tuple[str, ...] = ("customer", "agent")


def _in(column: str, values: Iterable[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


metadata = MetaData(schema=SCHEMA)

cases = Table(
    "cases",
    metadata,
    Column("id", String(40), primary_key=True),
    Column("tenant_id", String(64), nullable=False),
    Column("customer_id", String(32), nullable=False),
    Column("parent_case_id", String(40), ForeignKey(f"{SCHEMA}.cases.id", ondelete="SET NULL"),
           nullable=True),
    Column("status", String(24), nullable=False),
    Column("message", Text, nullable=False),
    Column("evidence", JSONB, server_default=text("'{}'::jsonb"), nullable=False),
    Column("extracted", JSONB(none_as_null=True), nullable=True),
    Column("human_review_reason", String(32), nullable=True),
    Column("passages", JSONB, server_default=text("'[]'::jsonb"), nullable=False),
    Column("needs_more_info", JSONB, server_default=text("'[]'::jsonb"), nullable=False),
    Column("decision", String(16), nullable=True),
    Column("reply", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    CheckConstraint(_in("status", CASE_STATUSES), name="cases_status_check"),
    CheckConstraint(f"decision IS NULL OR {_in('decision', DECISIONS)}", name="cases_decision_check"),
    Index("ix_agent_cases_tenant_status", "tenant_id", "status"),
    Index("ix_agent_cases_tenant_customer", "tenant_id", "customer_id"),
    Index("ix_agent_cases_created_at", "created_at"),
)

case_actions = Table(
    "case_actions",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("case_id", String(40), ForeignKey(f"{SCHEMA}.cases.id", ondelete="CASCADE"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("tool", String(32), nullable=False),
    Column("intent", String(32), nullable=False),
    Column("args", JSONB, server_default=text("'{}'::jsonb"), nullable=False),
    Column("citation_ids", JSONB, server_default=text("'[]'::jsonb"), nullable=False),
    Column("reason", Text, nullable=False),
    Column("guard", JSONB, nullable=False),  # GuardDecision.model_dump(mode="json")
    Column("decision", String(16), nullable=False),  # == guard["decision"], for SQL filtering
    Column("review_status", String(16), server_default="none", nullable=False),
    Column("reviewer", String(100), nullable=True),
    Column("review_reason", Text, nullable=True),
    Column("exec_status", String(16), server_default="not_run", nullable=False),
    Column("result", JSONB(none_as_null=True), nullable=True),
    Column("error", Text, nullable=True),
    Column("executed_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("case_id", "seq", name="case_actions_case_seq_key"),
    CheckConstraint(_in("decision", DECISIONS), name="case_actions_decision_check"),
    CheckConstraint(_in("review_status", REVIEW_STATUSES), name="case_actions_review_status_check"),
    CheckConstraint(_in("exec_status", EXEC_STATUSES), name="case_actions_exec_status_check"),
)

case_messages = Table(
    "case_messages",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("case_id", String(40), ForeignKey(f"{SCHEMA}.cases.id", ondelete="CASCADE"), nullable=False),
    Column("role", String(16), nullable=False),
    Column("content", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    CheckConstraint(_in("role", ROLES), name="case_messages_role_check"),
    Index("ix_agent_case_messages_case_id", "case_id"),
)
