"""Stage E: execution order, request bodies, idempotency keys, retries, stop-on-failure."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from agent.errors import ApiError
from agent.models import PlannedAction
from agent.stages.execute import SKIPPED_ERROR, execute, idempotency_key
from fakes import FakeBusinessApi, api_error, unavailable

CASE = "case_01TEST"
ADDRESS = {"line1": "1 New St", "line2": None, "city": "Denver", "state": "CO", "postal_code": "80202"}


def act(tool: str, **args: Any) -> PlannedAction:
    return PlannedAction(tool=tool, intent="damaged_item", args=args, reason="t")  # type: ignore[arg-type]


def ticket(order_id: int | None = 1101) -> PlannedAction:
    return act("create_ticket", order_id=order_id, category="damaged_item", summary="Tent arrived crushed")


def refund(order_id: int = 1101, amount: Any = "180", skus: tuple[str, ...] = ("ACM-TENT-X2",)):
    return act("issue_refund", order_id=order_id, amount=amount, skus=list(skus), reason="damaged")


def reship(order_id: int = 1101, skus: tuple[str, ...] = ("ACM-TENT-X2",)) -> PlannedAction:
    return act("reship_order", order_id=order_id, skus=list(skus), reason="damaged")


@pytest.fixture
def api() -> FakeBusinessApi:
    return FakeBusinessApi.demo("acme-outdoor")


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def run(api, sleeps):
    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async def _run(*actions: PlannedAction, customer: str = "C-101", case_id: str = CASE):
        return await execute(case_id, customer, list(enumerate(actions, start=1)), api=api,
                             sleep=fake_sleep)
    return _run


# ---------- idempotency key ----------

def test_key_is_sha256_of_canonical_args():
    args = {"order_id": 1101, "amount": "180.00", "skus": ["A"]}
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"))
    expected = hashlib.sha256(f"{CASE}|issue_refund|{canonical}".encode()).hexdigest()
    assert idempotency_key(CASE, "issue_refund", args) == expected


def test_key_is_deterministic_and_order_insensitive():
    a = idempotency_key(CASE, "issue_refund", {"order_id": 1, "amount": "5.00"})
    b = idempotency_key(CASE, "issue_refund", {"amount": "5.00", "order_id": 1})
    assert a == b and len(a) == 64
    assert a != idempotency_key("case_other", "issue_refund", {"order_id": 1, "amount": "5.00"})
    assert a != idempotency_key(CASE, "reship_order", {"order_id": 1, "amount": "5.00"})
    assert a != idempotency_key(CASE, "issue_refund", {"order_id": 1, "amount": "5.01"})


# ---------- ordering and bodies ----------

async def test_exec_order_ticket_reship_refund_regardless_of_input(api, run):
    results = await run(refund(amount="20.00"), reship(), ticket())
    assert [(r.tool, r.seq) for r in results] == [
        ("create_ticket", 3), ("reship_order", 2), ("issue_refund", 1)]
    assert all(r.status == "succeeded" for r in results)
    assert [c.method for c in api.calls] == ["create_ticket", "reship_order", "issue_refund"]


async def test_same_tool_keeps_seq_order(run):
    results = await run(refund(amount="10.00"), ticket(), refund(amount="5.00"))
    assert [r.seq for r in results] == [2, 1, 3]


async def test_bodies_per_tool(api, run):
    results = await run(ticket(), refund(amount=180), reship())
    t, rs, rf = (api.calls_to(m)[0].args["body"] for m in ("create_ticket", "reship_order", "issue_refund"))
    assert t == {"customer_id": "C-101", "order_id": 1101, "category": "damaged_item",
                 "summary": "Tent arrived crushed", "priority": "normal", "case_id": CASE}
    assert rs == {"order_id": 1101, "skus": ["ACM-TENT-X2"], "reason": "damaged", "case_id": CASE}
    assert rf == {"order_id": 1101, "amount": "180.00", "skus": ["ACM-TENT-X2"], "reason": "damaged",
                  "case_id": CASE}
    # result = business-api response JSON
    assert results[0].result["id"].startswith("T-") and results[0].result["case_id"] == CASE
    assert results[1].result["id"].startswith("RS-")
    assert results[2].result == {**results[2].result, "amount": "180.00", "status": "issued"}


async def test_cancel_and_address_bodies():
    api = FakeBusinessApi.demo("acme-outdoor")
    results = await execute(CASE, "C-105", [
        (1, act("update_address", order_id=1105, new_address=ADDRESS)),
        (2, act("cancel_order", order_id=1105, reason="changed mind")),
    ], api=api)
    assert [r.status for r in results] == ["succeeded", "succeeded"]
    addr = api.calls_to("update_address")[0]
    assert addr.args == {"order_id": 1105, "body": {
        "address": {"line1": "1 New St", "city": "Denver", "state": "CO", "postal_code": "80202",
                    "country": "US"}, "case_id": CASE}}
    cancel = api.calls_to("cancel_order")[0]
    assert cancel.args == {"order_id": 1105, "body": {"reason": "changed mind", "case_id": CASE}}
    assert results[1].result["status"] == "cancelled"
    assert results[1].result["refunds"][-1]["reason"] == "cancelled"


async def test_key_uses_frozen_args(api, run):
    action = refund(amount="20")
    await run(action)
    assert api.calls[0].key == idempotency_key(CASE, "issue_refund", action.args)


# ---------- retries ----------

async def test_retry_on_503_then_success_with_same_key(api, run, sleeps):
    api.fail("issue_refund", unavailable(), api_error(429))
    results = await run(refund(amount="20.00"))
    assert results[0].status == "succeeded"
    calls = api.calls_to("issue_refund")
    assert len(calls) == 3 and len({c.key for c in calls}) == 1
    assert sleeps == [0.5, 1.0]


async def test_gives_up_after_three_attempts(api, run, sleeps):
    api.fail("issue_refund", unavailable(), api_error(502), unavailable())
    results = await run(refund(amount="20.00"))
    assert results[0].status == "failed"
    assert results[0].error == "upstream_unavailable: business-api unreachable"
    assert len(api.calls_to("issue_refund")) == 3 and sleeps == [0.5, 1.0]
    assert api.snapshot()["refunds"] == []


async def test_retry_after_lost_response_replays_without_second_effect(api, run):
    api.fail("issue_refund", unavailable(), after_effect=True)
    results = await run(refund(amount="20.00"))
    assert results[0].status == "succeeded"
    assert len(api.snapshot()["refunds"]) == 1 and len(api.replays) == 1
    assert results[0].result["id"] == api.snapshot()["refunds"][0]["id"]


async def test_rerun_of_same_case_replays(api, run):
    first = await run(ticket(), refund(amount="20.00"))
    second = await run(ticket(), refund(amount="20.00"))
    assert [r.result for r in first] == [r.result for r in second]
    snap = api.snapshot()
    assert len(snap["tickets"]) == 1 and len(snap["refunds"]) == 1


async def test_no_retry_on_409(api, run, sleeps):
    results = await run(refund(amount="999.00"))
    assert results[0].status == "failed"
    assert results[0].error.startswith("invalid_state: Refund 999.00 exceeds refundable")
    assert len(api.calls_to("issue_refund")) == 1 and sleeps == []


async def test_no_retry_on_422(api, run, sleeps):
    api.fail("create_ticket", ApiError(422, "validation_error", "Request validation failed"))
    results = await run(ticket())
    assert results[0].error == "validation_error: Request validation failed"
    assert len(api.calls) == 1 and sleeps == []


# ---------- failures ----------

async def test_stop_on_first_failure_skips_rest(api, run):
    results = await run(refund(amount="20.00"), reship(skus=("ACM-NOPE",)), ticket())
    assert [(r.tool, r.status) for r in results] == [
        ("create_ticket", "succeeded"), ("reship_order", "failed"), ("issue_refund", "skipped")]
    assert results[1].error.startswith("invalid_state:")
    assert results[2].error == SKIPPED_ERROR and results[2].result is None
    assert api.calls_to("issue_refund") == []


async def test_404_is_failed_not_found(api, run):
    results = await run(refund(order_id=999_999, amount="5.00", skus=()), ticket())
    assert [r.tool for r in results] == ["create_ticket", "issue_refund"]
    assert results[1].status == "failed" and results[1].error == "not_found"


async def test_injected_404(api, run):
    api.fail("create_ticket", None)
    results = await run(ticket(), refund(amount="5.00"))
    assert results[0].error == "not_found"
    assert results[1].status == "skipped"


async def test_invalid_args_fail_without_calling_api(api, run):
    results = await run(ticket(), act("reship_order", order_id=1101, skus=[], reason="damaged"),
                        refund(amount="5.00"))
    assert [r.status for r in results] == ["succeeded", "failed", "skipped"]
    assert results[1].error.startswith("invalid_args: skus")
    assert [c.method for c in api.calls] == ["create_ticket"]


async def test_unexpected_exception_is_contained(api, run):
    api.fail("create_ticket", RuntimeError("boom"))
    results = await run(ticket(), refund(amount="5.00"))
    assert results[0].status == "failed" and results[0].error == "RuntimeError: boom"
    assert results[1].status == "skipped"


async def test_empty_input():
    assert await execute(CASE, "C-101", [], api=FakeBusinessApi()) == []
