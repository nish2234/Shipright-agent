"""Stages A (understand), C (plan), F (reply) with ScriptedLLM — no network, no Gemini."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from agent.errors import ApiError
from agent.llm.base import LLMError, ScriptedLLM
from agent.llm.schemas import PlanActionOut, PlanOut, ReplyOut, UnderstandOut
from agent.models import (
    ActionDecision,
    ActionResult,
    CaseContext,
    Evidence,
    ExtractedRequest,
    FiredRule,
    GuardDecision,
    Passage,
    PlanDecision,
    PlannedAction,
    ReplyDraft,
)
from agent.stages.plan import INVALID_ARGS_KEY, MAX_ACTIONS, plan
from agent.stages.reply import build_view, compose_reply, email_key, plain_reasons, send_reply
from agent.stages.understand import understand

from conftest import facts, order

ACME_INTENTS = ["damaged_item", "missing_package", "wrong_item", "where_is_my_order",
                "change_address", "cancel_order", "exchange"]
CITE = "acme-outdoor/policy/returns-and-refunds#damaged-items@v1"
MSG = "My tent from order 1101 arrived smashed"


def order_1101(**over: Any) -> dict[str, Any]:
    o = {
        "id": 1101, "tenant_id": "acme-outdoor", "customer_id": "C-101", "status": "placed",
        "placed_at": "2026-12-13T10:00:00Z", "currency": "USD", "subtotal": "180.00",
        "shipping": "0.00", "total": "180.00",
        "shipping_address": {"line1": "12 Pine St", "city": "Boulder", "state": "CO",
                             "postal_code": "80302", "country": "US"},
        "items": [{"sku": "ACM-TENT-X2", "name": "Trailblazer X2 Tent (2-person)", "qty": 1,
                   "unit_price": "180.00", "line_total": "180.00"}],
        "shipment": {"id": "S-1101", "order_id": 1101, "carrier": "swiftship",
                     "tracking_number": "SW1", "status": "delivered",
                     "delivered_at": "2026-12-17T10:00:00Z", "last_scan_at": "2026-12-17T10:00:00Z",
                     "events": [{"status": "delivered", "at": "2026-12-17T10:00:00Z"}]},
        "refunds": [], "reships": [],
    }
    o.update(over)
    return o


def ctx(tenant: str = "acme-outdoor", intents: list[str] | None = None, photo: bool = False,
        orders: list[dict] | None = None, history: list[dict] | None = None) -> CaseContext:
    return CaseContext(
        tenant_id=tenant, customer_id="C-101", message=MSG, history=history or [],
        evidence=Evidence(photo=photo),
        extracted=ExtractedRequest(intents=intents or ["damaged_item"], order_ids=[1101],
                                   search_queries=["damaged item refund"], confidence=0.95),
        customer={"id": "C-101", "name": "Dana Reyes", "email": "dana@example.com",
                  "created_at": "2025-01-01T00:00:00Z"},
        orders=[order_1101()] if orders is None else orders,
        open_tickets=[{"id": "T-1", "order_id": 999, "category": "exchange", "status": "open",
                       "summary": "swap", "customer_id": "C-101"}],
        passages=[Passage(citation_id=CITE, corpus="policy", section_path="Returns > Damaged Items",
                          content="Refund or replacement within 30 days of delivery.", score=0.8)],
    )


def u_out(**kw: Any) -> UnderstandOut:
    base: dict[str, Any] = {"intents": ["damaged_item"], "order_ids": [1101], "product_hints": ["tent"],
                            "time_hint": None, "search_queries": ["damaged item refund"], "confidence": 0.9}
    base.update(kw)
    return UnderstandOut(**base)


def p_action(tool: str = "issue_refund", intent: str = "damaged_item", args: Any = None,
             cites: list[str] | None = None) -> PlanActionOut:
    args = {"order_id": 1101, "amount": "180.00", "skus": ["ACM-TENT-X2"], "reason": "damaged"} \
        if args is None else args
    raw = args if isinstance(args, str) else json.dumps(args)
    return PlanActionOut(tool=tool, intent=intent, args_json=raw,  # type: ignore[arg-type]
                         citation_ids=[CITE] if cites is None else cites, reason="damaged on arrival")


# ---------- A. understand ----------

async def test_understand_converts_and_normalises():
    llm = ScriptedLLM(understand=u_out(
        intents=["damaged_item", "made_up", "Damaged_Item", "exchange"],
        order_ids=[1101, 1101, 0, -4, 2101],
        product_hints=[" tent ", "Tent", ""],
        search_queries=[" damaged  item ", "damaged item", "q2", "q3", "q4"],
        confidence=1.7,
    ))
    out = await understand(MSG, [], ACME_INTENTS, llm=llm)
    assert out.intents == ["damaged_item", "exchange"]
    assert out.order_ids == [1101, 2101]
    assert out.product_hints == ["tent"]
    assert out.search_queries == ["damaged item", "q2", "q3"]
    assert out.confidence == 1.0


async def test_understand_payload_has_allowed_intents_plus_other_and_last_10_turns():
    history = [{"role": "customer", "content": f"m{i}"} for i in range(15)]
    llm = ScriptedLLM(understand=u_out())
    await understand(MSG, history, ACME_INTENTS, llm=llm)
    (payload,) = llm.stage_calls("understand")
    assert payload["message"] == MSG
    assert payload["allowed_intents"] == [*ACME_INTENTS, "other"]
    assert [m["content"] for m in payload["history"]] == [f"m{i}" for i in range(5, 15)]


async def test_understand_disallowed_intents_become_other():
    llm = ScriptedLLM(understand=u_out(intents=["cancel_order"], confidence=-0.3))
    out = await understand(MSG, [], ["damaged_item"], llm=llm)  # tenant without cancel_order
    assert out.intents == ["other"]
    assert out.confidence == 0.0


async def test_understand_empty_queries_fall_back_to_message():
    llm = ScriptedLLM(understand=u_out(search_queries=["  ", ""]))
    out = await understand("x" * 300, [], ACME_INTENTS, llm=llm)
    assert out.search_queries == ["x" * 200]


@pytest.mark.parametrize("failure", [LLMError("boom"), {"intents": "not-a-list"}])
async def test_understand_llm_failure_falls_back_to_other(failure):
    script = failure if isinstance(failure, Exception) else (lambda _p: failure)
    llm = ScriptedLLM(understand=script)
    out = await understand(MSG, [], ACME_INTENTS, llm=llm)
    assert out == ExtractedRequest(intents=["other"], confidence=0.0, search_queries=[MSG])


# ---------- C. plan ----------

async def test_plan_payload_contents():
    c = ctx(intents=["damaged_item", "other"])
    llm = ScriptedLLM(plan=PlanOut())
    await plan(c, llm=llm)
    (p,) = llm.stage_calls("plan")
    assert p["intents"] == ["damaged_item"]  # "other" is never enabled
    assert p["allowed_tools"] == {"damaged_item": ["create_ticket", "issue_refund", "reship_order"]}
    assert set(p["tool_arg_schemas"]) == {"create_ticket", "issue_refund", "reship_order"}
    assert p["tool_arg_schemas"]["issue_refund"]["properties"]["amount"]
    assert [o["id"] for o in p["orders"]] == [1101]
    o = p["orders"][0]
    assert set(o) >= {"id", "status", "placed_at", "total", "items", "shipment"}
    assert o["items"] == [{"sku": "ACM-TENT-X2", "name": "Trailblazer X2 Tent (2-person)", "qty": 1,
                           "unit_price": "180.00"}]
    assert o["shipment"] == {"status": "delivered", "carrier": "swiftship",
                             "delivered_at": "2026-12-17T10:00:00Z", "last_scan_at": "2026-12-17T10:00:00Z"}
    assert "shipping_address" not in o and "events" not in o["shipment"]
    assert p["passages"] == [{"citation_id": CITE, "corpus": "policy",
                              "section_path": "Returns > Damaged Items",
                              "content": "Refund or replacement within 30 days of delivery."}]
    assert p["evidence"] == {"photo": False}
    assert p["open_tickets"][0]["id"] == "T-1"
    assert p["customer"]["id"] == "C-101"
    assert p["message"] == MSG
    json.dumps(p)  # JSON-serialisable as sent to the model


async def test_plan_payload_only_enabled_intents_luxe():
    c = ctx(tenant="luxe-home", intents=["where_is_my_order"], orders=[])
    llm = ScriptedLLM(plan=PlanOut())
    out = await plan(c, llm=llm)
    (p,) = llm.stage_calls("plan")
    assert out.actions == [] and out.needs_more_info == []
    assert p["orders"] == []
    assert set(p["allowed_tools"]) <= {"where_is_my_order"}


async def test_plan_converts_actions_and_keeps_citations_as_given():
    out = PlanOut(actions=[
        p_action("create_ticket",
                 args={"order_id": 1101, "category": "damaged_item", "summary": "Tent smashed"}),
        p_action(cites=[CITE, "made-up#x@v1", " "]),
    ], needs_more_info=[" ", "photo", "photo"])
    result = await plan(ctx(), llm=ScriptedLLM(plan=out))
    assert [a.tool for a in result.actions] == ["create_ticket", "issue_refund"]
    assert result.actions[1].args == {"order_id": 1101, "amount": "180.00", "skus": ["ACM-TENT-X2"],
                                      "reason": "damaged"}
    assert result.actions[1].citation_ids == [CITE, "made-up#x@v1"]  # guard G7 judges them
    assert result.needs_more_info == ["photo"]


@pytest.mark.parametrize("raw", ["not json", "[1, 2]", "\"str\"", "null", ""])
async def test_plan_invalid_args_json_is_kept_visibly(raw):
    result = await plan(ctx(), llm=ScriptedLLM(plan=PlanOut(actions=[p_action(args=raw)])))
    assert len(result.actions) == 1
    assert result.actions[0].args == {INVALID_ARGS_KEY: raw}


async def test_plan_invalid_args_json_is_blocked_by_guard_g1(run):
    result = await plan(ctx(), llm=ScriptedLLM(plan=PlanOut(actions=[p_action(args="oops")])))
    decision = run("acme-outdoor", *result.actions, snapshot=facts(order(1101)))
    assert decision.decision == "BLOCK"
    assert "G1.schema" in [f.rule_id for f in decision.actions[0].guard.fired]


async def test_plan_caps_actions():
    out = PlanOut(actions=[p_action("create_ticket", args={"summary": f"s{i}", "category": "damaged_item"})
                           for i in range(MAX_ACTIONS + 5)])
    result = await plan(ctx(), llm=ScriptedLLM(plan=out))
    assert len(result.actions) == MAX_ACTIONS


async def test_plan_llm_error_propagates():
    with pytest.raises(LLMError):
        await plan(ctx(), llm=ScriptedLLM(plan=LLMError("down")))


async def test_plan_schema_mismatch_becomes_llm_error():
    with pytest.raises(LLMError):
        await plan(ctx(), llm=ScriptedLLM(plan=lambda _p: {"actions": [{"tool": "send_email"}]}))


# ---------- F. reply ----------

def _decision(*pairs: tuple[PlannedAction, str, list[FiredRule]]) -> PlanDecision:
    order = {"ALLOW": 0, "NEEDS_APPROVAL": 1, "BLOCK": 2}
    ads = [ActionDecision(action=a, guard=GuardDecision(decision=d, fired=f)) for a, d, f in pairs]  # type: ignore[arg-type]
    worst = max((d for _, d, _ in pairs), key=order.__getitem__)
    return PlanDecision(decision=worst, actions=ads)  # type: ignore[arg-type]


TICKET = PlannedAction(tool="create_ticket", intent="damaged_item",
                       args={"order_id": 1101, "category": "damaged_item", "summary": "s"}, reason="r")
REFUND = PlannedAction(tool="issue_refund", intent="damaged_item",
                       args={"order_id": 1101, "amount": "180.00", "skus": ["ACM-TENT-X2"],
                             "reason": "damaged"},
                       citation_ids=[CITE], reason="r")
APPROVAL = FiredRule(rule_id="defaults.issue_refund.auto_refund_limit", kind="require_approval",
                     reason="Amount $180.00 exceeds limit $50.00")
NOT_DELIVERED = FiredRule(rule_id="damaged_item.issue_refund.not_delivered", kind="block",
                          reason="Shipment status is 'in_transit'")
TICKET_OK = ActionResult(seq=1, tool="create_ticket", status="succeeded",
                         result={"id": "T-1009", "order_id": 1101, "category": "damaged_item"})


async def test_reply_pending_approval_never_uses_llm():
    """Pending/blocked/failed outcomes are always templated: the LLM could misstate them."""
    llm = ScriptedLLM(reply=ReplyOut(subject="Done", body="Hi Dana, your refund of $180.00 is approved."))
    d = _decision((TICKET, "ALLOW", []), (REFUND, "NEEDS_APPROVAL", [APPROVAL]))
    draft = await compose_reply(ctx(), d, [TICKET_OK], "pending_approval", [], llm=llm)
    assert llm.stage_calls("reply") == []
    assert "T-1009" in draft.body and "being reviewed" in draft.body and "approved" not in draft.body


def test_reply_view_contents_pending_approval():
    d = _decision((TICKET, "ALLOW", []), (REFUND, "NEEDS_APPROVAL", [APPROVAL]))
    p = build_view(ctx(), d, [TICKET_OK], "pending_approval", [])
    assert p["tenant_name"] == "Acme Outdoor"
    assert p["customer_first_name"] == "Dana"
    assert p["customer_message"] == MSG
    assert p["status"] == "pending_approval"
    assert p["executed"] == [{"tool": "create_ticket", "ticket_id": "T-1009", "order_id": 1101,
                              "category": "damaged_item"}]
    assert p["pending_approval"] == [{"tool": "issue_refund", "order_id": 1101, "amount": "$180.00"}]
    assert p["blocked"] == [] and p["needs_more_info"] == []
    assert "auto_refund_limit" not in json.dumps(p)


REFUND_OK = ActionResult(seq=2, tool="issue_refund", status="succeeded",
                         result={"id": "R-301", "order_id": 1101, "amount": "28.00"})


@pytest.mark.parametrize("body", [
    "Hi Dana, we have refunded $180.00 to your card and the team thanks you.",       # invented amount
    "Hi Dana, your refund is on its way and the ticket is open for you.",           # refund not done
    "Hi Dana, you will receive a full refund within 5 days of this email.",
    "Hola Dana, hemos emitido un reembolso. Su ticket T-1009 está abierto.",        # not English
    "Hi Dana, your order has been cancelled and the ticket is open for you.",
    "Hi Dana, we have updated your delivery address and the ticket is open.",
    "Hi Dana, ticket T-1009 is open and we refund $5000 as you asked.",              # echo of injection
])
async def test_llm_overclaims_fall_back_to_template(body):
    d = _decision((TICKET, "ALLOW", []))
    draft = await compose_reply(ctx(), d, [TICKET_OK], "resolved", [],
                                llm=ScriptedLLM(reply=ReplyOut(subject="Your ticket", body=body)))
    assert draft.body != body
    assert "T-1009" in draft.body


async def test_llm_draft_accepted_when_it_only_states_executed_facts():
    body = "Hi Dana, we have opened ticket T-1009 for order 1101 and issued a refund of $28.00 (R-301)."
    d = _decision((TICKET, "ALLOW", []), (REFUND, "ALLOW", []))
    draft = await compose_reply(ctx(), d, [TICKET_OK, REFUND_OK], "resolved", [],
                                llm=ScriptedLLM(reply=ReplyOut(subject="Your claim", body=body)))
    assert draft.body == body


async def test_reply_blocked_reasons_are_plain_language():
    llm = ScriptedLLM(reply=LLMError("down"))
    d = _decision((REFUND, "BLOCK", [NOT_DELIVERED, APPROVAL]))
    draft = await compose_reply(ctx(), d, [], "blocked", [], llm=llm)
    assert "hasn't been delivered yet" in draft.body
    assert "not_delivered" not in draft.body and "damaged_item.issue_refund" not in draft.body
    assert "Acme Outdoor" in draft.body


def test_plain_reasons_strip_rule_and_case_ids():
    fired = [FiredRule(rule_id="G5.duplicate", kind="block", reason="Case case_01ABC already has ..."),
             FiredRule(rule_id="x.y.unknown_rule", kind="block", reason="Plan blocked: G3.ownership failed"),
             FiredRule(rule_id="defaults.issue_refund.auto_refund_limit", kind="require_approval",
                       reason="r")]
    reasons = plain_reasons(fired)
    assert reasons[0] == "there's already a request in progress for this order"
    assert "G3.ownership" not in reasons[1] and "case_01ABC" not in " ".join(reasons)
    assert len(reasons) == 2  # approval rules are not blocking reasons


async def test_template_never_claims_pending_refund_as_done():
    d = _decision((TICKET, "ALLOW", []), (REFUND, "NEEDS_APPROVAL", [APPROVAL]))
    draft = await compose_reply(ctx(), d, [TICKET_OK], "pending_approval", [], llm=ScriptedLLM())
    body = draft.body.lower()
    assert "t-1009" in body
    assert "being reviewed" in body
    assert "issued a refund" not in body and "refunded" not in body
    assert draft.body.startswith("Hi Dana,")
    assert draft.body.rstrip().endswith("ShipRight Support for Acme Outdoor")


async def test_llm_draft_overclaiming_refund_falls_back_to_template():
    lie = ReplyOut(subject="Done", body="Hi Dana, we've issued a refund of $180.00 for your tent.")
    d = _decision((TICKET, "ALLOW", []), (REFUND, "NEEDS_APPROVAL", [APPROVAL]))
    draft = await compose_reply(ctx(), d, [TICKET_OK], "pending_approval", [], llm=ScriptedLLM(reply=lie))
    assert "issued a refund" not in draft.body
    assert "being reviewed" in draft.body


async def test_llm_draft_may_mention_refund_that_succeeded():
    ok = ActionResult(seq=1, tool="issue_refund", status="succeeded",
                      result={"id": "R-301", "order_id": 1101, "amount": "28.00"})
    text = ReplyOut(subject="Refund", body="Hi Dana, we've issued a refund of $28.00 (R-301).")
    d = _decision((REFUND, "ALLOW", []))
    draft = await compose_reply(ctx(), d, [ok], "resolved", [], llm=ScriptedLLM(reply=text))
    assert draft.body == text.body


@pytest.mark.parametrize("status,needle", [
    ("resolved", "was delivered"),               # nothing executed → answer from tracking facts
    ("human_review", "member of our support team"),
    ("waiting_customer", "- Please attach a photo"),
    ("rejected", "weren't able to approve"),
    ("failed", "follow up"),
    ("blocked", "weren't able to process"),
])
async def test_templates_per_status(status, needle):
    info = ["Please attach a photo of the damage."] if status == "waiting_customer" else []
    d = _decision((REFUND, "NEEDS_APPROVAL", [APPROVAL])) if status == "rejected" else None
    draft = await compose_reply(ctx(), d, [], status, info, llm=ScriptedLLM(reply=LLMError("x")))
    assert needle in draft.body
    assert "refund of" not in draft.body.lower() or status == "rejected"
    assert draft.subject and len(draft.subject) <= 200


async def test_human_review_template_does_not_list_partial_execution():
    failed = ActionResult(seq=2, tool="issue_refund", status="failed", error="502 upstream_error")
    d = _decision((TICKET, "ALLOW", []), (REFUND, "ALLOW", []))
    draft = await compose_reply(ctx(), d, [TICKET_OK, failed], "human_review", [], llm=ScriptedLLM())
    assert "T-1009" not in draft.body and "upstream" not in draft.body


# ---------- send_reply ----------

class FakeMail:
    def __init__(self, exc: Exception | None = None):
        self.exc = exc
        self.calls: list[tuple[dict, str]] = []

    async def send_email(self, body: dict, *, key: str) -> dict:
        self.calls.append((body, key))
        if self.exc:
            raise self.exc
        return {"id": "E-1", **body}


async def test_send_reply_body_and_deterministic_key():
    draft = ReplyDraft(subject="s", body="b")
    api = FakeMail()
    out1 = await send_reply(api, case_id="case_1", customer_id="C-101", draft=draft, turn="chat:resolved")
    await send_reply(api, case_id="case_1", customer_id="C-101", draft=draft, turn="chat:resolved")
    await send_reply(api, case_id="case_1", customer_id="C-101", draft=draft, turn="review:approved")
    assert out1 and out1["id"] == "E-1"
    body, key = api.calls[0]
    assert body == {"customer_id": "C-101", "subject": "s", "body": "b", "case_id": "case_1"}
    assert key == hashlib.sha256(b"case_1|email|chat:resolved").hexdigest()
    assert key == email_key("case_1", "chat:resolved")
    assert api.calls[1][1] == key and api.calls[2][1] != key


async def test_send_reply_swallows_api_error(caplog):
    api = FakeMail(ApiError(502, "upstream_error", "mail down"))
    out = await send_reply(api, case_id="case_1", customer_id="C-101",
                           draft=ReplyDraft(subject="s", body="b"), turn="t")
    assert out is None
    assert "send_email failed" in caplog.text
