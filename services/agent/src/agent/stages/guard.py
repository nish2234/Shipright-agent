"""Stage D — Policy guard (code only). Spec: docs/RULES.md §6–9.

`evaluate_plan` is pure: plan + fact snapshot + compiled tenant policy → decision. It never calls
an LLM and never trusts values the LLM supplied beyond what the args *ask for*; every check reads
facts fetched from business-api.

`guard` is the async wrapper used by the pipeline (and by the re-check after human approval):
fetch fresh facts, then evaluate.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, ValidationError

from ..models import (
    TOOL_TIER,
    ActionDecision,
    CaseContext,
    Decision,
    FiredRule,
    GuardDecision,
    Plan,
    PlanDecision,
    PlannedAction,
)
from ..policy.conditions import CONDITIONS, EvalInput, money
from ..policy.facts import FactSnapshot, FactSource, OpenCase, OrderFacts, fetch_facts
from ..policy.loader import CompiledRule, TenantPolicy, load_carriers, load_policy
from ..policy.schema import CarrierConfig
from ..policy.tools import ORDER_REQUIRED, TOOL_ARGS

WHOLE_PLAN_RULES = {"G3.ownership", "G6.case_limits"}
_RANK: dict[Decision, int] = {"ALLOW": 0, "NEEDS_APPROVAL": 1, "BLOCK": 2}


def _block(rule_id: str, reason: str, source: str | None = None) -> FiredRule:
    return FiredRule(rule_id=rule_id, kind="block", reason=reason, source=source)


def _approval(rule_id: str, reason: str, source: str | None = None) -> FiredRule:
    return FiredRule(rule_id=rule_id, kind="require_approval", reason=reason, source=source)


def decide(fired: Iterable[FiredRule]) -> Decision:
    kinds = {f.kind for f in fired}
    if "block" in kinds:
        return "BLOCK"
    if "require_approval" in kinds:
        return "NEEDS_APPROVAL"
    return "ALLOW"


def worst(decisions: Iterable[Decision]) -> Decision:
    return max(decisions, key=_RANK.__getitem__, default="ALLOW")


# ---------- plan-level ----------

def _refund_total(plan: Plan) -> Decimal:
    total = Decimal("0")
    for a in plan.actions:
        if a.tool == "issue_refund":
            try:
                total += Decimal(str(a.args.get("amount", "0")))
            except InvalidOperation:
                continue  # G1 will block the malformed action
    return total


def _plan_limits(plan: Plan, policy: TenantPolicy) -> list[FiredRule]:
    limits = policy.config.case_limits
    fired = []
    if len(plan.actions) > limits.max_actions:
        fired.append(_block("G6.case_limits",
                            f"Plan has {len(plan.actions)} actions (max {limits.max_actions})"))
    total = _refund_total(plan)
    if total > limits.max_refund_total:
        fired.append(_block("G6.case_limits",
                            f"Refunds in this case total {money(total)} "
                            f"(max {money(limits.max_refund_total)})"))
    return fired


# ---------- per-action ----------

def _rule_fires(rule: CompiledRule, ev: EvalInput) -> FiredRule | None:
    """AND over conditions. Any evaluation error fails closed (BLOCK)."""
    try:
        if not all(CONDITIONS[name].check(param, ev) for name, param in rule.conditions):
            return None
        reason = "; ".join(CONDITIONS[name].explain(param, ev) for name, param in rule.conditions)
    except Exception as e:  # noqa: BLE001 — any failure must block, never allow
        return _block(rule.rule_id, f"Could not evaluate rule ({e}); blocked for safety", rule.source)
    return FiredRule(rule_id=rule.rule_id, kind=rule.kind, reason=reason,  # type: ignore[arg-type]
                     source=rule.source)


def _evaluate_action(action: PlannedAction, facts: FactSnapshot, policy: TenantPolicy,
                     carriers: dict[str, CarrierConfig], customer_id: str,
                     known_citations: set[str]) -> list[FiredRule]:
    fired: list[FiredRule] = []
    tier2 = TOOL_TIER[action.tool] == 2

    # G1 — schema
    args: BaseModel | None
    try:
        args = TOOL_ARGS[action.tool].model_validate(action.args)
    except ValidationError as e:
        args = None
        problems = "; ".join(f"{'.'.join(map(str, err['loc'])) or 'args'}: {err['msg']}"
                             for err in e.errors())
        fired.append(_block("G1.schema", f"Invalid arguments for {action.tool}: {problems}"))

    # G2 — intent enabled + tool allowed
    intent_ok = policy.intent_enabled(action.intent)
    if not intent_ok:
        fired.append(_block("G2.intent_tool",
                            f"Intent '{action.intent}' is not enabled for {policy.tenant_id}"))
    elif not policy.tool_allowed(action.intent, action.tool):
        fired.append(_block("G2.intent_tool",
                            f"Tool '{action.tool}' is not allowed for intent '{action.intent}'"))

    if args is None:
        return fired  # cannot evaluate facts-based checks on malformed args

    # G3 — ownership (do not reveal whether another customer's order exists)
    order_id = getattr(args, "order_id", None)
    order: OrderFacts | None = None
    order_ok = True
    if action.tool in ORDER_REQUIRED or order_id is not None:
        order = facts.orders.get(order_id) if order_id is not None else None
        if order is None or order.customer_id != customer_id:
            order, order_ok = None, False
            fired.append(_block("G3.ownership", f"Order {order_id} was not found for this customer"))

    if order is not None:
        # G4 — skus belong to the order
        order_skus = {i.sku for i in order.items}
        missing = [s for s in (getattr(args, "skus", None) or []) if s not in order_skus]
        if missing:
            fired.append(_block("G4.skus_in_order",
                                f"Item(s) {', '.join(missing)} are not in order {order.id}"))

        # G5 — duplicate in-flight case on the same order + tool
        dupes = [c.case_id for c in facts.open_cases
                 if c.order_id == order.id and action.tool in c.tools]
        if dupes:
            fired.append(_block("G5.duplicate",
                                f"Case {dupes[0]} already has a pending {action.tool} on order {order.id}"))

    # Configured rules (tool_defaults + intent) — only when facts are trustworthy
    if order_ok and intent_ok:
        ev = EvalInput(tool=action.tool, args=args, order=order, facts=facts, carriers=carriers)
        rules = policy.rules_for(action.intent, action.tool)
        for rule in rules:
            if (hit := _rule_fires(rule, ev)) is not None:
                fired.append(hit)
        # Default deny: tier-2 tool with no configured rules at all
        if not rules and tier2:
            fired.append(_approval("default.no_rules",
                                   f"{action.tool} has no configured rules for '{action.intent}'"))

    # G7 — tier-2 actions must cite a passage actually present in context
    if tier2 and not any(c in known_citations for c in action.citation_ids):
        fired.append(_approval("G7.citations", "No policy passage from the case context was cited"))

    return fired


# ---------- public ----------

def evaluate_plan(plan: Plan, facts: FactSnapshot, policy: TenantPolicy,
                  carriers: dict[str, CarrierConfig], *, customer_id: str,
                  known_citations: set[str]) -> PlanDecision:
    plan_fired = _plan_limits(plan, policy)
    per_action = [
        _evaluate_action(a, facts, policy, carriers, customer_id, known_citations) + plan_fired
        for a in plan.actions
    ]

    # A G3/G6 block anywhere blocks the whole plan (RULES.md §9)
    whole = [f for fired in per_action for f in fired if f.rule_id in WHOLE_PLAN_RULES]
    if whole:
        reason = f"Plan blocked: {whole[0].reason}"
        for fired in per_action:
            if not any(f.rule_id in WHOLE_PLAN_RULES for f in fired):
                fired.append(_block("G.whole_plan", reason))

    decisions = [
        ActionDecision(action=a, guard=GuardDecision(decision=decide(f), fired=f))
        for a, f in zip(plan.actions, per_action, strict=True)
    ]
    return PlanDecision(decision=worst(d.guard.decision for d in decisions), actions=decisions)


async def guard(plan: Plan, ctx: CaseContext, api: FactSource,
                open_cases: list[OpenCase] | None = None) -> tuple[PlanDecision, FactSnapshot]:
    """Fetch fresh facts and evaluate. Used for first evaluation and for re-check on approval."""
    policy = load_policy(ctx.tenant_id)
    facts = await fetch_facts(
        api, customer_id=ctx.customer_id, plan=plan, evidence=ctx.evidence,
        refund_lookback_days=policy.refund_lookback_days, open_cases=open_cases,
    )
    decision = evaluate_plan(plan, facts, policy, load_carriers(), customer_id=ctx.customer_id,
                             known_citations={p.citation_id for p in ctx.passages})
    return decision, facts
