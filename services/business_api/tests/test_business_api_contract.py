"""Contract tests (no DB): app boots, routes match docs/API.md §2, validation uses the error envelope."""

from business_api.main import app
from fastapi.testclient import TestClient

client = TestClient(app)

EXPECTED_ROUTES = {
    ("GET", "/healthz"),
    ("GET", "/v1/customers"),
    ("GET", "/v1/customers/{customer_id}"),
    ("GET", "/v1/customers/{customer_id}/orders"),
    ("GET", "/v1/customers/{customer_id}/refunds"),
    ("GET", "/v1/customers/{customer_id}/tickets"),
    ("GET", "/v1/orders/{order_id}"),
    ("GET", "/v1/orders/{order_id}/shipment"),
    ("POST", "/v1/orders/{order_id}/cancel"),
    ("POST", "/v1/orders/{order_id}/address"),
    ("GET", "/v1/products"),
    ("GET", "/v1/products/{sku}"),
    ("POST", "/v1/refunds"),
    ("POST", "/v1/reships"),
    ("POST", "/v1/tickets"),
    ("GET", "/v1/tickets/{ticket_id}"),
    ("POST", "/v1/emails"),
    ("POST", "/v1/admin/reset"),
    ("GET", "/v1/admin/snapshot"),
}


def _routes() -> set[tuple[str, str]]:
    spec = client.get("/openapi.json").json()
    return {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}


def test_healthz():
    assert client.get("/healthz").json() == {"status": "ok"}


def test_routes_match_contract():
    assert _routes() == EXPECTED_ROUTES


def test_tenant_header_required():
    r = client.get("/v1/orders/4412")
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_idempotency_key_required_on_writes():
    body = {"order_id": 4412, "amount": "10.00", "reason": "damaged"}
    r = client.post("/v1/refunds", json=body, headers={"X-Tenant-Id": "acme-outdoor"})
    assert r.status_code == 422


def test_body_validation_before_db():
    r = client.post("/v1/refunds", json={"order_id": 1, "amount": "-5", "reason": "damaged"},
                    headers={"X-Tenant-Id": "acme-outdoor", "Idempotency-Key": "k"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


def test_overlay_order_ids_must_avoid_generated_range():
    r = client.post("/v1/admin/reset", json={"base": "empty", "overlay": {"orders": [
        {"id": 10_001, "customer_id": "C-1", "items": [{"sku": "ACM-TENT-X2"}],
         "shipment": {"status": "pending"}}]}})
    assert r.status_code == 422
