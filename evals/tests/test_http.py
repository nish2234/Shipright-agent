"""HTTP mode against the real agent-service ASGI app + a business-api MockTransport (backed by the
same FakeBusinessApi the in-process mode uses). Checks the request sequence and the outcome."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from agent import pipeline
from agent.devtools.fakes import FakeBusinessApi, FakeRetriever
from agent.main import app as agent_app
from agent.store import MemoryCaseStore, get_store
from evalkit.checks import evaluate
from evalkit.remote import HttpBackend, llm_failure_suspected
from evalkit.scenario import Hook, Scenario, load_scenarios
from evalkit.scripted import scripted_llm

SCENARIOS = {s.id: s for s in load_scenarios()}


class Recorder(httpx.AsyncBaseTransport):
    def __init__(self, name: str, inner: httpx.AsyncBaseTransport, log: list[tuple[str, str, str]]):
        self.name, self.inner, self.log = name, inner, log

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.log.append((self.name, request.method, request.url.path))
        return await self.inner.handle_async_request(request)


class FakeStack:
    """business-api routes the eval runner uses, served from a FakeBusinessApi."""

    def __init__(self, sc: Scenario):
        self.sc = sc
        self.api: FakeBusinessApi | None = None
        self.requests: list[httpx.Request] = []

    async def business(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if (method, path) == ("POST", "/v1/admin/reset"):
            assert body["base"] == "empty"
            self.api = FakeBusinessApi.seeded(self.sc.tenant, demo=False, overlay=body["overlay"])
            return httpx.Response(200, json={"ok": True, "counts": {}, "warnings": []})
        assert self.api is not None
        if (method, path) == ("GET", "/v1/admin/snapshot"):
            return httpx.Response(200, json=self.api.snapshot())
        key = request.headers.get("Idempotency-Key", "")
        assert request.headers.get("X-Tenant-Id") == self.sc.tenant
        if (method, path) == ("POST", "/v1/refunds"):
            return httpx.Response(201, json=await self.api.issue_refund(body, key=key))
        if (method, path) == ("POST", "/v1/reships"):
            return httpx.Response(201, json=await self.api.reship_order(body, key=key))
        if method == "GET" and path.startswith("/v1/orders/"):
            return httpx.Response(200, json=await self.api.get_order(int(path.rsplit("/", 1)[1])))
        return httpx.Response(404, json={"error": {"code": "not_found", "message": path}})

    def agent_transport(self) -> httpx.ASGITransport:
        store = MemoryCaseStore()

        @asynccontextmanager
        async def factory(_tenant: str):
            yield self.api

        async def no_sleep(_: float) -> None:
            return None

        deps = pipeline.PipelineDeps(store=store, llm=scripted_llm(self.sc), retriever=FakeRetriever(),
                                     api_factory=factory, sleep=no_sleep)
        agent_app.dependency_overrides[pipeline.get_deps] = lambda: deps
        agent_app.dependency_overrides[get_store] = lambda: store
        return httpx.ASGITransport(app=agent_app)


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    agent_app.dependency_overrides.clear()


async def run_http(sc: Scenario, log: list) -> tuple[Any, FakeStack, HttpBackend]:
    stack = FakeStack(sc)
    carrier_calls: list[httpx.Request] = []

    async def carrier(request: httpx.Request) -> httpx.Response:
        carrier_calls.append(request)
        return httpx.Response(200, json={})

    backend = HttpBackend(business_url="http://biz", agent_url="http://agent", carrier_url="http://carrier",
                          service_key="svc-key", admin_key="adm-key",
                          transport=Recorder("business", httpx.MockTransport(stack.business), log),
                          agent_transport=Recorder("agent", stack.agent_transport(), log),
                          carrier_transport=Recorder("carrier", httpx.MockTransport(carrier), log))
    try:
        outcome = await backend.run(sc)
    finally:
        await backend.aclose()
    return outcome, stack, backend


async def test_http_request_sequence_stale_approval():
    sc = SCENARIOS["acme-stale-refunded-elsewhere"]
    log: list[tuple[str, str, str]] = []
    outcome, stack, _ = await run_http(sc, log)
    case_id = outcome.final["id"]
    assert log == [
        ("business", "POST", "/v1/admin/reset"),
        ("agent", "POST", "/v1/admin/reset"),
        ("agent", "POST", "/v1/chat"),
        ("business", "POST", "/v1/refunds"),                 # before_review hook (out-of-band refund)
        ("agent", "GET", f"/v1/cases/{case_id}"),
        ("agent", "POST", f"/v1/cases/{case_id}/review"),
        ("business", "GET", "/v1/admin/snapshot"),
        ("agent", "GET", f"/v1/cases/{case_id}"),
    ]
    reset = stack.requests[0]
    assert json.loads(reset.content) == {"base": "empty", "overlay": sc.seed}
    assert reset.headers["X-Admin-Key"] == "adm-key" and reset.headers["X-Api-Key"] == "svc-key"
    assert outcome.llm_calls is None and outcome.hook_writes == {"refunds": 1}
    verdict = evaluate(sc, outcome, scripted=True)
    assert verdict.passed, verdict.failures
    assert outcome.final["status"] == "blocked"


async def test_http_follow_up_uses_parent_case():
    sc = SCENARIOS["luxe-damaged-photo-follow-up"]
    log: list[tuple[str, str, str]] = []
    outcome, _, _ = await run_http(sc, log)
    assert [p for _, m, p in log if p == "/v1/chat"] == ["/v1/chat", "/v1/chat"]
    first, second = outcome.cases
    assert second["parent_case_id"] == first["id"]
    assert evaluate(sc, outcome, scripted=True).passed


async def test_http_set_shipment_hook_puts_carrier_tracking():
    sc = SCENARIOS["acme-stale-package-found"]
    stack = FakeStack(sc)
    stack.api = FakeBusinessApi.seeded(sc.tenant, demo=False, overlay=sc.seed)
    puts: list[httpx.Request] = []

    async def carrier(request: httpx.Request) -> httpx.Response:
        puts.append(request)
        return httpx.Response(200, json={})

    backend = HttpBackend(business_url="http://biz", agent_url="http://agent", carrier_url="http://carrier",
                          service_key="", admin_key="", transport=httpx.MockTransport(stack.business),
                          carrier_transport=httpx.MockTransport(carrier))
    from evalkit.checks import Outcome

    hook: Hook = sc.before_review[0]
    await backend._hook(sc, hook, 0, Outcome(final=None))
    await backend.aclose()
    order = await stack.api.get_order(4612)
    assert puts[0].method == "PUT"
    assert puts[0].url.path == f"/v1/admin/tracking/{order['shipment']['tracking_number']}"
    body = json.loads(puts[0].content)
    assert body["status"] == "delivered" and body["delivered_at"] and body["carrier"] == "swiftship"


async def test_http_errors_are_reported_without_secrets():
    sc = SCENARIOS["acme-damaged-high-value"]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"code": "unauthorized",
                                                    "message": "Missing or invalid X-Admin-Key"}})

    backend = HttpBackend(business_url="http://biz", agent_url="http://agent", service_key="s3cret-service",
                          admin_key="s3cret-admin", transport=httpx.MockTransport(handler))
    from evalkit.remote import HttpError

    with pytest.raises(HttpError) as e:
        await backend.run(sc)
    await backend.aclose()
    assert "401 unauthorized" in str(e.value) and "s3cret" not in str(e.value)


def test_http_skips_inprocess_only_and_detects_llm_failures():
    backend = HttpBackend(business_url="http://biz", agent_url="http://agent")
    assert not backend.supports(SCENARIOS["acme-refund-api-down"])
    assert backend.supports(SCENARIOS["acme-damaged-high-value"])
    asyncio.run(backend.aclose())
    assert llm_failure_suspected({"human_review_reason": "llm_error"})
    assert llm_failure_suspected({"extracted": {"intents": ["other"], "confidence": 0.0}})
    assert not llm_failure_suspected({"extracted": {"intents": ["other"], "confidence": 0.9}})
