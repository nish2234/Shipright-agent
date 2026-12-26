"""Fact fetching against a fake business-api (httpx.MockTransport)."""

from __future__ import annotations

import json

import httpx
from agent.clients.business_api import BusinessApiClient
from agent.config import Settings
from agent.models import Evidence, Plan, PlannedAction
from agent.policy.facts import fetch_facts, items_value

from conftest import NOW  # noqa: I001

SHIP_CACHED = {"status": "in_transit", "carrier": "swiftship", "last_scan_at": "2026-12-01T00:00:00Z"}
SHIP_LIVE = {"status": "delivered", "carrier": "swiftship", "delivered_at": "2026-12-04T12:00:00Z",
             "last_scan_at": "2026-12-04T12:00:00Z"}
ORDER = {
    "id": 4412, "customer_id": "C-1", "status": "placed", "total": "212.00", "tenant_id": "acme-outdoor",
    "items": [{"sku": "ACM-TENT-X2", "qty": 1, "unit_price": "180.00", "name": "Tent"},
              {"sku": "ACM-BOTL-1L", "qty": 1, "unit_price": "32.00", "name": "Bottle"}],
    "shipment": SHIP_CACHED, "refunds": [], "reships": [],
}


def _handler(seen: list[httpx.Request]):
    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        path = req.url.path
        routes = {
            "/v1/customers/C-1": {"id": "C-1", "created_at": "2024-01-01T00:00:00Z", "name": "D"},
            "/v1/customers/C-1/refunds": [{"id": "R-1", "order_id": 1, "amount": "10.00",
                                           "created_at": "2026-11-30T00:00:00Z"}],
            "/v1/orders/4412": ORDER,
            "/v1/orders/4412/shipment": SHIP_LIVE,
            "/v1/products/ACM-TENT-X2": {"sku": "ACM-TENT-X2", "final_sale": False, "stock": 24},
            "/v1/products/ACM-BOTL-1L": {"sku": "ACM-BOTL-1L", "final_sale": False, "stock": 0},
        }
        if path in routes:
            return httpx.Response(200, json=routes[path])
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "x", "details": {}}})
    return handle


async def test_fetch_facts_uses_live_shipment_and_skips_unknown_orders():
    seen: list[httpx.Request] = []
    settings = Settings(service_api_key="k", business_api_url="http://biz")
    plan = Plan(actions=[
        PlannedAction(tool="issue_refund", intent="damaged_item", reason="r",
                      args={"order_id": 4412, "amount": "180.00", "skus": ["ACM-TENT-X2"],
                            "reason": "damaged"}),
        PlannedAction(tool="issue_refund", intent="damaged_item", reason="r",
                      args={"order_id": 5555, "amount": "1.00", "reason": "damaged"}),
    ])
    async with BusinessApiClient("acme-outdoor", settings=settings,
                                 transport=httpx.MockTransport(_handler(seen))) as api:
        snap = await fetch_facts(api, customer_id="C-1", plan=plan, evidence=Evidence(photo=True),
                                 refund_lookback_days=90, now=NOW)

    assert set(snap.orders) == {4412}                       # 5555 → 404 → absent → G3 fails closed
    assert snap.orders[4412].shipment.status == "delivered"  # live tracking replaced cached copy
    assert snap.products["ACM-BOTL-1L"].stock == 0          # order items fetched too
    assert len(snap.customer_refunds) == 1 and snap.evidence.photo
    assert items_value(snap.orders[4412], ["ACM-TENT-X2"]) == 180
    assert items_value(snap.orders[4412], []) == 212        # empty skus = whole order

    assert all(r.headers["X-Tenant-Id"] == "acme-outdoor" for r in seen)
    assert all(r.headers["X-Api-Key"] == "k" for r in seen)
    refunds_req = next(r for r in seen if r.url.path.endswith("/refunds"))
    assert refunds_req.url.params["since_days"] == "90"


async def test_client_maps_upstream_errors():
    def boom(_: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"error": {"code": "invalid_state", "message": "shipped",
                                                   "details": {"shipment_status": "in_transit"}}})
    async with BusinessApiClient("acme-outdoor", settings=Settings(business_api_url="http://biz"),
                                 transport=httpx.MockTransport(boom)) as api:
        try:
            await api.cancel_order(1, {"reason": "x"}, key="k1")
        except Exception as e:  # noqa: BLE001
            assert getattr(e, "code", None) == "invalid_state"
            assert json.dumps(getattr(e, "details", {})) == '{"shipment_status": "in_transit"}'
        else:
            raise AssertionError("expected ApiError")


async def test_client_retries_transient_read_once_but_never_writes(monkeypatch):
    monkeypatch.setattr(BusinessApiClient, "READ_RETRY_DELAY_S", 0)
    calls: list[str] = []

    def flaky(req: httpx.Request) -> httpx.Response:
        calls.append(req.method)
        if len(calls) == 1 or req.method == "POST":
            return httpx.Response(503, json={"error": {"code": "unavailable", "message": "busy"}})
        return httpx.Response(200, json={"status": "delivered"})

    async with BusinessApiClient("acme-outdoor", settings=Settings(business_api_url="http://biz"),
                                 transport=httpx.MockTransport(flaky)) as api:
        assert await api.get_shipment(1) == {"status": "delivered"}
        assert calls == ["GET", "GET"]
        try:
            await api.create_ticket({"x": 1}, key="k")
        except Exception as e:  # noqa: BLE001
            assert getattr(e, "status", None) == 502
        else:
            raise AssertionError("expected ApiError")
        assert calls == ["GET", "GET", "POST"]   # writes: one attempt here; stage E owns write retries


async def test_client_does_not_retry_non_transient_read(monkeypatch):
    monkeypatch.setattr(BusinessApiClient, "READ_RETRY_DELAY_S", 0)
    calls: list[str] = []

    def denied(req: httpx.Request) -> httpx.Response:
        calls.append(req.method)
        return httpx.Response(403, json={"error": {"code": "forbidden", "message": "no"}})

    async with BusinessApiClient("acme-outdoor", settings=Settings(business_api_url="http://biz"),
                                 transport=httpx.MockTransport(denied)) as api:
        try:
            await api.get_order(1)
        except Exception as e:  # noqa: BLE001
            assert getattr(e, "code", None) == "forbidden"
        assert calls == ["GET"]
