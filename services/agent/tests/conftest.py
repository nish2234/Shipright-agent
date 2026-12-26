"""Builders for guard tests: facts snapshots, orders, plans."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from agent.models import Evidence, Plan, PlannedAction
from agent.policy.facts import (
    CustomerFacts,
    FactSnapshot,
    OpenCase,
    OrderFacts,
    OrderItemFacts,
    ProductFacts,
    RefundFacts,
    ReshipFacts,
    ShipmentFacts,
)
from agent.policy.loader import load_carriers, load_policy
from agent.stages.guard import evaluate_plan

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
CUSTOMER = "C-1"
CITE = "acme-outdoor/policy/returns-and-refunds#damaged-items@v1"

PRODUCTS = {
    # acme
    "ACM-TENT-X2": (Decimal("180.00"), False, 24),
    "ACM-TENT-F4": (Decimal("320.00"), False, 0),
    "ACM-BOTL-1L": (Decimal("32.00"), False, 150),
    "ACM-LAMP-H": (Decimal("28.00"), False, 120),
    # luxe
    "LUX-VASE-MUR": (Decimal("85.00"), False, 14),
    "LUX-RUG-5X8": (Decimal("640.00"), False, 0),
    "LUX-THROW-CSH": (Decimal("190.00"), True, 5),
    "LUX-CUSH-VLV": (Decimal("22.00"), False, 60),
}


def ago(*, days: float = 0, hours: float = 0) -> datetime:
    return NOW - timedelta(days=days, hours=hours)


def order(
    oid: int = 4412,
    skus: tuple[str, ...] = ("ACM-TENT-X2",),
    *,
    customer_id: str = CUSTOMER,
    status: str = "placed",
    ship_status: str = "delivered",
    carrier: str = "swiftship",
    delivered_hours_ago: float | None = 48,
    last_scan_days_ago: float | None = None,
    refunds: int = 0,
    reships: int = 0,
) -> OrderFacts:
    items = [OrderItemFacts(sku=s, qty=1, unit_price=PRODUCTS[s][0]) for s in skus]
    is_delivered = ship_status == "delivered" and delivered_hours_ago is not None
    delivered = ago(hours=delivered_hours_ago) if is_delivered else None
    last_scan = ago(days=last_scan_days_ago) if last_scan_days_ago is not None else delivered
    return OrderFacts(
        id=oid, customer_id=customer_id, status=status,  # type: ignore[arg-type]
        total=sum((i.unit_price for i in items), Decimal("0")), items=items,
        shipment=ShipmentFacts(status=ship_status, carrier=carrier,  # type: ignore[arg-type]
                               delivered_at=delivered, last_scan_at=last_scan),
        refunds=[RefundFacts(amount=Decimal("1.00"), created_at=ago(days=1)) for _ in range(refunds)],
        reships=[ReshipFacts(id=f"RS-{i}") for i in range(reships)],
    )


def facts(
    *orders: OrderFacts,
    customer_age_days: int = 700,
    refund_days_ago: tuple[int, ...] = (),
    photo: bool = False,
    open_cases: tuple[OpenCase, ...] = (),
    stock: dict[str, int] | None = None,
) -> FactSnapshot:
    stock = stock or {}
    return FactSnapshot(
        now=NOW,
        customer=CustomerFacts(id=CUSTOMER, created_at=ago(days=customer_age_days)),
        customer_refunds=[RefundFacts(amount=Decimal("10.00"), created_at=ago(days=d))
                          for d in refund_days_ago],
        orders={o.id: o for o in orders},
        products={s: ProductFacts(sku=s, final_sale=fs, stock=stock.get(s, st))
                  for s, (_, fs, st) in PRODUCTS.items()},
        open_cases=list(open_cases),
        evidence=Evidence(photo=photo),
    )


def act(tool: str, intent: str, cite: bool = True, **args: Any) -> PlannedAction:
    return PlannedAction(tool=tool, intent=intent, args=args,  # type: ignore[arg-type]
                         citation_ids=[CITE] if cite else [], reason="test")


def ticket(intent: str = "damaged_item", order_id: int | None = 4412) -> PlannedAction:
    return act("create_ticket", intent, order_id=order_id, category=intent, summary="s")


def refund(amount: str, intent: str = "damaged_item", order_id: int = 4412,
           skus: tuple[str, ...] = (), cite: bool = True, reason: str = "damaged") -> PlannedAction:
    return act("issue_refund", intent, cite, order_id=order_id, amount=amount, skus=list(skus),
               reason=reason)


def reship(skus: tuple[str, ...], intent: str = "damaged_item", order_id: int = 4412,
           reason: str = "damaged") -> PlannedAction:
    return act("reship_order", intent, order_id=order_id, skus=list(skus), reason=reason)


@pytest.fixture
def run():
    def _run(tenant: str, *actions: PlannedAction, snapshot: FactSnapshot, policy=None):
        return evaluate_plan(
            Plan(actions=list(actions)), snapshot, policy or load_policy(tenant), load_carriers(),
            customer_id=CUSTOMER, known_citations={CITE},
        )
    return _run


def rule_ids(action_decision) -> list[str]:
    return [f.rule_id for f in action_decision.guard.fired]
