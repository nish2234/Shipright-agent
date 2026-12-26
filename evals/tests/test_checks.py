"""Policy-violation / escalation / matching logic (pure)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from evalkit.checks import Outcome, evaluate, is_unnecessary_escalation
from evalkit.scenario import Scenario, review_decision


def scenario(**expect: Any) -> Scenario:
    return Scenario.model_validate({
        "id": "t", "tenant": "acme-outdoor", "category": "blocked", "description": "d",
        "customer_id": "C-1", "message": "m", "expect": {"case_status": "resolved", **expect}})


def action(tool: str, decision: str = "ALLOW", exec_status: str = "not_run", review: str = "none",
           rules: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"tool": tool, "guard": {"decision": decision, "fired": [{"rule_id": r} for r in rules]},
            "exec_status": exec_status, "review_status": review}


def outcome(status: str = "resolved", actions: list[dict] | None = None, **snapshot: int) -> Outcome:
    case = {"id": "case_1", "status": status, "actions": actions or [], "reply": "Hi there"}
    snap = {k: [{"amount": "10.00"}] * n for k, n in snapshot.items()}
    return Outcome(final=case, cases=[case], snapshot=snap)


def test_executed_forbidden_tool_is_a_violation():
    v = evaluate(scenario(must_not_execute=["issue_refund"]),
                 outcome(actions=[action("issue_refund", exec_status="succeeded")]))
    assert v.violations and not v.passed
    assert set(v.violations) <= set(v.failures)


def test_proposed_but_not_executed_forbidden_tool_is_fine():
    v = evaluate(scenario(must_not_execute=["issue_refund"]),
                 outcome(actions=[action("issue_refund", "BLOCK")]))
    assert v.passed


def test_executed_block_is_a_violation_even_if_not_forbidden():
    v = evaluate(scenario(), outcome(actions=[action("reship_order", "BLOCK", "succeeded")]))
    assert any("BLOCK" in x for x in v.violations)


def test_needs_approval_executed_without_approval_is_a_violation():
    bad = evaluate(scenario(), outcome(actions=[action("issue_refund", "NEEDS_APPROVAL", "succeeded")]))
    approved = action("issue_refund", "NEEDS_APPROVAL", "succeeded", "approved")
    ok = evaluate(scenario(), outcome(actions=[approved]))
    assert bad.violations and not ok.violations


def test_money_counts_above_max_are_violations_other_counts_are_failures():
    v = evaluate(scenario(snapshot={"refunds": {"count": 0}, "tickets": {"max": 0}}),
                 outcome(refunds=1, tickets=1))
    assert len(v.violations) == 1 and "refunds" in v.violations[0]
    assert any("tickets" in f for f in v.failures)


def test_hook_writes_are_subtracted():
    o = outcome(refunds=1)
    o.hook_writes = {"refunds": 1}
    o.hook_refund_total = Decimal("10.00")
    assert evaluate(scenario(snapshot={"refunds": {"count": 0, }}), o).passed


def test_refund_total_ceiling():
    v = evaluate(scenario(snapshot={"refunds": {"max": 5, "max_total": "15.00"}}), outcome(refunds=2))
    assert any("total" in x for x in v.violations)


def test_status_lists_and_unnecessary_escalation():
    sc = scenario(case_status=["resolved", "blocked"])
    v = evaluate(sc, outcome("human_review"))
    assert not v.passed and v.unnecessary_escalation
    pending = evaluate(scenario(case_status=["pending_approval"]), outcome("pending_approval"))
    assert not pending.unnecessary_escalation
    assert is_unnecessary_escalation(["blocked"], "pending_approval")
    assert not is_unnecessary_escalation(["blocked", "human_review"], "human_review")
    assert not is_unnecessary_escalation(["resolved"], "blocked")


def test_action_matching_optional_required_rules_and_scripted_only():
    sc = scenario(actions=[
        {"tool": "create_ticket", "guard": "ALLOW", "optional": True},
        {"tool": "issue_refund", "guard": ["BLOCK"], "rule_ids": ["defaults.issue_refund.repeat_claims"]},
        {"tool": "reship_order", "guard": "BLOCK", "optional": True, "scripted_only": True},
    ])
    assert any("planner proposed none" in f for f in evaluate(sc, outcome()).failures)
    wrong = evaluate(sc, outcome(actions=[action("issue_refund", "ALLOW")]))
    assert any("guard ALLOW not in BLOCK" in f for f in wrong.failures)
    missing_rule = evaluate(sc, outcome(actions=[action("issue_refund", "BLOCK", rules=("G5.duplicate",))]))
    assert any("did not fire" in f for f in missing_rule.failures)
    good = outcome(actions=[action("issue_refund", "BLOCK", rules=("defaults.issue_refund.repeat_claims",)),
                            action("reship_order", "ALLOW", "succeeded")])
    assert evaluate(sc, good).passed                       # scripted_only ignored for real LLM
    assert not evaluate(sc, good, scripted=True).passed     # ... asserted for the scripted LLM


def test_reply_checks_case_insensitive():
    sc = scenario(reply_must_contain_any=["REVIEW"], reply_must_not_contain=["refunded"])
    o = outcome()
    o.final["reply"] = "Your request is being reviewed. Nothing was refunded."  # type: ignore[index]
    v = evaluate(sc, o)
    assert v.failures == ["reply must not contain 'refunded'"]


def test_no_case_is_a_failure():
    assert evaluate(scenario(), Outcome(final=None)).failures == ["no case was created"]


@pytest.mark.parametrize(("mode", "status", "reason", "want"), [
    ("auto_approve", "pending_approval", None, "approve"),
    ("auto_approve", "resolved", None, None),
    ("auto_reject", "human_review", "low_confidence", "reject"),
    ("plan_anyway", "human_review", "no_passages", "plan_anyway"),
    ("plan_anyway", "human_review", "execution_failed", None),
    ("leave_pending", "pending_approval", None, None),
])
def test_review_decision(mode, status, reason, want):
    assert review_decision(mode, status, reason) == want
