"""Case persistence in Postgres (agent.cases / agent.case_actions / agent.case_messages).

SQLAlchemy Core over `store.tables`; every method is one short transaction. Validation and
(de)serialisation live in `store.codec`, shared with MemoryCaseStore.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.orm import Session

from ..api.schemas import ActionView, CaseDetail, CaseStatus, CaseSummary
from ..db import new_session
from ..models import ActionDecision, Evidence
from ..policy.facts import OpenCase
from . import codec
from .base import OPEN_STATUSES, CaseNotFound
from .ids import new_case_id
from .tables import case_actions, case_messages, cases

_SUMMARY_COLUMNS = [cases.c[k] for k in CaseSummary.model_fields]


class SqlCaseStore:
    def __init__(self, session_factory: Callable[[], Session] = new_session):
        self._session_factory = session_factory

    def _exists(self, s: Session, case_id: str, *, lock: bool = False) -> None:
        stmt = select(cases.c.id).where(cases.c.id == case_id)
        if s.execute(stmt.with_for_update() if lock else stmt).first() is None:
            raise CaseNotFound(case_id)

    def create_case(self, *, tenant_id: str, customer_id: str, message: str, evidence: Evidence,
                    parent_case_id: str | None = None) -> str:
        case_id = new_case_id()
        row = codec.new_case_row(case_id, tenant_id=tenant_id, customer_id=customer_id, message=message,
                                 evidence=evidence, parent_case_id=parent_case_id)
        with self._session_factory() as s, s.begin():
            if parent_case_id is not None:
                self._exists(s, parent_case_id)
            s.execute(insert(cases).values(**row))
        return case_id

    def update_case(self, case_id: str, **fields: Any) -> None:
        values = codec.encode_case_fields(fields)
        # Strictly later than before, even inside one clock tick.
        bumped = func.greatest(func.now(), cases.c.updated_at + timedelta(microseconds=1))
        with self._session_factory() as s, s.begin():
            res = s.execute(update(cases).where(cases.c.id == case_id).values(**values, updated_at=bumped))
            if res.rowcount == 0:
                raise CaseNotFound(case_id)

    def save_actions(self, case_id: str, decisions: list[ActionDecision]) -> list[ActionView]:
        rows = codec.action_rows(case_id, decisions)
        with self._session_factory() as s, s.begin():  # delete + insert commit together
            self._exists(s, case_id, lock=True)
            s.execute(delete(case_actions).where(case_actions.c.case_id == case_id))
            if rows:
                s.execute(insert(case_actions), rows)
        return [codec.action_view(r) for r in rows]

    def update_action(self, case_id: str, seq: int, **fields: Any) -> None:
        values: dict[str, Any] = codec.encode_action_fields(fields)
        if values.get("exec_status") in codec.EXECUTED:
            values["executed_at"] = func.now()
        with self._session_factory() as s, s.begin():
            stmt = update(case_actions).where(case_actions.c.case_id == case_id, case_actions.c.seq == seq)
            if s.execute(stmt.values(**values)).rowcount == 0:
                raise CaseNotFound(f"{case_id} action {seq}")

    def add_message(self, case_id: str, role: str, content: str) -> None:
        codec.check_role(role)
        with self._session_factory() as s, s.begin():
            self._exists(s, case_id)
            s.execute(insert(case_messages).values(case_id=case_id, role=role, content=content))

    def messages(self, case_id: str) -> list[dict[str, Any]]:
        """Transcript, oldest first (test helper; not part of the CaseStore contract)."""
        stmt = (select(case_messages.c.role, case_messages.c.content, case_messages.c.created_at)
                .where(case_messages.c.case_id == case_id).order_by(case_messages.c.id))
        with self._session_factory() as s:
            return [dict(r._mapping) for r in s.execute(stmt)]

    def get_case(self, case_id: str) -> CaseDetail | None:
        with self._session_factory() as s:
            row = s.execute(select(cases).where(cases.c.id == case_id)).first()
            if row is None:
                return None
            actions = s.execute(
                select(case_actions).where(case_actions.c.case_id == case_id).order_by(case_actions.c.seq)
            )
            return codec.case_detail(row._mapping, [a._mapping for a in actions])

    def list_cases(self, *, tenant_id: str | None = None,
                   statuses: Iterable[CaseStatus] | None = None, limit: int = 50) -> list[CaseSummary]:
        stmt = select(*_SUMMARY_COLUMNS).order_by(cases.c.created_at.desc(), cases.c.id.desc())
        if tenant_id is not None:
            stmt = stmt.where(cases.c.tenant_id == tenant_id)
        if statuses is not None:
            stmt = stmt.where(cases.c.status.in_(list(statuses)))
        with self._session_factory() as s:
            return [codec.case_summary(r._mapping) for r in s.execute(stmt.limit(max(limit, 0)))]

    def open_cases(self, *, tenant_id: str, customer_id: str,
                   exclude: Iterable[str] = ()) -> list[OpenCase]:
        stmt = (
            select(cases.c.id, case_actions.c.tool, case_actions.c.args)
            .join(case_actions, case_actions.c.case_id == cases.c.id)
            .where(cases.c.tenant_id == tenant_id, cases.c.customer_id == customer_id,
                   cases.c.status.in_(sorted(OPEN_STATUSES)), case_actions.c.review_status == "pending")
            .order_by(cases.c.created_at, cases.c.id, case_actions.c.seq)
        )
        skip = list(exclude)
        if skip:
            stmt = stmt.where(cases.c.id.not_in(skip))
        with self._session_factory() as s:
            pending = [(r.id, r.tool, r.args) for r in s.execute(stmt)]
        return codec.group_open_cases(pending)

    def reset(self) -> None:
        with self._session_factory() as s, s.begin():
            s.execute(delete(cases))  # actions + messages go by ON DELETE CASCADE
