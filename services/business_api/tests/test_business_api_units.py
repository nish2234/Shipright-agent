"""Pure units (no DB): idempotency hashing, id parsing, carrier client error mapping."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest
from business_api.carrier import CarrierClient, CarrierError
from business_api.dto import parse_id
from business_api.errors import ApiError
from business_api.idempotency import request_hash
from business_api.schemas import RefundCreate


def refund(amount: str = "10.00", **kw) -> RefundCreate:
    return RefundCreate(order_id=1101, amount=Decimal(amount), reason="damaged", **kw)


def test_request_hash_is_canonical():
    a = request_hash("POST", "/v1/refunds", refund())
    assert a == request_hash("POST", "/v1/refunds", RefundCreate.model_validate(
        {"reason": "damaged", "amount": "10.00", "order_id": 1101}))
    assert a != request_hash("POST", "/v1/refunds", refund("10.01"))
    assert a != request_hash("POST", "/v1/reships", refund())
    assert a != request_hash("POST", "/v1/refunds", refund(case_id="case_1"))


@pytest.mark.parametrize("value, expected", [("T-1009", 1009), ("T-1", 1)])
def test_parse_id(value, expected):
    assert parse_id("T-", value, "Ticket") == expected


@pytest.mark.parametrize("value", ["1009", "T-", "T-abc", "R-1", "T-1x"])
def test_parse_id_rejects_as_404(value):
    with pytest.raises(ApiError) as e:
        parse_id("T-", value, "Ticket")
    assert e.value.status == 404


def carrier(handler) -> CarrierClient:
    return CarrierClient(httpx.Client(base_url="http://carrier", transport=httpx.MockTransport(handler)),
                         admin_key="adm")


def test_carrier_tracking_404_is_none():
    assert carrier(lambda r: httpx.Response(404, json={})).get_tracking("SW1") is None


@pytest.mark.parametrize("status, unavailable", [(503, True), (504, True), (502, False), (500, False)])
def test_carrier_http_errors(status, unavailable):
    with pytest.raises(CarrierError) as e:
        carrier(lambda r: httpx.Response(status, json={})).get_tracking("SW1")
    assert e.value.unavailable is unavailable


def test_carrier_transport_errors_are_unavailable():
    def boom(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(CarrierError) as e:
        carrier(boom).get_tracking("SW1")
    assert e.value.unavailable


def test_carrier_admin_calls_send_admin_key():
    seen = {}

    def handler(request: httpx.Request):
        seen[request.url.path] = request.headers.get("x-admin-key")
        return httpx.Response(200, json={"count": 2, "ok": True})

    c = carrier(handler)
    c.reset()
    assert c.bulk_upsert([{}, {}]) == 2
    c.get_tracking("SW1")
    assert seen == {"/v1/admin/reset": "adm", "/v1/admin/tracking/bulk": "adm", "/v1/tracking/SW1": None}
