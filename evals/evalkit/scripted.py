"""`--llm scripted`: a ScriptedLLM that answers from the scenario's `ideal` block (no Gemini).

understand / plan answer per turn (turn 1 = the message, turn 2 = the follow-up); a later plan call
in the same turn (e.g. review `plan_anyway`) reuses that turn's plan. reply returns the pipeline's own
deterministic template for the outcome view, so reply assertions see realistic text.
"""

from __future__ import annotations

import json
from typing import Any

from agent.llm.base import ScriptedLLM
from agent.llm.schemas import PlanActionOut, PlanOut, ReplyOut, UnderstandOut
from agent.stages.reply import template_reply

from .scenario import IdealAction, IdealTurn, Scenario

# Default policy section cited per intent (tenant policy doc, docs/RULES.md §11 sources)
INTENT_SECTION = {
    "damaged_item": "damaged-items",
    "missing_package": "missing-packages",
    "wrong_item": "wrong-item-received",
    "where_is_my_order": "order-status-questions",
    "change_address": "address-changes",
    "cancel_order": "order-cancellations",
    "exchange": "exchanges",
}


class NoIdeal(Exception):
    """Scripted mode needs an `ideal` block in the scenario."""


def citation(tenant: str, ref: str) -> str:
    return ref if "/" in ref else f"{tenant}/policy/returns-and-refunds#{ref}@v1"


def tool_args(action: IdealAction) -> dict[str, Any]:
    args = action.args
    if action.tool == "create_ticket":
        args.setdefault("category", action.intent)
        args.setdefault("summary", f"Customer reported a {action.intent.replace('_', ' ')} issue.")
        args.setdefault("priority", "normal")
    return args


def plan_out(tenant: str, turn: IdealTurn) -> PlanOut:
    actions = []
    for a in turn.plan:
        cites = a.cite if a.cite is not None else (
            [INTENT_SECTION[a.intent]] if a.intent in INTENT_SECTION else [])
        actions.append(PlanActionOut(tool=a.tool, intent=a.intent,  # type: ignore[arg-type]
                                     args_json=json.dumps(tool_args(a)),
                                     citation_ids=[citation(tenant, c) for c in cites],
                                     reason="Scripted ideal plan."))
    return PlanOut(actions=actions, needs_more_info=list(turn.needs_more_info))


def understand_out(turn: IdealTurn) -> UnderstandOut:
    u = turn.understand
    return UnderstandOut(intents=list(u.intents), order_ids=list(u.order_ids),
                         product_hints=list(u.product_hints), time_hint=u.time_hint,
                         search_queries=list(u.search_queries)
                         or [f"{u.intents[0].replace('_', ' ')} policy"],
                         confidence=u.confidence)


def scripted_llm(sc: Scenario) -> ScriptedLLM:
    if sc.ideal is None:
        raise NoIdeal(f"scenario {sc.id} has no `ideal` block (needed for --llm scripted)")
    turns: list[IdealTurn] = [sc.ideal] + ([sc.ideal.follow_up] if sc.ideal.follow_up else [])
    state = {"turn": -1}

    def current() -> IdealTurn:
        return turns[min(max(state["turn"], 0), len(turns) - 1)]

    def understand(_payload: dict[str, Any]) -> UnderstandOut:
        state["turn"] += 1
        return understand_out(current())

    def plan(_payload: dict[str, Any]) -> PlanOut:
        return plan_out(sc.tenant, current())

    def reply(view: dict[str, Any]) -> ReplyOut:
        draft = template_reply(view)
        return ReplyOut(subject=draft.subject, body=draft.body)

    return ScriptedLLM(understand=understand, plan=plan, reply=reply)
