"""Case store contract (agent.cases / agent.case_actions / agent.case_messages).

Two implementations share this contract and the same test suite:
- `store.cases.SqlCaseStore`   — Postgres (Supabase), used by the running service.
- `store.memory.MemoryCaseStore` — in-process, used by unit/pipeline tests.

All methods are synchronous; the pipeline calls them via `asyncio.to_thread` where it matters.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Protocol

from ..api.schemas import ActionView, CaseDetail, CaseStatus, CaseSummary
from ..models import ActionDecision, Evidence
from ..policy.facts import OpenCase

# Cases whose pending actions count as "in flight" for guard check G5.duplicate. human_review is
# included because an execution_failed case can still hold actions awaiting a reviewer.
OPEN_STATUSES: frozenset[str] = frozenset({"processing", "pending_approval", "human_review"})

CASE_FIELDS = frozenset({
    "status", "extracted", "human_review_reason", "passages", "needs_more_info", "decision", "reply",
})
ACTION_FIELDS = frozenset({
    "review_status", "reviewer", "review_reason", "exec_status", "result", "error", "guard",
})


class CaseNotFound(KeyError):
    pass


class CaseStore(Protocol):
    def create_case(self, *, tenant_id: str, customer_id: str, message: str, evidence: Evidence,
                    parent_case_id: str | None = None) -> str:
        """Insert a case with status `processing`; return its id (`case_<26 chars>`)."""

    def update_case(self, case_id: str, **fields: Any) -> None:
        """Set any of CASE_FIELDS. Values are domain objects (ExtractedRequest, list[Passage], …) or
        None. Bumps updated_at. Unknown field → ValueError. Missing case → CaseNotFound."""

    def save_actions(self, case_id: str, decisions: list[ActionDecision]) -> list[ActionView]:
        """Replace all actions of the case. seq = 1..n in plan order.
        review_status = "pending" if guard is NEEDS_APPROVAL else "none"; exec_status = "not_run"."""

    def update_action(self, case_id: str, seq: int, **fields: Any) -> None:
        """Set any of ACTION_FIELDS (guard = GuardDecision). Setting exec_status to succeeded/failed
        stamps executed_at. Unknown field → ValueError. Missing case/seq → CaseNotFound."""

    def add_message(self, case_id: str, role: str, content: str) -> None:
        """Append to the case transcript (role: customer | agent)."""

    def get_case(self, case_id: str) -> CaseDetail | None: ...

    def list_cases(self, *, tenant_id: str | None = None,
                   statuses: Iterable[CaseStatus] | None = None, limit: int = 50) -> list[CaseSummary]:
        """Newest first (created_at desc)."""

    def open_cases(self, *, tenant_id: str, customer_id: str,
                   exclude: Iterable[str] = ()) -> list[OpenCase]:
        """Other in-flight cases of this customer (status in OPEN_STATUSES, id not in exclude).
        One OpenCase per (case_id, order_id) listing tools of actions with review_status "pending".
        order_id comes from action args["order_id"] (None if absent)."""

    def reset(self) -> None:
        """Delete every case (and, by cascade, actions + messages). Evals only."""
