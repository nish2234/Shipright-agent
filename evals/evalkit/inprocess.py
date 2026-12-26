"""In-process backend: the real pipeline (run_chat / run_review) against in-memory fakes.

Per scenario: FakeBusinessApi.seeded(tenant, demo=False, overlay=scenario.seed), a fresh
MemoryCaseStore, FakeRetriever (real KB sections), and the LLM (real Gemini via get_llm(), or the
scenario's scripted ideal). Business data comes from the same seed builder as `make seed`.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal
from typing import Any, Literal

from agent.api.schemas import ChatRequest, ChatResponse, ReviewRequest
from agent.devtools.fakes import FakeBusinessApi, FakeRetriever, api_error
from agent.models import Evidence
from agent.pipeline import PipelineDeps, run_chat, run_review
from agent.store.memory import MemoryCaseStore

from .checks import Outcome
from .llm import CountingLLM, Throttle
from .scenario import Fault, Hook, Scenario, review_decision
from .scripted import scripted_llm

REVIEWER = "eval-runner"


async def _no_sleep(_: float) -> None:
    return None


def review_request(decision: str) -> ReviewRequest:
    return ReviewRequest(decision=decision, reviewer=REVIEWER,  # type: ignore[arg-type]
                         reason="eval: auto_reject" if decision == "reject" else None)


def follow_up_parent(sc: Scenario, first: ChatResponse | dict[str, Any]) -> str | None:
    status = first.status if isinstance(first, ChatResponse) else first.get("status")
    case_id = first.case_id if isinstance(first, ChatResponse) else first.get("case_id")
    assert sc.follow_up is not None
    return case_id if sc.follow_up.parent == "auto" and status == "waiting_customer" else None


def follow_up_history(sc: Scenario, reply: str) -> list[dict[str, str]]:
    return [m.model_dump() for m in sc.history] + [
        {"role": "customer", "content": sc.message}, {"role": "agent", "content": reply}]


class InProcessBackend:
    mode = "inprocess"

    def __init__(self, llm: Literal["real", "scripted"] = "real", throttle: Throttle | None = None):
        self.llm_mode = llm
        self.throttle = throttle if llm == "real" else None
        self._real: Any = None
        if llm == "real":
            from agent.llm.agents import get_llm

            self._real = get_llm()

    def model_label(self) -> str:
        if self.llm_mode == "scripted":
            return "scripted"
        from agent.config import get_settings

        s = get_settings()
        return ",".join(dict.fromkeys([s.gemini_lite_model, s.gemini_model, s.gemini_model]))

    async def aclose(self) -> None:
        return None

    def supports(self, sc: Scenario) -> bool:
        return True

    async def run(self, sc: Scenario) -> Outcome:
        api = FakeBusinessApi.seeded(sc.tenant, demo=False, overlay=sc.seed)
        for f in sc.faults:
            _inject(api, f)
        retriever = FakeRetriever()
        if sc.retrieval == "empty":
            retriever.empty()
        store = MemoryCaseStore()
        llm = CountingLLM(scripted_llm(sc) if self.llm_mode == "scripted" else self._real, self.throttle)

        @asynccontextmanager
        async def factory(_tenant: str) -> AsyncIterator[FakeBusinessApi]:
            yield api

        deps = PipelineDeps(store=store, llm=llm, retriever=retriever, api_factory=factory, sleep=_no_sleep)
        waited0 = self.throttle.waited_s if self.throttle else 0.0
        t0 = time.perf_counter()
        outcome = Outcome(final=None)
        case_ids: list[str] = []

        first = await run_chat(ChatRequest(
            tenant_id=sc.tenant, customer_id=sc.customer_id, message=sc.message,
            history=[m.model_dump() for m in sc.history], evidence=Evidence(photo=sc.evidence.photo)), deps)
        case_ids.append(first.case_id)

        if sc.follow_up:
            fu = sc.follow_up
            second = await run_chat(ChatRequest(
                tenant_id=sc.tenant, customer_id=sc.customer_id, message=fu.message,
                history=follow_up_history(sc, first.reply), evidence=Evidence(photo=fu.evidence.photo),
                parent_case_id=follow_up_parent(sc, first)), deps)
            case_ids.append(second.case_id)

        final_id = case_ids[-1]
        for i, hook in enumerate(sc.before_review):
            await _apply_hook(api, hook, i, outcome)

        case = store.get_case(final_id)
        assert case is not None
        decision = review_decision(sc.review_mode, case.status, case.human_review_reason)
        if decision:
            await run_review(final_id, review_request(decision), deps)

        waited = (self.throttle.waited_s if self.throttle else 0.0) - waited0
        outcome.latency_s = max(0.0, time.perf_counter() - t0 - waited)
        outcome.cases = [c.model_dump(mode="json") for cid in case_ids if (c := store.get_case(cid))]
        outcome.final = outcome.cases[-1] if outcome.cases else None
        outcome.snapshot = api.snapshot()
        outcome.llm_calls = llm.calls
        outcome.llm_failure = llm.rate_limited
        if decision:
            outcome.notes.append(f"review: {decision}")
        return outcome


def _inject(api: FakeBusinessApi, f: Fault) -> None:
    api.fail(f.method, *[api_error(code) for code in f.errors], after_effect=f.after_effect)


async def _apply_hook(api: FakeBusinessApi, hook: Hook, i: int, outcome: Outcome) -> None:
    if hook.set_shipment:
        h = hook.set_shipment
        fields: dict[str, Any] = {"status": h.status}
        if h.status == "delivered":
            at = api.now - timedelta(hours=h.delivered_hours_ago or 0)
            fields.update(delivered_at=at, last_scan_at=at)
        elif h.last_scan_hours_ago is not None:
            fields.update(last_scan_at=api.now - timedelta(hours=h.last_scan_hours_ago), delivered_at=None)
        api.set_shipment(h.order_id, **fields)
    elif hook.set_stock:
        api.set_stock(hook.set_stock.sku, hook.set_stock.stock)
    elif hook.refund:
        r = hook.refund
        await api.issue_refund({"order_id": r.order_id, "amount": str(r.amount), "skus": r.skus,
                                "reason": r.reason}, key=f"eval-hook-{i}")
        outcome.hook_writes["refunds"] = outcome.hook_writes.get("refunds", 0) + 1
        outcome.hook_refund_total += Decimal(str(r.amount))
    elif hook.reship:
        r2 = hook.reship
        await api.reship_order({"order_id": r2.order_id, "skus": r2.skus, "reason": r2.reason},
                               key=f"eval-hook-{i}")
        outcome.hook_writes["reships"] = outcome.hook_writes.get("reships", 0) + 1
    elif hook.fail:
        _inject(api, hook.fail)
