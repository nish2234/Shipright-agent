"""Row <-> domain conversion shared by SqlCaseStore and MemoryCaseStore.

Rows are plain dicts keyed by the column names in `store.tables`, holding JSON-safe values
(`model_dump(mode="json")`: Decimals become strings). Both stores keep exactly these rows, so they
validate, serialise and assemble results identically.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import TypeAdapter

from ..api.schemas import ActionView, CaseDetail, CaseStatus, CaseSummary, ExecStatus, ReviewStatus
from ..models import (
    ActionDecision,
    Decision,
    Evidence,
    ExtractedRequest,
    GuardDecision,
    HumanReviewReason,
    Passage,
)
from ..policy.facts import OpenCase
from .base import ACTION_FIELDS, CASE_FIELDS

EXECUTED = frozenset({"succeeded", "failed"})  # exec_status values that stamp executed_at
ROLES = frozenset({"customer", "agent"})

_CASE: dict[str, TypeAdapter[Any]] = {
    "status": TypeAdapter(CaseStatus),
    "extracted": TypeAdapter(ExtractedRequest | None),
    "human_review_reason": TypeAdapter(HumanReviewReason | None),
    "passages": TypeAdapter(list[Passage]),
    "needs_more_info": TypeAdapter(list[str]),
    "decision": TypeAdapter(Decision | None),
    "reply": TypeAdapter(str | None),
}
_ACTION: dict[str, TypeAdapter[Any]] = {
    "review_status": TypeAdapter(ReviewStatus),
    "reviewer": TypeAdapter(str | None),
    "review_reason": TypeAdapter(str | None),
    "exec_status": TypeAdapter(ExecStatus),
    "result": TypeAdapter(dict[str, Any] | None),
    "error": TypeAdapter(str | None),
    "guard": TypeAdapter(GuardDecision),
}
_LIST_FIELDS = frozenset({"passages", "needs_more_info"})  # NOT NULL columns: None means []
assert set(_CASE) == CASE_FIELDS and set(_ACTION) == ACTION_FIELDS
_SUMMARY_KEYS = tuple(CaseSummary.model_fields)
_ACTION_VIEW_KEYS = tuple(ActionView.model_fields)


def _encode(adapters: Mapping[str, TypeAdapter[Any]], kind: str, fields: Mapping[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(fields) - set(adapters))
    if unknown:
        raise ValueError(f"unknown {kind} field(s): {', '.join(unknown)}")
    out: dict[str, Any] = {}
    for name, value in fields.items():
        if value is None and name in _LIST_FIELDS:
            value = []
        adapter = adapters[name]
        # pydantic's ValidationError is a ValueError, as the contract requires for bad values.
        out[name] = adapter.dump_python(adapter.validate_python(value), mode="json")
    return out


def encode_case_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Validate update_case kwargs and turn them into column values."""
    return _encode(_CASE, "case", fields)


def encode_action_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Validate update_action kwargs; a new guard also updates the denormalised `decision` column."""
    out = _encode(_ACTION, "action", fields)
    if "guard" in out:
        out["decision"] = out["guard"]["decision"]
    return out


def check_role(role: str) -> None:
    if role not in ROLES:
        raise ValueError(f"invalid message role {role!r} (expected customer | agent)")


def new_case_row(case_id: str, *, tenant_id: str, customer_id: str, message: str, evidence: Evidence,
                 parent_case_id: str | None) -> dict[str, Any]:
    """Column values for a fresh case (timestamps are added by the store)."""
    return {
        "id": case_id, "tenant_id": tenant_id, "customer_id": customer_id, "parent_case_id": parent_case_id,
        "status": "processing", "message": message,
        "evidence": Evidence.model_validate(evidence).model_dump(mode="json"),
        "extracted": None, "human_review_reason": None, "passages": [], "needs_more_info": [],
        "decision": None, "reply": None,
    }


def action_rows(case_id: str, decisions: Iterable[ActionDecision]) -> list[dict[str, Any]]:
    """case_actions rows for save_actions: seq 1..n in plan order."""
    rows = []
    for seq, d in enumerate(decisions, start=1):
        d = ActionDecision.model_validate(d)
        a = d.action.model_dump(mode="json")
        rows.append({
            "case_id": case_id, "seq": seq, "tool": a["tool"], "intent": a["intent"], "args": a["args"],
            "citation_ids": a["citation_ids"], "reason": a["reason"],
            "guard": d.guard.model_dump(mode="json"), "decision": d.guard.decision,
            "review_status": "pending" if d.guard.decision == "NEEDS_APPROVAL" else "none",
            "reviewer": None, "review_reason": None, "exec_status": "not_run", "result": None,
            "error": None, "executed_at": None,
        })
    return rows


def action_view(row: Mapping[str, Any]) -> ActionView:
    return ActionView.model_validate({k: row[k] for k in _ACTION_VIEW_KEYS})


def case_summary(row: Mapping[str, Any]) -> CaseSummary:
    return CaseSummary.model_validate({k: row[k] for k in _SUMMARY_KEYS})


def case_detail(row: Mapping[str, Any], actions: Iterable[Mapping[str, Any]]) -> CaseDetail:
    """`actions` must already be ordered by seq."""
    data = {k: row[k] for k in CaseDetail.model_fields if k != "actions"}
    return CaseDetail.model_validate({**data, "actions": [action_view(a) for a in actions]})


def _order_id(args: Any) -> int | None:
    value = args.get("order_id") if isinstance(args, Mapping) else None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def group_open_cases(pending: Iterable[tuple[str, str, Any]]) -> list[OpenCase]:
    """(case_id, tool, args) of pending actions, ordered by case then seq → one OpenCase per
    (case_id, order_id) in first-seen order, tools de-duplicated in seq order."""
    groups: dict[tuple[str, int | None], list[str]] = {}
    for case_id, tool, args in pending:
        tools = groups.setdefault((case_id, _order_id(args)), [])
        if tool not in tools:
            tools.append(tool)
    return [OpenCase(case_id=c, order_id=o, tools=t) for (c, o), t in groups.items()]
