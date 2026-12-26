"""Facts for the guard (docs/RULES.md §5).

Facts always come from business-api / case store / carriers.yaml — never from LLM-provided args.
`FactSnapshot` is a plain, serializable snapshot so the guard itself stays pure and testable.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ..models import Evidence, Plan

ShipmentStatus = Literal[
    "pending", "label_created", "in_transit", "out_for_delivery", "delivered", "exception", "lost"
]


class _Facts(BaseModel):
    model_config = ConfigDict(extra="ignore")  # business-api payloads carry more fields


class ShipmentFacts(_Facts):
    status: ShipmentStatus
    carrier: str
    shipped_at: datetime | None = None
    label_created_at: datetime | None = None
    delivered_at: datetime | None = None
    last_scan_at: datetime | None = None


class OrderItemFacts(_Facts):
    sku: str
    qty: int
    unit_price: Decimal


class RefundFacts(_Facts):
    id: str | None = None
    order_id: int | None = None
    amount: Decimal
    created_at: datetime


class ReshipFacts(_Facts):
    id: str | None = None
    created_at: datetime | None = None


class OrderFacts(_Facts):
    id: int
    customer_id: str
    status: Literal["placed", "cancelled"]
    total: Decimal
    items: list[OrderItemFacts]
    shipment: ShipmentFacts
    refunds: list[RefundFacts] = []
    reships: list[ReshipFacts] = []


class ProductFacts(_Facts):
    sku: str
    final_sale: bool = False
    stock: int = 0


class CustomerFacts(_Facts):
    id: str
    created_at: datetime


class OpenCase(_Facts):
    case_id: str
    order_id: int | None
    tools: list[str]


class FactSnapshot(_Facts):
    now: datetime
    customer: CustomerFacts | None
    customer_refunds: list[RefundFacts] = []
    orders: dict[int, OrderFacts] = {}
    products: dict[str, ProductFacts] = {}
    open_cases: list[OpenCase] = []  # other cases in pending_approval/executing (excl. current/parent)
    evidence: Evidence = Evidence()


# ---------- derived-fact helpers (pure) ----------

def full_days(since: datetime, now: datetime) -> int:
    return int((now - since).total_seconds() // 86_400)


def full_hours(since: datetime, now: datetime) -> int:
    return int((now - since).total_seconds() // 3_600)


def target_skus(order: OrderFacts, skus: list[str] | None) -> list[str]:
    """Skus an action applies to; empty means the whole order."""
    return list(skus) if skus else [i.sku for i in order.items]


def items_value(order: OrderFacts, skus: list[str] | None) -> Decimal:
    if not skus:
        return order.total
    wanted = set(skus)
    return sum((i.unit_price * i.qty for i in order.items if i.sku in wanted), Decimal("0"))


def qty_for(order: OrderFacts, sku: str) -> int:
    return sum(i.qty for i in order.items if i.sku == sku) or 1


def refunds_within(refunds: list[RefundFacts], days: int, now: datetime) -> int:
    return sum(1 for r in refunds if full_days(r.created_at, now) < days)


# ---------- fetching ----------

class FactSource(Protocol):
    """Anything that can answer the reads the guard needs (BusinessApiClient satisfies this)."""

    async def get_customer(self, customer_id: str) -> dict | None: ...
    async def list_customer_refunds(self, customer_id: str, since_days: int) -> list[dict]: ...
    async def get_order(self, order_id: int) -> dict | None: ...
    async def get_shipment(self, order_id: int) -> dict | None: ...
    async def get_product(self, sku: str) -> dict | None: ...


def _order_ids(plan: Plan) -> list[int]:
    ids: list[int] = []
    for a in plan.actions:
        oid = a.args.get("order_id")
        if isinstance(oid, int) and not isinstance(oid, bool) and oid not in ids:
            ids.append(oid)
    return ids


async def fetch_facts(
    api: FactSource,
    *,
    customer_id: str,
    plan: Plan,
    evidence: Evidence,
    refund_lookback_days: int,
    open_cases: list[OpenCase] | None = None,
    now: datetime | None = None,
) -> FactSnapshot:
    """Fetch fresh facts for every order/sku the plan touches. Missing orders are simply absent,
    which makes G3.ownership fail closed."""
    now = now or datetime.now(UTC)
    order_ids = _order_ids(plan)

    customer_raw, refunds_raw, *orders_raw = await asyncio.gather(
        api.get_customer(customer_id),
        api.list_customer_refunds(customer_id, since_days=max(refund_lookback_days, 1)),
        *(api.get_order(oid) for oid in order_ids),
    )
    shipments_raw = await asyncio.gather(
        *(api.get_shipment(o["id"]) if o else _none() for o in orders_raw)
    )

    orders: dict[int, OrderFacts] = {}
    for raw, ship in zip(orders_raw, shipments_raw, strict=True):
        if not raw:
            continue
        data: dict[str, Any] = dict(raw)
        if ship:
            data["shipment"] = ship  # live tracking beats the cached copy on the order
        order = OrderFacts.model_validate(data)
        orders[order.id] = order

    skus: list[str] = []
    for a in plan.actions:
        for s in a.args.get("skus") or []:
            if isinstance(s, str) and s not in skus:
                skus.append(s)
    for order in orders.values():
        for item in order.items:
            if item.sku not in skus:
                skus.append(item.sku)
    products_raw = await asyncio.gather(*(api.get_product(s) for s in skus))
    products = {p["sku"]: ProductFacts.model_validate(p) for p in products_raw if p}

    return FactSnapshot(
        now=now,
        customer=CustomerFacts.model_validate(customer_raw) if customer_raw else None,
        customer_refunds=[RefundFacts.model_validate(r) for r in refunds_raw or []],
        orders=orders,
        products=products,
        open_cases=open_cases or [],
        evidence=evidence,
    )


async def _none() -> None:
    return None
