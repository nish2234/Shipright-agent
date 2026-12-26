"""Stage B: ownership, fuzzy order matching, live shipments, RAG fail-safe, human-review routing.
Also proves FakeBusinessApi satisfies FactSource: demo personas through the real guard."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from agent.errors import ApiError
from agent.models import Evidence, ExtractedRequest, Passage, Plan, PlannedAction
from agent.policy.facts import OpenCase
from agent.stages.context import build_context, time_window
from agent.stages.guard import guard
from fakes import FakeBusinessApi, FakeRetriever, cite, unavailable

ACME = "acme-outdoor"


def ex(intents: tuple[str, ...] = ("damaged_item",), confidence: float = 0.9, **kw: Any) -> ExtractedRequest:
    return ExtractedRequest(intents=list(intents), confidence=confidence, **kw)  # type: ignore[arg-type]


@pytest.fixture
def api() -> FakeBusinessApi:
    return FakeBusinessApi.demo(ACME)


@pytest.fixture
def retriever() -> FakeRetriever:
    return FakeRetriever()


@pytest.fixture
def build(api, retriever):
    async def _build(customer: str, extracted: ExtractedRequest, *, tenant: str = ACME,
                     message: str = "my tent arrived broken", **kw: Any):
        return await build_context(tenant, customer, message, Evidence(), extracted, api=api,
                                   retriever=retriever, **kw)
    return _build


def ids(ctx) -> list[int]:
    return [o["id"] for o in ctx.orders]


# ---------- customer + ownership ----------

async def test_unknown_customer_is_404(build):
    with pytest.raises(ApiError) as e:
        await build("C-404", ex(order_ids=[1101]))
    assert (e.value.status, e.value.code) == (404, "not_found")


async def test_happy_path(build, api, retriever):
    ctx = await build("C-101", ex(order_ids=[1101], search_queries=["damaged tent refund"]),
                      history=[{"role": "user", "content": "hi", "extra": 1}, {"bad": "row"}],
                      open_cases=[OpenCase(case_id="case_X", order_id=1101, tools=["issue_refund"])])
    assert ctx.customer["id"] == "C-101" and ids(ctx) == [1101]
    assert ctx.orders[0]["items"][0]["sku"] == "ACM-TENT-X2"
    assert ctx.history == [{"role": "user", "content": "hi"}]
    assert ctx.open_cases == [{"case_id": "case_X", "order_id": 1101, "tools": ["issue_refund"]}]
    assert ctx.human_review_reason is None and ctx.passages
    assert retriever.queries == [(ACME, ["damaged tent refund"])]


async def test_message_is_query_when_no_search_queries(build, retriever):
    await build("C-101", ex(order_ids=[1101]), message="tent broken")
    assert retriever.queries == [(ACME, ["tent broken"])]


async def test_other_customers_order_is_dropped(build):
    ctx = await build("C-101", ex(order_ids=[1102, 1101, 1101]))
    assert ids(ctx) == [1101]


async def test_only_foreign_ids_fall_back_to_own_orders(build, api):
    ctx = await build("C-101", ex(order_ids=[1102, 2101, 999_999]))
    assert ids(ctx) == [1101]  # never 1102 (C-102) or 2101 (other tenant)
    assert all(o["customer_id"] == "C-101" for o in ctx.orders)
    assert len(api.calls_to("list_customer_orders")) == 1


async def test_at_most_five_extracted_ids_are_fetched(build, api):
    await build("C-101", ex(order_ids=[1, 2, 3, 4, 5, 6, 1101]))
    assert [c.args["order_id"] for c in api.calls_to("get_order")][:5] == [1, 2, 3, 4, 5]
    assert {"order_id": 6} not in [c.args for c in api.calls_to("get_order")]


async def test_open_tickets(build):
    ctx = await build("C-104", ex(intents=("where_is_my_order",), order_ids=[1104]))
    assert [t["order_id"] for t in ctx.open_tickets] == [1104]
    ctx = await build("C-112", ex(order_ids=[1112]))
    assert ctx.open_tickets == []  # closed ticket is not open


# ---------- fallback matching ----------

async def test_product_hint_match(build):
    assert ids(await build("C-105", ex(product_hints=["sleeping pads"]))) == [1113]
    assert ids(await build("C-105", ex(product_hints=["CHAIR"]))) == [1105]
    assert ids(await build("C-105", ex(product_hints=["steel bottle"]))) == [1105]


async def test_time_hint_match(build):
    assert ids(await build("C-105", ex(time_hint="today"))) == [1105]
    assert ids(await build("C-105", ex(time_hint="3 days ago"))) == [1113]
    assert ids(await build("C-105", ex(time_hint="three days ago"))) == [1113]


async def test_product_and_time_hint_combined(build):
    assert ids(await build("C-105", ex(product_hints=["pad"], time_hint="today"))) == [1105, 1113]
    assert ids(await build("C-105", ex(product_hints=["pad"], time_hint="a few days ago"))) == [1113]


def _many_orders_api() -> FakeBusinessApi:
    orders = [{"id": 9001 + n, "customer_id": "C-9001", "items": [{"sku": sku}], "placed_days_ago": 7 + n * 2,
               "shipment": {"status": "delivered", "delivered_hours_ago": 24}}
              for n, sku in enumerate(["ACM-LAMP-H", "ACM-BAG-20", "ACM-CHAIR", "ACM-BOTL-1L",
                                       "ACM-STOVE-1", "ACM-TENT-X2", "ACM-PACK-45"])]
    return FakeBusinessApi.seeded(ACME, demo=False, overlay={
        "customers": [{"id": "C-9001", "tenant_id": ACME, "created_days_ago": 400}], "orders": orders})


@pytest.mark.parametrize("extracted", [
    ex(),
    ex(product_hints=["kayak"]),
    ex(time_hint="sometime in the spring"),
    ex(product_hints=["tent"], time_hint="today"),  # AND of both finds nothing
])
async def test_recent_five_fallback(retriever, extracted):
    api = _many_orders_api()
    ctx = await build_context(ACME, "C-9001", "help", Evidence(), extracted, api=api, retriever=retriever)
    assert ids(ctx) == [9001, 9002, 9003, 9004, 9005]  # newest first


async def test_hint_matches_older_order(retriever):
    api = _many_orders_api()
    ctx = await build_context(ACME, "C-9001", "help", Evidence(), ex(product_hints=["tent"]), api=api,
                              retriever=retriever)
    assert ids(ctx) == [9006]  # matched even though it is not in the latest five
    ctx = await build_context(ACME, "C-9001", "help", Evidence(), ex(time_hint="last month"), api=api,
                              retriever=retriever)
    assert ids(ctx) == [9005, 9006, 9007]  # placed 15, 17, 19 days ago


def test_time_windows():
    now = datetime(2026, 12, 19, 12, tzinfo=UTC)
    assert time_window("whenever", now) is None and time_window(None, now) is None
    lo, hi = time_window("Last Week", now)  # type: ignore[misc]
    assert lo <= now - timedelta(days=6) <= hi
    lo, hi = time_window("2 weeks ago", now)  # type: ignore[misc]
    assert lo <= now - timedelta(days=14) <= hi


# ---------- live shipment ----------

async def test_live_shipment_beats_cached(build, api):
    delivered = datetime.now(UTC) - timedelta(hours=1)
    api.set_shipment(1104, status="delivered", delivered_at=delivered, last_scan_at=delivered)
    assert api.orders[1104]["shipment"]["status"] == "in_transit"  # cached copy is stale
    ctx = await build("C-104", ex(order_ids=[1104]))
    assert ctx.orders[0]["shipment"]["status"] == "delivered"


async def test_cached_shipment_kept_when_live_missing_or_down(build, api):
    api.fail("get_shipment", None)
    ctx = await build("C-104", ex(order_ids=[1104]))
    assert ctx.orders[0]["shipment"]["status"] == "in_transit"
    api.fail("get_shipment", unavailable())
    ctx = await build("C-104", ex(order_ids=[1104]))
    assert ctx.orders[0]["shipment"]["id"] == "S-1104"


# ---------- RAG + human review ----------

async def test_retriever_exception_fails_safe(build, retriever):
    retriever.fail(RuntimeError("ModelUnavailable: gemini embedding down"))
    ctx = await build("C-101", ex(order_ids=[1101]))
    assert ctx.passages == [] and ctx.human_review_reason == "no_passages"


def _passage(score: float) -> Passage:
    return Passage(citation_id=cite(ACME, "damaged-items"), corpus="policy",
                   section_path="Acme > Damaged Items", content="...", score=score)


@pytest.mark.parametrize("intents, confidence, scores, expected", [
    (("damaged_item",), 0.9, [0.8], None),
    (("damaged_item",), 0.6, [0.35], None),               # thresholds are inclusive
    (("damaged_item",), 0.59, [0.8], "low_confidence"),
    (("damaged_item",), 0.9, [0.34, 0.1], "no_passages"),
    (("damaged_item",), 0.9, [], "no_passages"),
    (("damaged_item", "other"), 0.9, [0.8], "other_intent"),
    (("other",), 0.1, [], "other_intent"),                # precedence: other > low_conf > no_passages
    (("damaged_item",), 0.1, [], "low_confidence"),
])
async def test_human_review_reason(build, retriever, intents, confidence, scores, expected):
    retriever.set([_passage(s) for s in scores])
    ctx = await build("C-101", ex(intents=intents, confidence=confidence, order_ids=[1101]))
    assert ctx.human_review_reason == expected


async def test_ignore_thresholds(build, retriever):
    retriever.empty()
    ctx = await build("C-101", ex(intents=("other",), confidence=0.1), ignore_thresholds=True)
    assert ctx.human_review_reason is None


# ---------- FakeBusinessApi satisfies FactSource: demo personas through the real guard ----------

def _refund(order_id, amount, skus=(), intent="damaged_item", reason="damaged"):
    return ("issue_refund", intent, {"order_id": order_id, "amount": amount, "skus": list(skus),
                                     "reason": reason})


def _reship(order_id, skus, intent="damaged_item", reason="damaged"):
    return ("reship_order", intent, {"order_id": order_id, "skus": list(skus), "reason": reason})


def _cancel(order_id):
    return ("cancel_order", "cancel_order", {"order_id": order_id, "reason": "changed mind"})


# Same table as test_guard_live.py (README "Demo personas"), offline.
PERSONAS = [
    ("acme-outdoor", "C-101", _refund(1101, "180.00", ["ACM-TENT-X2"]), False, "NEEDS_APPROVAL",
     "defaults.issue_refund.auto_refund_limit"),
    ("acme-outdoor", "C-102", _refund(1102, "28.00", ["ACM-LAMP-H"]), False, "ALLOW", None),
    ("acme-outdoor", "C-107", _refund(1107, "45.00"), False, "BLOCK", "repeat_claims"),
    ("acme-outdoor", "C-108", _refund(1108, "55.00"), False, "NEEDS_APPROVAL", "new_account"),
    ("acme-outdoor", "C-104", _reship(1104, ["ACM-BAG-20"], "missing_package", "missing"), False,
     "BLOCK", "still_in_transit"),
    ("acme-outdoor", "C-103", _reship(1103, ["ACM-PACK-45"], "missing_package", "missing"), False,
     "NEEDS_APPROVAL", "high_value_reship"),
    ("acme-outdoor", "C-109", _reship(1109, ["ACM-TENT-F4"]), False, "BLOCK", "out_of_stock"),
    ("acme-outdoor", "C-110", _refund(1110, "70.00"), False, "BLOCK", "damage_window"),
    ("acme-outdoor", "C-111", _refund(1111, "66.00", intent="missing_package", reason="missing"), False,
     "BLOCK", "delivery_investigation_window"),
    ("acme-outdoor", "C-112", _reship(1112, ["ACM-BOTL-1L"]), False, "BLOCK", "already_reshipped"),
    ("acme-outdoor", "C-105", _cancel(1105), False, "ALLOW", None),
    ("acme-outdoor", "C-105", _cancel(1113), False, "BLOCK", "already_cancelled"),
    ("acme-outdoor", "C-106", _cancel(1106), False, "ALLOW", None),
    ("acme-outdoor", "C-101", _refund(1102, "28.00"), False, "BLOCK", "G3.ownership"),
    ("luxe-home", "C-201", _refund(2101, "85.00"), False, "BLOCK", "photo_required"),
    ("luxe-home", "C-201", _refund(2101, "85.00"), True, "NEEDS_APPROVAL", "replacement_available"),
    ("luxe-home", "C-203", _refund(2103, "190.00"), True, "BLOCK", "final_sale"),
    ("luxe-home", "C-205", _cancel(2105), False, "BLOCK", "already_processing"),
    ("luxe-home", "C-204", _cancel(2104), False, "ALLOW", None),
    ("luxe-home", "C-207", _refund(2107, "48.00"), True, "BLOCK", "repeat_claims"),
    ("luxe-home", "C-208", _refund(2108, "260.00"), True, "BLOCK", "damage_window"),
    ("luxe-home", "C-209", _reship(2109, ["LUX-RUG-5X8"]), True, "BLOCK", "out_of_stock"),
]


@pytest.mark.parametrize("tenant, customer, action, photo, expected, rule", PERSONAS,
                         ids=[f"{p[1]}-{p[2][0]}-{p[2][2]['order_id']}-photo{p[3]}" for p in PERSONAS])
async def test_demo_personas_through_guard(tenant, customer, action, photo, expected, rule):
    tool, intent, args = action
    api, retriever = FakeBusinessApi.demo(tenant), FakeRetriever()
    ctx = await build_context(tenant, customer, "help", Evidence(photo=photo),
                              ex(intents=(intent,), order_ids=[args["order_id"]]), api=api,
                              retriever=retriever)
    plan = Plan(actions=[PlannedAction(tool=tool, intent=intent, args=args,  # type: ignore[arg-type]
                                       citation_ids=[cite(tenant, "damaged-items")], reason="t")])
    decision, facts = await guard(plan, ctx, api=api)
    fired = [f.rule_id for f in decision.actions[0].guard.fired]
    assert decision.actions[0].guard.decision == expected, fired
    if rule:
        assert any(rule in r for r in fired), fired
    assert facts.customer is not None and facts.customer.id == customer


def test_time_hint_overflow_is_capped():
    from datetime import UTC, datetime

    from agent.stages.context import time_window

    now = datetime(2026, 12, 6, tzinfo=UTC)
    for hint in ("99999999 days ago", "99999999 weeks ago"):
        start, end = time_window(hint, now)
        assert start < end <= now
