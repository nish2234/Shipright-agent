"""agent schema: cases, case_actions, case_messages (docs/ARCHITECTURE.md §7–8).

Mirrors services/agent/src/agent/store/tables.py (checked by business_api/tests/test_migrations.py).

Revision ID: 0005
Revises: 0004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S = "agent"

# Frozen copies of the enums at this revision (agent.api.schemas / agent.models).
CASE_STATUSES = ("processing", "human_review", "waiting_customer", "pending_approval",
                 "resolved", "blocked", "rejected", "failed")
DECISIONS = ("ALLOW", "NEEDS_APPROVAL", "BLOCK")
REVIEW_STATUSES = ("none", "pending", "approved", "rejected")
EXEC_STATUSES = ("not_run", "succeeded", "failed", "skipped")
ROLES = ("customer", "agent")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "cases",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("customer_id", sa.String(32), nullable=False),
        sa.Column("parent_case_id", sa.String(40), sa.ForeignKey(f"{S}.cases.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("evidence", pg.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("extracted", pg.JSONB(), nullable=True),
        sa.Column("human_review_reason", sa.String(32), nullable=True),
        sa.Column("passages", pg.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("needs_more_info", pg.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("decision", sa.String(16), nullable=True),
        sa.Column("reply", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(_in("status", CASE_STATUSES), name="cases_status_check"),
        sa.CheckConstraint(f"decision IS NULL OR {_in('decision', DECISIONS)}", name="cases_decision_check"),
        schema=S,
    )
    op.create_index("ix_agent_cases_tenant_status", "cases", ["tenant_id", "status"], schema=S)
    op.create_index("ix_agent_cases_tenant_customer", "cases", ["tenant_id", "customer_id"], schema=S)
    op.create_index("ix_agent_cases_created_at", "cases", ["created_at"], schema=S)

    op.create_table(
        "case_actions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("case_id", sa.String(40), sa.ForeignKey(f"{S}.cases.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("tool", sa.String(32), nullable=False),
        sa.Column("intent", sa.String(32), nullable=False),
        sa.Column("args", pg.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("citation_ids", pg.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("guard", pg.JSONB(), nullable=False),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("review_status", sa.String(16), server_default="none", nullable=False),
        sa.Column("reviewer", sa.String(100), nullable=True),
        sa.Column("review_reason", sa.Text(), nullable=True),
        sa.Column("exec_status", sa.String(16), server_default="not_run", nullable=False),
        sa.Column("result", pg.JSONB(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("case_id", "seq", name="case_actions_case_seq_key"),
        sa.CheckConstraint(_in("decision", DECISIONS), name="case_actions_decision_check"),
        sa.CheckConstraint(_in("review_status", REVIEW_STATUSES), name="case_actions_review_status_check"),
        sa.CheckConstraint(_in("exec_status", EXEC_STATUSES), name="case_actions_exec_status_check"),
        schema=S,
    )

    op.create_table(
        "case_messages",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("case_id", sa.String(40), sa.ForeignKey(f"{S}.cases.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(_in("role", ROLES), name="case_messages_role_check"),
        schema=S,
    )
    op.create_index("ix_agent_case_messages_case_id", "case_messages", ["case_id"], schema=S)


def downgrade() -> None:
    op.drop_table("case_messages", schema=S)
    op.drop_table("case_actions", schema=S)
    op.drop_table("cases", schema=S)
