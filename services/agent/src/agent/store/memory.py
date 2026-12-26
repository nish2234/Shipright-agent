"""In-process CaseStore for unit/pipeline tests (same contract and test suite as SqlCaseStore)."""

from __future__ import annotations

import copy
import threading
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from ..api.schemas import ActionView, CaseDetail, CaseStatus, CaseSummary
from ..models import ActionDecision, Evidence
from ..policy.facts import OpenCase
from . import codec
from .base import OPEN_STATUSES, CaseNotFound
from .ids import new_case_id

_TICK = timedelta(microseconds=1)


class MemoryCaseStore:
    """Rows are kept as JSON-safe dicts (like the SQL columns); every read builds fresh models and
    every write copies its input, so callers can never mutate stored state."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cases: dict[str, dict[str, Any]] = {}
        self._actions: dict[str, list[dict[str, Any]]] = {}
        self._messages: dict[str, list[dict[str, Any]]] = {}
        self._last_ts = datetime.min.replace(tzinfo=UTC)

    def _now(self) -> datetime:
        # Strictly increasing, so ordering and updated_at bumps are deterministic.
        self._last_ts = max(datetime.now(UTC), self._last_ts + _TICK)
        return self._last_ts

    def _case(self, case_id: str) -> dict[str, Any]:
        try:
            return self._cases[case_id]
        except KeyError:
            raise CaseNotFound(case_id) from None

    def create_case(self, *, tenant_id: str, customer_id: str, message: str, evidence: Evidence,
                    parent_case_id: str | None = None) -> str:
        case_id = new_case_id()
        row = codec.new_case_row(case_id, tenant_id=tenant_id, customer_id=customer_id, message=message,
                                 evidence=evidence, parent_case_id=parent_case_id)
        with self._lock:
            if parent_case_id is not None:
                self._case(parent_case_id)  # FK
            now = self._now()
            self._cases[case_id] = {**row, "created_at": now, "updated_at": now}
            self._actions[case_id] = []
            self._messages[case_id] = []
        return case_id

    def update_case(self, case_id: str, **fields: Any) -> None:
        values = codec.encode_case_fields(fields)
        with self._lock:
            row = self._case(case_id)
            row.update(values)
            row["updated_at"] = max(self._now(), row["updated_at"] + _TICK)

    def save_actions(self, case_id: str, decisions: list[ActionDecision]) -> list[ActionView]:
        rows = codec.action_rows(case_id, decisions)
        with self._lock:
            self._case(case_id)
            self._actions[case_id] = rows
            return [codec.action_view(r) for r in copy.deepcopy(rows)]

    def update_action(self, case_id: str, seq: int, **fields: Any) -> None:
        values = copy.deepcopy(codec.encode_action_fields(fields))
        with self._lock:
            self._case(case_id)
            row = next((a for a in self._actions[case_id] if a["seq"] == seq), None)
            if row is None:
                raise CaseNotFound(f"{case_id} action {seq}")
            row.update(values)
            if values.get("exec_status") in codec.EXECUTED:
                row["executed_at"] = self._now()

    def add_message(self, case_id: str, role: str, content: str) -> None:
        codec.check_role(role)
        with self._lock:
            self._case(case_id)
            self._messages[case_id].append({"role": role, "content": content, "created_at": self._now()})

    def messages(self, case_id: str) -> list[dict[str, Any]]:
        """Transcript, oldest first (test helper; not part of the CaseStore contract)."""
        with self._lock:
            return copy.deepcopy(self._messages.get(case_id, []))

    def get_case(self, case_id: str) -> CaseDetail | None:
        with self._lock:
            row = self._cases.get(case_id)
            if row is None:
                return None
            actions = sorted(self._actions[case_id], key=lambda a: a["seq"])
            return codec.case_detail(copy.deepcopy(row), copy.deepcopy(actions))

    def list_cases(self, *, tenant_id: str | None = None,
                   statuses: Iterable[CaseStatus] | None = None, limit: int = 50) -> list[CaseSummary]:
        wanted = None if statuses is None else set(statuses)
        with self._lock:
            rows = [r for r in self._cases.values()
                    if (tenant_id is None or r["tenant_id"] == tenant_id)
                    and (wanted is None or r["status"] in wanted)]
            rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
            return [codec.case_summary(r) for r in rows[:max(limit, 0)]]

    def open_cases(self, *, tenant_id: str, customer_id: str,
                   exclude: Iterable[str] = ()) -> list[OpenCase]:
        skip = set(exclude)
        with self._lock:
            cases = sorted(
                (r for r in self._cases.values()
                 if r["tenant_id"] == tenant_id and r["customer_id"] == customer_id
                 and r["status"] in OPEN_STATUSES and r["id"] not in skip),
                key=lambda r: (r["created_at"], r["id"]),
            )
            pending = [(r["id"], a["tool"], copy.deepcopy(a["args"]))
                       for r in cases
                       for a in sorted(self._actions[r["id"]], key=lambda a: a["seq"])
                       if a["review_status"] == "pending"]
        return codec.group_open_cases(pending)

    def reset(self) -> None:
        with self._lock:
            self._cases.clear()
            self._actions.clear()
            self._messages.clear()
