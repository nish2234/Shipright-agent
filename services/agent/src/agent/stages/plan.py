"""Stage C — Plan (Gemini Flash, structured output, no tools). Spec: ARCHITECTURE.md §3.C.

The planner only *proposes* actions; the guard (stage D) decides. This module:
- builds a compact payload from the CaseContext + tenant policy (enabled intents only, their allowed
  tools, the JSON schema of each tool's args, owned orders, passages with citation ids);
- converts the LLM's `PlanOut` into a `Plan`. `args_json` that is not a JSON object is kept as
  `{"_invalid_args_json": raw}` so guard G1 blocks it visibly instead of it silently disappearing.
  Citation ids are passed through untouched (guard G7 checks them).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from ..llm.base import LLMError, StructuredLLM
from ..llm.schemas import PlanActionOut, PlanOut
from ..models import CaseContext, Plan, PlannedAction
from ..policy.loader import load_policy
from ..policy.tools import TOOL_ARGS

MAX_ACTIONS = 10
HISTORY_TURNS = 10
INVALID_ARGS_KEY = "_invalid_args_json"


def _compact_order(o: dict[str, Any]) -> dict[str, Any]:
    ship = o.get("shipment") or {}
    return {
        "id": o.get("id"),
        "status": o.get("status"),
        "placed_at": o.get("placed_at"),
        "total": o.get("total"),
        "items": [{"sku": i.get("sku"), "name": i.get("name"), "qty": i.get("qty"),
                   "unit_price": i.get("unit_price")} for i in o.get("items") or []],
        "shipment": {"status": ship.get("status"), "carrier": ship.get("carrier"),
                     "delivered_at": ship.get("delivered_at"),
                     "last_scan_at": ship.get("last_scan_at")} if ship else None,
        "has_refund": bool(o.get("refunds")),
        "has_reship": bool(o.get("reships")),
    }


def _compact_ticket(t: dict[str, Any]) -> dict[str, Any]:
    return {k: t.get(k) for k in ("id", "order_id", "category", "status", "summary")}


def build_payload(ctx: CaseContext) -> dict[str, Any]:
    policy = load_policy(ctx.tenant_id)
    cfg = policy.config
    intents = [i for i in dict.fromkeys(ctx.extracted.intents) if policy.intent_enabled(i)]
    allowed = {i: list(cfg.intents[i].allowed_tools) for i in intents}  # type: ignore[index]
    tools = sorted({t for ts in allowed.values() for t in ts})
    customer = ctx.customer or {}
    return {
        "now": datetime.now(UTC).isoformat(timespec="seconds"),
        "tenant": {"id": cfg.tenant_id, "name": cfg.display_name, "currency": cfg.currency},
        "message": ctx.message,
        "history": [{"role": m.get("role", ""), "content": m.get("content", "")}
                    for m in ctx.history[-HISTORY_TURNS:]],
        "extracted": ctx.extracted.model_dump(mode="json"),
        "customer": {"id": ctx.customer_id, "name": customer.get("name"),
                     "created_at": customer.get("created_at")},
        "evidence": ctx.evidence.model_dump(mode="json"),
        "orders": [_compact_order(o) for o in ctx.orders],
        "open_tickets": [_compact_ticket(t) for t in ctx.open_tickets],
        "passages": [{"citation_id": p.citation_id, "corpus": p.corpus, "section_path": p.section_path,
                      "content": p.content}
                     for p in ctx.passages],
        "intents": intents,
        "allowed_tools": allowed,
        "tool_arg_schemas": {t: TOOL_ARGS[t].model_json_schema() for t in tools},
        "limits": {"max_actions": cfg.case_limits.max_actions,
                   "max_refund_total": str(cfg.case_limits.max_refund_total)},
    }


def _parse_args(raw: str) -> dict[str, Any]:
    try:
        args = json.loads(raw)
    except (TypeError, ValueError):
        return {INVALID_ARGS_KEY: raw}
    return args if isinstance(args, dict) else {INVALID_ARGS_KEY: raw}


def _to_action(a: PlanActionOut) -> PlannedAction:
    return PlannedAction(tool=a.tool, intent=a.intent, args=_parse_args(a.args_json),
                         citation_ids=[c.strip() for c in a.citation_ids if c and c.strip()],
                         reason=a.reason.strip() or "(no reason given)")


def to_plan(out: PlanOut) -> Plan:
    info: list[str] = []
    for item in out.needs_more_info:
        s = " ".join(str(item).split())
        if s and s not in info:
            info.append(s)
    return Plan(actions=[_to_action(a) for a in out.actions[:MAX_ACTIONS]], needs_more_info=info)


async def plan(ctx: CaseContext, *, llm: StructuredLLM) -> Plan:
    """Raises LLMError if no valid plan (pipeline → human_review / llm_error). See WP2 spec."""
    payload = build_payload(ctx)
    try:
        return to_plan(await llm.generate("plan", payload, PlanOut))
    except ValidationError as e:
        raise LLMError(f"plan output is invalid: {e.error_count()} error(s)") from e
