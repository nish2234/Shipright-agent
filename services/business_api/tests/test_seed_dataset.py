"""Seed dataset (pure, no DB): determinism, timeline consistency, demo personas, overlays."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from business_api.schemas import SeedOverlay
from business_api.seed.dataset import SeedError, build_dataset
from business_api.seed.loader import tracking_items
from pydantic import ValidationError

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
SCENARIOS = Path(__file__).resolve().parents[3] / "evals" / "scenarios"


@pytest.fixture(scope="module")
def ds():
    return build_dataset(base="default", now=NOW)


def by_id(rows, key="id"):
    return {r[key]: r for r in rows}


def hours_ago(ts: datetime) -> float:
    return (NOW - ts).total_seconds() / 3600


# ---------- base ----------


def test_deterministic():
    a, b = build_dataset(now=NOW), build_dataset(now=NOW)
    assert a.counts() == b.counts()
    assert [c["name"] for c in a.customers] == [c["name"] for c in b.customers]
    assert [s["tracking_number"] for s in a.shipments] == [s["tracking_number"] for s in b.shipments]


def test_empty_base_is_catalog_only():
    counts = build_dataset(base="empty", now=NOW).counts()
    assert counts["tenants"] == 2 and counts["products"] == 20 and counts["inventory"] == 20
    assert counts["customers"] == counts["orders"] == counts["refunds"] == 0


def test_catalog_from_fixtures(ds):
    products, stock = by_id(ds.products, "sku"), by_id(ds.inventory, "sku")
    assert products["ACM-TENT-X2"]["price"] == Decimal("180.00")
    assert products["LUX-THROW-CSH"]["final_sale"] is True
    assert products["ACM-TENT-X2"]["warranty_text"].startswith("Covers poles")
    assert stock["ACM-TENT-F4"]["stock"] == 0 and stock["LUX-RUG-5X8"]["stock"] == 0
    assert {t["id"]: t["default_carrier"] for t in ds.tenants} == {
        "acme-outdoor": "swiftship",
        "luxe-home": "parcelgo",
    }


def test_volume_and_variety(ds):
    assert 250 <= len(ds.orders) <= 400
    statuses = Counter(s["status"] for s in ds.shipments)
    assert {"delivered", "in_transit", "label_created", "pending"} <= set(statuses)
    assert ds.refunds and ds.reships and ds.tickets


def test_orders_are_internally_consistent(ds):
    items = Counter()
    subtotals: dict[int, Decimal] = {}
    for i in ds.order_items:
        items[i["order_id"]] += 1
        subtotals[i["order_id"]] = subtotals.get(i["order_id"], Decimal("0")) + i["unit_price"] * i["qty"]
    customers = by_id(ds.customers)
    products = by_id(ds.products, "sku")
    for o in ds.orders:
        assert items[o["id"]] >= 1
        assert o["subtotal"] == subtotals[o["id"]]
        assert o["total"] == o["subtotal"] + o["shipping"]
        assert customers[o["customer_id"]]["tenant_id"] == o["tenant_id"]
    for i in ds.order_items:
        assert products[i["sku"]]["tenant_id"] == by_id(ds.orders)[i["order_id"]]["tenant_id"]


def test_every_order_has_one_original_shipment(ds):
    originals = Counter(s["order_id"] for s in ds.shipments if s["reship_id"] is None)
    assert set(originals) == {o["id"] for o in ds.orders}
    assert set(originals.values()) == {1}


def test_shipment_timelines(ds):
    orders = by_id(ds.orders)
    tracking = [s["tracking_number"] for s in ds.shipments if s["tracking_number"]]
    assert len(tracking) == len(set(tracking))
    for s in ds.shipments:
        assert (s["tracking_number"] is None) == (s["status"] == "pending")
        seq = [t for t in (s["label_created_at"], s["shipped_at"], s["last_scan_at"]) if t]
        assert seq == sorted(seq), s["id"]
        assert all(t <= NOW for t in seq)
        if s["status"] == "delivered":
            assert s["delivered_at"] and s["delivered_at"] == s["last_scan_at"] <= NOW
        else:
            assert s["delivered_at"] is None
        if s["reship_id"] is None and s["label_created_at"]:
            assert orders[s["order_id"]]["placed_at"] <= s["label_created_at"], s["id"]


def test_generated_history_respects_customer_age(ds):
    customers = by_id(ds.customers)
    for o in ds.orders:
        if o["customer_id"].startswith(("C-1", "C-2")) and len(o["customer_id"]) == 6:
            assert o["placed_at"] >= customers[o["customer_id"]]["created_at"]


def test_refunds_never_exceed_order_total(ds):
    orders = by_id(ds.orders)
    refunded: dict[int, Decimal] = {}
    for r in ds.refunds:
        refunded[r["order_id"]] = refunded.get(r["order_id"], Decimal("0")) + r["amount"]
        assert r["seeded"] is True and r["customer_id"] == orders[r["order_id"]]["customer_id"]
    assert all(total <= orders[oid]["total"] for oid, total in refunded.items())


def test_tracking_items_cover_all_tracked_shipments(ds):
    items = tracking_items(ds)
    assert len(items) == sum(1 for s in ds.shipments if s["tracking_number"])
    assert {"tracking_number", "carrier", "status", "reference", "events"} <= set(items[0])


# ---------- demo personas (fixed edge cases) ----------


def shipment_of(ds, order_id):
    return next(s for s in ds.shipments if s["order_id"] == order_id and s["reship_id"] is None)


def test_demo_delivery_times(ds):
    assert hours_ago(shipment_of(ds, 1101)["delivered_at"]) == pytest.approx(48)
    assert hours_ago(shipment_of(ds, 1111)["delivered_at"]) == pytest.approx(10)
    assert hours_ago(shipment_of(ds, 1110)["delivered_at"]) / 24 == pytest.approx(45)


def test_demo_in_transit_scans(ds):
    lost, moving = shipment_of(ds, 1103), shipment_of(ds, 1104)
    assert lost["status"] == "in_transit" and hours_ago(lost["last_scan_at"]) == pytest.approx(168)
    assert hours_ago(moving["last_scan_at"]) == pytest.approx(20)
    assert shipment_of(ds, 2106)["carrier"] == "parcelgo"


def test_demo_pre_shipment_orders(ds):
    assert shipment_of(ds, 1105)["status"] == "pending"
    assert shipment_of(ds, 1106)["status"] == "label_created"
    assert shipment_of(ds, 2105)["status"] == "label_created"


def test_demo_cancelled_order_fully_refunded(ds):
    order = by_id(ds.orders)[1113]
    refunds = [r for r in ds.refunds if r["order_id"] == 1113]
    assert order["status"] == "cancelled" and order["cancelled_at"]
    assert [(r["reason"], r["amount"]) for r in refunds] == [("cancelled", order["total"])]


def test_demo_repeat_refunders(ds):
    def within(cid, days):
        return sum(
            1 for r in ds.refunds if r["customer_id"] == cid and NOW - r["created_at"] < timedelta(days)
        )

    assert within("C-107", 90) == 3
    assert within("C-207", 180) == 2


def test_demo_account_ages_and_reship(ds):
    customers = by_id(ds.customers)
    assert (NOW - customers["C-108"]["created_at"]).days == 5
    assert (NOW - customers["C-210"]["created_at"]).days == 10
    assert [r["order_id"] for r in ds.reships if r["order_id"] < 10_000] == [1112]
    assert any(t["customer_id"] == "C-104" and t["status"] == "open" for t in ds.tickets)


def test_demo_customers_listed_with_names(ds):
    assert by_id(ds.customers)["C-101"]["name"] == "Dana Reyes"
    assert by_id(ds.customers)["C-101"]["email"].endswith("@example.com")


# ---------- overlays ----------


def overlay(**kw) -> SeedOverlay:
    return SeedOverlay.model_validate(kw)


CUST = {"id": "C-9001", "tenant_id": "acme-outdoor", "created_days_ago": 700}


def test_eval_scenario_seeds_apply_cleanly():
    files = sorted(SCENARIOS.rglob("*.yaml"))
    assert files
    for f in files:
        seed = yaml.safe_load(f.read_text()).get("seed")
        if seed:
            build_dataset(base="default", overlay=SeedOverlay.model_validate(seed), now=NOW)


def test_overlay_relative_times_and_defaults():
    ds = build_dataset(
        base="empty",
        now=NOW,
        overlay=overlay(
            customers=[CUST],
            orders=[
                {
                    "id": 4412,
                    "customer_id": "C-9001",
                    "items": [{"sku": "ACM-TENT-X2"}],
                    "shipment": {"carrier": "swiftship", "status": "delivered", "delivered_hours_ago": 48},
                }
            ],
            inventory=[{"sku": "ACM-TENT-X2", "stock": 0}],
        ),
    )
    order, ship = ds.orders[0], ds.shipments[0]
    assert order["total"] == Decimal("180.00") and order["shipping"] == Decimal("0.00")
    assert hours_ago(ship["delivered_at"]) == pytest.approx(48)
    assert by_id(ds.inventory, "sku")["ACM-TENT-X2"]["stock"] == 0
    assert ds.customers[0]["name"]  # Faker default


def test_overlay_customer_names_are_stable_per_id():
    a = build_dataset(base="empty", now=NOW, overlay=overlay(customers=[CUST]))
    b = build_dataset(base="default", now=NOW, overlay=overlay(customers=[CUST]))
    assert a.customers[0]["name"] == by_id(b.customers)["C-9001"]["name"]


def test_overlay_refund_synthesizes_history_order():
    ds = build_dataset(
        base="empty",
        now=NOW,
        overlay=overlay(
            customers=[CUST],
            refunds=[{"order_id": 3001, "customer_id": "C-9001", "amount": "20.00", "created_days_ago": 10}],
        ),
    )
    order = by_id(ds.orders)[3001]
    assert order["total"] == Decimal("20.00") and shipment_of(ds, 3001)["status"] == "delivered"
    assert shipment_of(ds, 3001)["delivered_at"] < ds.refunds[0]["created_at"]
    assert (NOW - ds.refunds[0]["created_at"]).days == 10


@pytest.mark.parametrize(
    "bad, message",
    [
        ({"customers": [{"id": "C-101", "tenant_id": "acme-outdoor"}]}, "already exists"),
        ({"customers": [{"id": "C-9", "tenant_id": "nope"}]}, "unknown tenant"),
        (
            {
                "customers": [CUST],
                "orders": [
                    {
                        "id": 1,
                        "customer_id": "C-9001",
                        "items": [{"sku": "LUX-RUG-5X8"}],
                        "shipment": {"status": "pending"},
                    }
                ],
            },
            "not a acme-outdoor product",
        ),
        (
            {
                "orders": [
                    {
                        "id": 1,
                        "customer_id": "C-missing",
                        "items": [{"sku": "ACM-TENT-X2"}],
                        "shipment": {"status": "pending"},
                    }
                ]
            },
            "unknown customer",
        ),
        (
            {
                "orders": [
                    {
                        "id": 1101,
                        "customer_id": "C-101",
                        "items": [{"sku": "ACM-TENT-X2"}],
                        "shipment": {"status": "pending"},
                    }
                ]
            },
            "already exists",
        ),
        ({"refunds": [{"order_id": 1101, "customer_id": "C-101", "amount": "999.00"}]}, "exceeds refundable"),
        ({"refunds": [{"order_id": 1101, "customer_id": "C-102", "amount": "1.00"}]}, "does not belong"),
        ({"reships": [{"order_id": 1101, "skus": ["ACM-LAMP-H"]}]}, "has no items"),
        ({"inventory": [{"sku": "NOPE", "stock": 1}]}, "unknown sku"),
    ],
)
def test_overlay_errors(bad, message):
    with pytest.raises(SeedError, match=message):
        build_dataset(base="default", now=NOW, overlay=overlay(**bad))


def test_overlay_schema_rejects_generated_id_range_and_unknown_fields():
    with pytest.raises(ValidationError):
        overlay(
            orders=[
                {
                    "id": 10_000,
                    "customer_id": "C-1",
                    "items": [{"sku": "X"}],
                    "shipment": {"status": "pending"},
                }
            ]
        )
    with pytest.raises(ValidationError):
        overlay(customers=[{**CUST, "vip": True}])
