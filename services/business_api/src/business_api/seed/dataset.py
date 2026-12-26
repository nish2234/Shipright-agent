"""Build the full biz dataset in memory (pure: no DB, no network).

    dataset = build_dataset(base="default", overlay=SeedOverlay(...), now=..., seed=42)

- base "empty":   tenants + products + inventory from fixtures/<tenant>/products.yaml
- base "default": empty + generated customers/orders/history + demo personas (fixtures/demo.yaml)
- overlay:        scenario rows with fixed ids, applied last

Rows are plain dicts keyed by column name, ready for bulk insert. Ids for identity columns are
assigned here (deterministic); the loader moves the sequences past them afterwards.
"""

from __future__ import annotations

import random
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from faker import Faker

from ..schemas import (
    OverlayCustomer,
    OverlayOrder,
    OverlayRefund,
    OverlayReship,
    OverlayTicket,
    SeedOverlay,
)
from .timeline import TrackingNumbers, build_timeline, natural_status

FIXTURES_DIR = Path(__file__).parent / "fixtures"
TENANTS = ("acme-outdoor", "luxe-home")

# Mirrors carrier terms (tenants/_shared/carriers.yaml) for realistic generated timelines.
TRANSIT_DAYS = {"swiftship": (3, 7), "parcelgo": (1, 3)}

# Generated (base) id ranges; overlays must stay outside them.
BASE_CUSTOMER_START = {"acme-outdoor": 1000, "luxe-home": 2000}
BASE_ORDER_START = {"acme-outdoor": 10_000, "luxe-home": 20_000}
CUSTOMERS_PER_TENANT = 50
FREE_SHIPPING_OVER = Decimal("50.00")
SHIPPING_FEE = Decimal("6.95")
CENT = Decimal("0.01")

TABLE_ORDER = (
    "tenants", "customers", "products", "inventory", "orders", "order_items", "shipments",
    "refunds", "reships", "tickets",
)


class SeedError(ValueError):
    """Invalid seed/overlay input (mapped to 400 by the admin API)."""


@dataclass
class Dataset:
    now: datetime
    tenants: list[dict[str, Any]] = field(default_factory=list)
    customers: list[dict[str, Any]] = field(default_factory=list)
    products: list[dict[str, Any]] = field(default_factory=list)
    inventory: list[dict[str, Any]] = field(default_factory=list)
    orders: list[dict[str, Any]] = field(default_factory=list)
    order_items: list[dict[str, Any]] = field(default_factory=list)
    shipments: list[dict[str, Any]] = field(default_factory=list)
    refunds: list[dict[str, Any]] = field(default_factory=list)
    reships: list[dict[str, Any]] = field(default_factory=list)
    tickets: list[dict[str, Any]] = field(default_factory=list)

    def tables(self) -> list[tuple[str, list[dict[str, Any]]]]:
        """(table, rows) in foreign-key-safe insert order."""
        return [(name, getattr(self, name)) for name in TABLE_ORDER]

    def counts(self) -> dict[str, int]:
        return {name: len(rows) for name, rows in self.tables()}


def load_tenant_fixture(tenant_id: str) -> dict[str, Any]:
    path = FIXTURES_DIR / tenant_id / "products.yaml"
    data = yaml.safe_load(path.read_text())
    if data.get("tenant_id") != tenant_id:
        raise SeedError(f"{path}: tenant_id mismatch")
    return data


def load_demo_overlay() -> SeedOverlay:
    return SeedOverlay.model_validate(yaml.safe_load((FIXTURES_DIR / "demo.yaml").read_text()))


def money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(CENT)


class _Builder:
    def __init__(self, now: datetime, seed: int):
        self.ds = Dataset(now=now)
        self.now = now
        self.rng = random.Random(seed)
        self.fake = Faker("en_US")
        self.fake.seed_instance(seed)
        self.tracking = TrackingNumbers(random.Random(seed + 1))
        self.ids = {"order_items": 0, "refunds": 0, "reships": 0, "tickets": 0}
        # indexes
        self.tenant_carrier: dict[str, str] = {}
        self.products: dict[str, dict[str, Any]] = {}  # sku -> product row
        self.stock: dict[str, dict[str, Any]] = {}  # sku -> inventory row
        self.customers: dict[str, dict[str, Any]] = {}
        self.generated_customers: set[str] = set()
        self.orders: dict[int, dict[str, Any]] = {}
        self.items_by_order: dict[int, list[dict[str, Any]]] = {}
        self.refunded: dict[int, Decimal] = {}

    def next_id(self, table: str) -> int:
        self.ids[table] += 1
        return self.ids[table]

    def ago(self, days: float = 0, hours: float = 0) -> datetime:
        return self.now - timedelta(days=days, hours=hours)

    # ---------- base: tenants + catalog ----------

    def load_catalog(self) -> None:
        for tenant_id in TENANTS:
            fx = load_tenant_fixture(tenant_id)
            self.tenant_carrier[tenant_id] = fx["default_carrier"]
            self.ds.tenants.append({
                "id": tenant_id, "display_name": fx["display_name"], "default_carrier": fx["default_carrier"],
            })
            for p in fx["products"]:
                row = {
                    "sku": p["sku"], "tenant_id": tenant_id, "name": p["name"], "category": p["category"],
                    "price": money(p["price"]), "final_sale": bool(p.get("final_sale", False)),
                    "fragile": bool(p.get("fragile", False)),
                    "warranty_months": int(p.get("warranty_months", 0)),
                    "warranty_text": p.get("warranty", ""), "care_text": p.get("care", ""),
                    "known_issues": p.get("known_issues", ""), "updated_at": self.now,
                }
                inv = {"sku": p["sku"], "tenant_id": tenant_id, "stock": int(p["stock"]),
                       "updated_at": self.now}
                self.ds.products.append(row)
                self.ds.inventory.append(inv)
                self.products[p["sku"]] = row
                self.stock[p["sku"]] = inv

    # ---------- shared row builders ----------

    def _address(self, fake: Faker) -> dict[str, Any]:
        return {"line1": fake.street_address(), "line2": None, "city": fake.city(),
                "state": fake.state_abbr(include_territories=False,
                                         include_freely_associated_states=False),
                "postal_code": fake.zipcode(),
                "country": "US"}

    def add_customer(self, *, id: str, tenant_id: str, created_at: datetime, fake: Faker,
                     name: str | None = None, email: str | None = None,
                     address: dict[str, Any] | None = None) -> dict[str, Any]:
        if id in self.customers:
            raise SeedError(f"customer {id} already exists")
        if tenant_id not in self.tenant_carrier:
            raise SeedError(f"customer {id}: unknown tenant {tenant_id}")
        name = name or fake.name()
        slug = "".join(ch for ch in name.lower().replace(" ", ".") if ch.isalnum() or ch == ".")
        row = {"id": id, "tenant_id": tenant_id, "name": name,
               "email": email or f"{slug}.{id.lower()}@example.com",
               "default_address": address or self._address(fake), "created_at": created_at}
        self.customers[id] = row
        self.ds.customers.append(row)
        return row

    def add_order(self, *, id: int, customer_id: str, lines: list[tuple[str, int, Decimal | None]],
                  placed_at: datetime, shipment_status: str, status: str = "placed",
                  shipping: Decimal | None = None, carrier: str | None = None,
                  delivered_hours_ago: int | None = None,
                  last_scan_hours_ago: int | None = None) -> dict[str, Any]:
        if id in self.orders:
            raise SeedError(f"order {id} already exists")
        customer = self.customers.get(customer_id)
        if customer is None:
            raise SeedError(f"order {id}: unknown customer {customer_id}")
        tenant_id = customer["tenant_id"]
        carrier = carrier or self.tenant_carrier[tenant_id]

        timeline = build_timeline(
            status=shipment_status, carrier=carrier, now=self.now, tracking=self.tracking, rng=self.rng,
            delivered_hours_ago=delivered_hours_ago, last_scan_hours_ago=last_scan_hours_ago,
            placed_at=placed_at,
        )
        if timeline.earliest_placed_at and placed_at > timeline.earliest_placed_at:
            placed_at = timeline.earliest_placed_at  # keep the timeline consistent
        placed_at = min(placed_at, self.now)
        if placed_at < customer["created_at"] and customer_id in self.generated_customers:
            customer["created_at"] = placed_at - timedelta(days=1)
        # Overlay customers keep their requested age even if an order predates it: rules about
        # account age matter more to scenarios than strict history consistency.

        items = []
        for sku, qty, unit_price in lines:
            product = self.products.get(sku)
            if product is None or product["tenant_id"] != tenant_id:
                raise SeedError(f"order {id}: sku {sku} is not a {tenant_id} product")
            price = money(unit_price) if unit_price is not None else product["price"]
            items.append({"id": self.next_id("order_items"), "order_id": id, "sku": sku,
                          "name": product["name"], "qty": qty, "unit_price": price})
        subtotal = sum((i["unit_price"] * i["qty"] for i in items), Decimal("0.00"))
        if shipping is None:
            shipping = Decimal("0.00") if subtotal >= FREE_SHIPPING_OVER else SHIPPING_FEE
        order = {
            "id": id, "tenant_id": tenant_id, "customer_id": customer_id, "status": status,
            "placed_at": placed_at, "currency": "USD", "subtotal": subtotal, "shipping": money(shipping),
            "total": subtotal + money(shipping), "shipping_address": customer["default_address"],
            "cancelled_at": None,
        }
        self.orders[id] = order
        self.items_by_order[id] = items
        self.ds.orders.append(order)
        self.ds.order_items.extend(items)
        self.ds.shipments.append(self._shipment_row(f"S-{id}", id, None, timeline))

        if status == "cancelled":
            order["cancelled_at"] = min(placed_at + timedelta(hours=1), self.now)
            self.add_refund(order_id=id, amount=order["total"], reason="cancelled",
                            created_at=order["cancelled_at"])
        return order

    def _shipment_row(self, sid: str, order_id: int, reship_id: int | None, t) -> dict[str, Any]:
        return {
            "id": sid, "order_id": order_id, "reship_id": reship_id, "carrier": t.carrier,
            "tracking_number": t.tracking_number, "status": t.status,
            "label_created_at": t.label_created_at, "shipped_at": t.shipped_at,
            "delivered_at": t.delivered_at, "last_scan_at": t.last_scan_at, "events": t.events,
            "refreshed_at": self.now, "created_at": t.label_created_at or self.now,
        }

    def refundable(self, order_id: int) -> Decimal:
        return self.orders[order_id]["total"] - self.refunded.get(order_id, Decimal("0.00"))

    def add_refund(self, *, order_id: int, amount: Decimal, reason: str, created_at: datetime,
                   skus: list[str] | None = None) -> dict[str, Any]:
        order = self.orders[order_id]
        amount = money(amount)
        if amount <= 0 or amount > self.refundable(order_id):
            raise SeedError(f"refund {amount} on order {order_id} exceeds refundable "
                            f"{self.refundable(order_id)}")
        self._check_skus(order_id, skus or [])
        row = {"id": self.next_id("refunds"), "tenant_id": order["tenant_id"], "order_id": order_id,
               "customer_id": order["customer_id"], "amount": amount, "skus": list(skus or []),
               "reason": reason, "status": "issued", "case_id": None, "seeded": True,
               "created_at": created_at}
        self.refunded[order_id] = self.refunded.get(order_id, Decimal("0.00")) + amount
        self.ds.refunds.append(row)
        return row

    def add_reship(self, *, order_id: int, skus: list[str], reason: str,
                   created_at: datetime) -> dict[str, Any]:
        order = self.orders.get(order_id)
        if order is None:
            raise SeedError(f"reship: unknown order {order_id}")
        skus = skus or [i["sku"] for i in self.items_by_order[order_id]]
        self._check_skus(order_id, skus)
        rid = self.next_id("reships")
        age_days = (self.now - created_at).days
        if age_days >= 4:
            t = build_timeline(status="delivered", carrier=self.tenant_carrier[order["tenant_id"]],
                               now=self.now, tracking=self.tracking, rng=self.rng,
                               delivered_hours_ago=max(0, (age_days - 3) * 24))
        else:
            t = build_timeline(status="label_created" if age_days == 0 else "in_transit",
                               carrier=self.tenant_carrier[order["tenant_id"]], now=self.now,
                               tracking=self.tracking, rng=self.rng, last_scan_hours_ago=6)
        sid = f"S-RS{rid}"
        self.ds.shipments.append(self._shipment_row(sid, order_id, rid, t))
        row = {"id": rid, "tenant_id": order["tenant_id"], "order_id": order_id, "skus": skus,
               "reason": reason, "status": "created", "shipment_id": sid, "case_id": None,
               "seeded": True, "created_at": created_at}
        self.ds.reships.append(row)
        return row

    def add_ticket(self, *, customer_id: str, order_id: int | None, category: str, summary: str,
                   priority: str, status: str, created_at: datetime) -> dict[str, Any]:
        customer = self.customers.get(customer_id)
        if customer is None:
            raise SeedError(f"ticket: unknown customer {customer_id}")
        if order_id is not None and self.orders.get(order_id, {}).get("customer_id") != customer_id:
            raise SeedError(f"ticket: order {order_id} does not belong to {customer_id}")
        row = {"id": self.next_id("tickets"), "tenant_id": customer["tenant_id"],
               "customer_id": customer_id, "order_id": order_id, "category": category,
               "summary": summary, "priority": priority, "status": status, "case_id": None,
               "seeded": True, "created_at": created_at}
        self.ds.tickets.append(row)
        return row

    def _check_skus(self, order_id: int, skus: list[str]) -> None:
        in_order = {i["sku"] for i in self.items_by_order[order_id]}
        missing = [s for s in skus if s not in in_order]
        if missing:
            raise SeedError(f"order {order_id} has no items {missing}")

    # ---------- base: generated history ----------

    def generate(self) -> None:
        for tenant_id in TENANTS:
            catalog = [p for p in self.ds.products if p["tenant_id"] == tenant_id]
            carrier = self.tenant_carrier[tenant_id]
            next_order = BASE_ORDER_START[tenant_id]
            for n in range(CUSTOMERS_PER_TENANT):
                cid = f"C-{BASE_CUSTOMER_START[tenant_id] + n}"
                created = self.ago(days=self.rng.randint(20, 900), hours=self.rng.randint(0, 23))
                self.add_customer(id=cid, tenant_id=tenant_id, created_at=created, fake=self.fake)
                self.generated_customers.add(cid)
                for _ in range(self.rng.choice((1, 1, 2, 2, 3, 3, 4, 5))):
                    max_age = min(120, (self.now - created).days)
                    placed = self.ago(days=self._recent_age(max_age), hours=self.rng.randint(0, 23))
                    self._generate_order(next_order, cid, catalog, carrier, placed)
                    next_order += 1

    def _recent_age(self, max_age: int) -> float:
        # skew towards recent orders so plenty are in flight
        return min(max_age, self.rng.expovariate(1 / 25))

    def _generate_order(self, oid: int, cid: str, catalog: list[dict[str, Any]], carrier: str,
                        placed: datetime) -> None:
        picks = self.rng.sample(catalog, k=self.rng.choice((1, 1, 1, 2, 2, 3)))
        lines: list[tuple[str, int, Decimal | None]] = []
        for p in picks:
            qty = self.rng.choice((1, 1, 1, 1, 2))
            discounted = (self.now - placed).days > 30 and self.rng.random() < 0.2
            lines.append((p["sku"], qty, money(p["price"] * Decimal("0.9")) if discounted else None))

        status, times = natural_status(placed_at=placed, now=self.now,
                                       transit_days=TRANSIT_DAYS[carrier], rng=self.rng)
        order_status = "placed"
        roll = self.rng.random()
        if status in ("pending", "label_created") and roll < 0.08:
            order_status, status, times = "cancelled", "pending", {}
        elif status == "delivered" and roll < 0.02:
            status, times = "lost", {"last_scan_hours_ago": self.rng.randint(24 * 6, 24 * 20)}
        elif status == "in_transit" and roll < 0.05:
            status = "exception"
        self.add_order(id=oid, customer_id=cid, lines=lines, placed_at=placed,
                       shipment_status=status, status=order_status, **times)
        if order_status == "cancelled" or status != "delivered":
            return

        delivered_at = self.ds.shipments[-1]["delivered_at"]
        items = self.items_by_order[oid]
        roll = self.rng.random()
        if roll < 0.08:  # historical refund of one item
            item = self.rng.choice(items)
            at = min(delivered_at + timedelta(days=self.rng.randint(1, 5)), self.now)
            self.add_refund(order_id=oid, amount=item["unit_price"] * item["qty"], skus=[item["sku"]],
                            reason=self.rng.choice(("damaged", "missing", "wrong_item")), created_at=at)
        elif roll < 0.11 and self.stock[items[0]["sku"]]["stock"] > 0:  # historical reship
            at = min(delivered_at + timedelta(days=self.rng.randint(1, 3)), self.now)
            self.add_reship(order_id=oid, skus=[items[0]["sku"]], reason="damaged", created_at=at)
        if self.rng.random() < 0.05:
            at = min(delivered_at + timedelta(days=self.rng.randint(0, 4)), self.now)
            self.add_ticket(customer_id=cid, order_id=oid,
                            category=self.rng.choice(("damaged_item", "exchange", "other")),
                            summary=self.fake.sentence(nb_words=8), priority="normal",
                            status="closed", created_at=at)

    # ---------- overlay ----------

    def apply_overlay(self, overlay: SeedOverlay) -> None:
        for c in overlay.customers:
            self._overlay_customer(c)
        for o in overlay.orders:
            self._overlay_order(o)
        for r in overlay.refunds:
            self._overlay_refund(r)
        for rs in overlay.reships:
            self._overlay_reship(rs)
        for t in overlay.tickets:
            self._overlay_ticket(t)
        for inv in overlay.inventory:
            row = self.stock.get(inv.sku)
            if row is None:
                raise SeedError(f"inventory: unknown sku {inv.sku}")
            row["stock"] = inv.stock

    def _overlay_customer(self, c: OverlayCustomer) -> None:
        fake = Faker("en_US")
        fake.seed_instance(zlib.crc32(c.id.encode()))  # stable per id, independent of the base
        self.add_customer(
            id=c.id, tenant_id=c.tenant_id, created_at=self.ago(days=c.created_days_ago), fake=fake,
            name=c.name, email=c.email,
            address=c.default_address.model_dump() if c.default_address else None,
        )

    def _overlay_order(self, o: OverlayOrder) -> None:
        s = o.shipment
        self.add_order(
            id=o.id, customer_id=o.customer_id,
            lines=[(i.sku, i.qty, i.unit_price) for i in o.items],
            placed_at=self.ago(days=o.placed_days_ago), shipment_status=s.status, status=o.status,
            shipping=o.shipping, carrier=s.carrier, delivered_hours_ago=s.delivered_hours_ago,
            last_scan_hours_ago=s.last_scan_hours_ago,
        )

    def _overlay_refund(self, r: OverlayRefund) -> None:
        created = self.ago(days=r.created_days_ago)
        if r.order_id not in self.orders:
            customer = self.customers.get(r.customer_id)
            if customer is None:
                raise SeedError(f"refund: unknown customer {r.customer_id}")
            catalog = sorted((p for p in self.ds.products if p["tenant_id"] == customer["tenant_id"]),
                             key=lambda p: p["price"])
            self.add_order(
                id=r.order_id, customer_id=r.customer_id, lines=[(catalog[0]["sku"], 1, r.amount)],
                placed_at=created - timedelta(days=8), shipment_status="delivered", shipping=Decimal("0"),
                delivered_hours_ago=int((self.now - created).total_seconds() // 3600) + 48,
            )
        elif self.orders[r.order_id]["customer_id"] != r.customer_id:
            raise SeedError(f"refund: order {r.order_id} does not belong to {r.customer_id}")
        self.add_refund(order_id=r.order_id, amount=r.amount, reason=r.reason, created_at=created,
                        skus=r.skus)

    def _overlay_reship(self, rs: OverlayReship) -> None:
        self.add_reship(order_id=rs.order_id, skus=rs.skus, reason=rs.reason,
                        created_at=self.ago(days=rs.created_days_ago))

    def _overlay_ticket(self, t: OverlayTicket) -> None:
        self.add_ticket(customer_id=t.customer_id, order_id=t.order_id, category=t.category,
                        summary=t.summary, priority=t.priority, status=t.status,
                        created_at=self.ago(days=t.created_days_ago))


def build_dataset(*, base: str = "default", overlay: SeedOverlay | None = None,
                  now: datetime, seed: int = 42) -> Dataset:
    if base not in ("default", "empty"):
        raise SeedError(f"unknown base {base!r}")
    b = _Builder(now.replace(microsecond=0), seed)
    b.load_catalog()
    if base == "default":
        b.generate()
        b.apply_overlay(load_demo_overlay())
    if overlay:
        b.apply_overlay(overlay)
    return b.ds
