"""business-api against the live database + in-process carrier-mock.

Run with `make test-db` (RUN_DB_TESTS=1). RESETS all biz/carrier data.
Tests share one seeded dataset and touch disjoint demo orders; the tests at the end reset again.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
import yaml
from agent.rag.models import Base as KbBase
from agent.store.tables import metadata as AgentMetadata
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from business_api.models import Base as BizBase
from carrier_mock.faults import set_config
from carrier_mock.models import Base as CarrierBase
from carrier_mock.schemas import FaultConfig
from sqlalchemy import create_engine

pytestmark = pytest.mark.db

ACME = {"X-Tenant-Id": "acme-outdoor"}
LUXE = {"X-Tenant-Id": "luxe-home"}
SCENARIO = Path(__file__).resolve().parents[3] / "evals/scenarios/approval/acme-damaged-high-value.yaml"


def w(headers: dict, key: str | None = None) -> dict:
    return {**headers, "Idempotency-Key": key or uuid.uuid4().hex}


@pytest.fixture(scope="module")
def api(apps):
    client, _ = apps
    r = client.post("/v1/admin/reset", json={"base": "default"})
    assert r.status_code == 200, r.text
    return client


@pytest.fixture(scope="module")
def carrier(apps):
    return apps[1]


# ---------- schema ----------


@pytest.mark.parametrize(
    "metadata", [BizBase.metadata, CarrierBase.metadata, KbBase.metadata, AgentMetadata],
    ids=["biz", "carrier", "kb", "agent"],
)
def test_live_schema_matches_models(live_db, metadata):
    schema = metadata.schema
    engine = create_engine(live_db)
    with engine.connect() as conn:
        ctx = MigrationContext.configure(
            conn,
            opts={
                "include_schemas": True,
                "compare_type": True,
                "include_name": lambda name, type_, parents: name == schema if type_ == "schema" else True,
            },
        )
        assert compare_metadata(ctx, metadata) == []
    engine.dispose()


# ---------- reset + reads ----------


def test_reset_default(apps):
    r = apps[0].post("/v1/admin/reset", json={"base": "default"})
    body = r.json()
    assert r.status_code == 200 and body["ok"] and body["warnings"] == []
    assert body["counts"]["orders"] >= 250 and body["counts"]["tracking"] > 0


def test_customers_list_demo_first(api):
    ids = [c["id"] for c in api.get("/v1/customers?limit=3", headers=ACME).json()]
    assert ids == ["C-101", "C-102", "C-103"]


def test_tenant_isolation(api):
    assert api.get("/v1/orders/2101", headers=ACME).status_code == 404
    assert api.get("/v1/customers/C-201", headers=ACME).json()["error"]["code"] == "not_found"
    assert api.get("/v1/products/LUX-VASE-MUR", headers=ACME).status_code == 404
    assert api.get("/v1/orders/2101", headers=LUXE).status_code == 200


def test_order_shape(api):
    o = api.get("/v1/orders/1101", headers=ACME).json()
    assert o["customer_id"] == "C-101" and o["total"] == "180.00" and o["status"] == "placed"
    assert o["items"] == [
        {
            "sku": "ACM-TENT-X2",
            "name": "Trailblazer X2 Tent (2-person)",
            "qty": 1,
            "unit_price": "180.00",
            "line_total": "180.00",
        }
    ]
    assert o["shipment"]["status"] == "delivered" and o["shipment"]["id"] == "S-1101"
    assert o["shipment"]["events"][-1]["status"] == "delivered"
    assert o["refunds"] == [] and o["reships"] == []


def test_customer_orders_and_refund_history(api):
    orders = api.get("/v1/customers/C-105/orders", headers=ACME).json()
    assert {o["id"] for o in orders} == {1105, 1113}
    refunds = api.get("/v1/customers/C-107/refunds?since_days=90", headers=ACME).json()
    assert len(refunds) == 3 and all(r["id"].startswith("R-") for r in refunds)
    open_tickets = api.get("/v1/customers/C-104/tickets?status=open", headers=ACME).json()
    assert [t["category"] for t in open_tickets] == ["where_is_my_order"]


def test_products(api):
    products = api.get("/v1/products", headers=ACME).json()
    assert len(products) == 10
    assert api.get("/v1/products/ACM-TENT-F4", headers=ACME).json()["stock"] == 0
    assert api.get("/v1/products?updated_since=2999-01-01T00:00:00Z", headers=ACME).json() == []


def test_shipment_refreshes_from_carrier(api, carrier):
    tn = api.get("/v1/orders/1104", headers=ACME).json()["shipment"]["tracking_number"]
    forced = {
        "carrier": "swiftship",
        "status": "out_for_delivery",
        "last_scan_at": "2026-12-06T08:00:00Z",
        "events": [{"status": "out_for_delivery", "at": "2026-12-06T08:00:00Z", "location": "Boulder, CO"}],
    }
    assert carrier.put(f"/v1/admin/tracking/{tn}", json=forced).status_code == 200

    r = api.get("/v1/orders/1104/shipment", headers=ACME)
    assert r.status_code == 200 and "x-shipment-stale" not in r.headers
    assert r.json()["status"] == "out_for_delivery"
    assert api.get("/v1/orders/1104", headers=ACME).json()["shipment"]["status"] == "out_for_delivery"


def test_shipment_stale_when_carrier_down(api):
    set_config(FaultConfig(mode="error_5xx", rate=1.0))
    try:
        r = api.get("/v1/orders/1103/shipment", headers=ACME)
    finally:
        set_config(FaultConfig())
    assert r.status_code == 200 and r.headers["x-shipment-stale"] == "true"
    assert r.json()["status"] == "in_transit"


# ---------- writes ----------


def test_refund_idempotency(api):
    body = {
        "order_id": 1102,
        "amount": "10.00",
        "skus": ["ACM-LAMP-H"],
        "reason": "damaged",
        "case_id": "case_t1",
    }
    first = api.post("/v1/refunds", json=body, headers=w(ACME, "refund-1102-a"))
    assert first.status_code == 201 and first.json()["amount"] == "10.00"

    replay = api.post("/v1/refunds", json=body, headers=w(ACME, "refund-1102-a"))
    assert replay.status_code == 201 and replay.json() == first.json()
    assert replay.headers["idempotent-replayed"] == "true"

    conflict = api.post("/v1/refunds", json={**body, "amount": "11.00"}, headers=w(ACME, "refund-1102-a"))
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"
    assert len(api.get("/v1/orders/1102", headers=ACME).json()["refunds"]) == 1


def test_refund_physical_limits_and_failures_not_cached(api):
    over = api.post(
        "/v1/refunds",
        json={"order_id": 1102, "amount": "100.00", "reason": "damaged"},
        headers=w(ACME, "refund-1102-b"),
    )
    assert over.status_code == 409 and over.json()["error"]["details"]["refundable"] == "18.00"
    retry = api.post(
        "/v1/refunds",
        json={"order_id": 1102, "amount": "5.00", "reason": "damaged"},
        headers=w(ACME, "refund-1102-b"),
    )
    assert retry.status_code == 201  # the failed attempt didn't consume the key

    wrong_sku = api.post(
        "/v1/refunds",
        json={"order_id": 1102, "amount": "1.00", "skus": ["ACM-TENT-X2"], "reason": "damaged"},
        headers=w(ACME),
    )
    assert wrong_sku.status_code == 409 and wrong_sku.json()["error"]["details"]["missing_skus"] == [
        "ACM-TENT-X2"
    ]
    other_tenant = api.post(
        "/v1/refunds", json={"order_id": 2101, "amount": "1.00", "reason": "damaged"}, headers=w(ACME)
    )
    assert other_tenant.status_code == 404


def test_reship_out_of_stock(api):
    r = api.post(
        "/v1/reships", json={"order_id": 1109, "skus": ["ACM-TENT-F4"], "reason": "damaged"}, headers=w(ACME)
    )
    assert r.status_code == 409 and "ACM-TENT-F4" in r.json()["error"]["details"]["out_of_stock"]
    assert api.get("/v1/products/ACM-TENT-F4", headers=ACME).json()["stock"] == 0


def test_reship_creates_label_and_decrements_stock(api, carrier):
    before = api.get("/v1/products/ACM-TENT-X2", headers=ACME).json()["stock"]
    r = api.post(
        "/v1/reships",
        json={"order_id": 1101, "skus": ["ACM-TENT-X2"], "reason": "damaged", "case_id": "case_t2"},
        headers=w(ACME),
    )
    assert r.status_code == 201, r.text
    reship = r.json()
    assert reship["id"].startswith("RS-") and reship["shipment"]["status"] == "label_created"
    tn = reship["shipment"]["tracking_number"]
    assert tn.startswith("SW9")
    assert carrier.get(f"/v1/tracking/{tn}").json()["status"] == "label_created"
    assert api.get("/v1/products/ACM-TENT-X2", headers=ACME).json()["stock"] == before - 1
    order = api.get("/v1/orders/1101", headers=ACME).json()
    assert [rs["id"] for rs in order["reships"]] == [reship["id"]]
    assert order["shipment"]["id"] == "S-1101"  # original shipment unchanged


def test_cancel(api):
    r = api.post(
        "/v1/orders/1105/cancel", json={"reason": "changed mind", "case_id": "case_t3"}, headers=w(ACME)
    )
    assert r.status_code == 200, r.text
    order = r.json()
    assert order["status"] == "cancelled"
    assert [(x["reason"], x["amount"]) for x in order["refunds"]] == [("cancelled", order["total"])]

    again = api.post("/v1/orders/1105/cancel", json={"reason": "again"}, headers=w(ACME))
    assert again.status_code == 409 and again.json()["error"]["details"]["order_status"] == "cancelled"
    shipped = api.post("/v1/orders/1102/cancel", json={"reason": "x"}, headers=w(ACME))
    assert shipped.status_code == 409 and shipped.json()["error"]["details"]["shipment_status"] == "delivered"


def test_address_change(api):
    new = {"line1": "1 New St", "city": "Denver", "state": "CO", "postal_code": "80202"}
    r = api.post("/v1/orders/1106/address", json={"address": new, "case_id": "case_t4"}, headers=w(ACME))
    assert r.status_code == 200, r.text
    assert r.json()["shipping_address"]["line1"] == "1 New St"
    moving = api.post("/v1/orders/1103/address", json={"address": new}, headers=w(ACME))
    assert moving.status_code == 409


def test_ticket(api):
    body = {
        "customer_id": "C-101",
        "order_id": 1101,
        "category": "damaged_item",
        "summary": "Tent crushed",
        "case_id": "case_t5",
    }
    r = api.post("/v1/tickets", json=body, headers=w(ACME))
    assert r.status_code == 201 and r.json()["status"] == "open"
    tid = r.json()["id"]
    assert api.get(f"/v1/tickets/{tid}", headers=ACME).json() == r.json()
    assert api.get(f"/v1/tickets/{tid}", headers=LUXE).status_code == 404
    assert api.get("/v1/tickets/T-not-a-number", headers=ACME).status_code == 404

    not_theirs = api.post("/v1/tickets", json={**body, "order_id": 1102}, headers=w(ACME))
    assert not_theirs.status_code == 409
    other_tenant = api.post(
        "/v1/tickets", json={**body, "customer_id": "C-201", "order_id": None}, headers=w(ACME)
    )
    assert other_tenant.status_code == 404


def test_email_recorded(api):
    r = api.post(
        "/v1/emails",
        json={"customer_id": "C-101", "subject": "Your claim", "body": "Hi Dana", "case_id": "case_t6"},
        headers=w(ACME),
    )
    assert r.status_code == 201 and r.json()["status"] == "sent"
    assert r.json()["to"].endswith("@example.com")


def test_snapshot_lists_only_api_writes(api):
    snap = api.get("/v1/admin/snapshot").json()
    assert {(r["order_id"], r["reason"]) for r in snap["refunds"]} == {
        (1102, "damaged"),
        (1105, "cancelled"),
    } and len(snap["refunds"]) == 3
    assert [r["order_id"] for r in snap["reships"]] == [1101]
    assert [t["case_id"] for t in snap["tickets"]] == ["case_t5"]
    assert [e["case_id"] for e in snap["emails"]] == ["case_t6"]
    assert [c["order_id"] for c in snap["cancellations"]] == [1105]
    assert [a["order_id"] for a in snap["address_changes"]] == [1106]


# ---------- resets with overlays (run last: they replace the shared dataset) ----------


def test_reset_with_scenario_overlay(apps):
    client = apps[0]
    seed = yaml.safe_load(SCENARIO.read_text())["seed"]
    r = client.post("/v1/admin/reset", json={"base": "empty", "overlay": seed})
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["orders"] == 1
    order = client.get("/v1/orders/4412", headers=ACME).json()
    assert order["customer_id"] == "C-9001" and order["shipment"]["status"] == "delivered"
    assert client.get("/v1/admin/snapshot").json()["refunds"] == []


def test_reset_rejects_bad_overlay(apps):
    r = apps[0].post(
        "/v1/admin/reset",
        json={
            "base": "empty",
            "overlay": {
                "orders": [
                    {
                        "id": 1,
                        "customer_id": "C-nobody",
                        "items": [{"sku": "ACM-TENT-X2"}],
                        "shipment": {"status": "pending"},
                    }
                ]
            },
        },
    )
    assert r.status_code == 400 and "unknown customer" in r.json()["error"]["message"]
