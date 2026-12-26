"""Condition registry (docs/RULES.md §7).

Each condition has:
  - validate(param) -> normalized param   (runs at load time; bad YAML fails startup)
  - check(param, ev) -> bool               (pure; reads only facts, never LLM claims)
  - explain(param, ev) -> str              (shown to reviewers and logged)

A rule's `if` mapping with several keys means AND.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel

from .facts import (
    FactSnapshot,
    OrderFacts,
    full_days,
    full_hours,
    items_value,
    qty_for,
    refunds_within,
    target_skus,
)
from .schema import CarrierConfig

SHIPMENT_STATUSES = {
    "pending", "label_created", "in_transit", "out_for_delivery", "delivered", "exception", "lost",
}
ORDER_STATUSES = {"placed", "cancelled"}
EVIDENCE_TYPES = {"photo"}


@dataclass(frozen=True)
class EvalInput:
    tool: str
    args: BaseModel
    order: OrderFacts | None
    facts: FactSnapshot
    carriers: dict[str, CarrierConfig]

    def arg(self, name: str, default: Any = None) -> Any:
        return getattr(self.args, name, default)

    @property
    def require_order(self) -> OrderFacts:
        if self.order is None:
            raise LookupError("condition needs an order but the action has none")
        return self.order


@dataclass(frozen=True)
class ConditionSpec:
    name: str
    validate: Callable[[Any], Any]
    check: Callable[[Any, EvalInput], bool]
    explain: Callable[[Any, EvalInput], str]


def money(x: Decimal) -> str:
    return f"${x:,.2f}"


# ---------- param validators ----------

def _flag(p: Any) -> bool:
    if p is not True:
        raise ValueError("expects `true`")
    return True


def _number(p: Any) -> Decimal:
    if isinstance(p, bool):
        raise ValueError("expects a number")
    try:
        d = Decimal(str(p))
    except (InvalidOperation, TypeError) as e:
        raise ValueError("expects a number") from e
    if d < 0:
        raise ValueError("expects a non-negative number")
    return d


def _int(p: Any) -> int:
    if isinstance(p, bool) or not isinstance(p, int) or p < 0:
        raise ValueError("expects a non-negative integer")
    return p


def _set_of(allowed: set[str]) -> Callable[[Any], frozenset[str]]:
    def v(p: Any) -> frozenset[str]:
        if not isinstance(p, list) or not p:
            raise ValueError("expects a non-empty list")
        bad = [x for x in p if x not in allowed]
        if bad:
            raise ValueError(f"unknown value(s) {bad}; allowed: {sorted(allowed)}")
        return frozenset(p)
    return v


def _refund_window(p: Any) -> tuple[int, int]:
    if not isinstance(p, dict) or set(p) != {"days", "gt"}:
        raise ValueError("expects {days: <int>, gt: <int>}")
    days, gt = _int(p["days"]), _int(p["gt"])
    if days == 0:
        raise ValueError("days must be > 0")
    return days, gt


# ---------- helpers ----------

def _items_value(ev: EvalInput) -> Decimal:
    return items_value(ev.require_order, ev.arg("skus"))


def _skus(ev: EvalInput) -> list[str]:
    return target_skus(ev.require_order, ev.arg("skus"))


def _stock_short(ev: EvalInput) -> list[str]:
    order = ev.require_order
    short = []
    for sku in _skus(ev):
        product = ev.facts.products.get(sku)
        if product is None or product.stock < qty_for(order, sku):
            short.append(sku)
    return short


def _final_sale(ev: EvalInput) -> list[str]:
    return [s for s in _skus(ev) if (p := ev.facts.products.get(s)) is not None and p.final_sale]


def _delivered_days(ev: EvalInput) -> int | None:
    d = ev.require_order.shipment.delivered_at
    return None if d is None else full_days(d, ev.facts.now)


def _delivered_hours(ev: EvalInput) -> int | None:
    d = ev.require_order.shipment.delivered_at
    return None if d is None else full_hours(d, ev.facts.now)


def _days_since_scan(ev: EvalInput) -> int | None:
    s = ev.require_order.shipment
    last = s.last_scan_at or s.shipped_at or s.label_created_at
    return None if last is None else full_days(last, ev.facts.now)


def _lost_threshold(ev: EvalInput) -> int:
    carrier = ev.require_order.shipment.carrier
    if carrier not in ev.carriers:
        raise LookupError(f"unknown carrier '{carrier}'")
    return ev.carriers[carrier].lost_after_days_without_scan


def _within_lost_threshold(ev: EvalInput) -> bool:
    days = _days_since_scan(ev)
    # No scan information at all → cannot prove it is lost → treat as still within threshold.
    return True if days is None else days < _lost_threshold(ev)


def _customer_age_days(ev: EvalInput) -> int:
    if ev.facts.customer is None:
        raise LookupError("customer facts missing")
    return full_days(ev.facts.customer.created_at, ev.facts.now)


# ---------- registry ----------

_SPECS = [
    ConditionSpec(
        "always", _flag,
        lambda p, ev: True,
        lambda p, ev: "Always requires this outcome",
    ),
    ConditionSpec(
        "amount_gt", _number,
        lambda p, ev: Decimal(ev.arg("amount")) > p,
        lambda p, ev: f"Amount {money(ev.arg('amount'))} exceeds limit {money(p)}",
    ),
    ConditionSpec(
        "amount_gt_items_value", _flag,
        lambda p, ev: Decimal(ev.arg("amount")) > _items_value(ev),
        lambda p, ev: (f"Amount {money(ev.arg('amount'))} exceeds the price paid for the items "
                       f"({money(_items_value(ev))})"),
    ),
    ConditionSpec(
        "items_value_gt", _number,
        lambda p, ev: _items_value(ev) > p,
        lambda p, ev: f"Items value {money(_items_value(ev))} exceeds {money(p)}",
    ),
    ConditionSpec(
        "shipment_status_in", _set_of(SHIPMENT_STATUSES),
        lambda p, ev: ev.require_order.shipment.status in p,
        lambda p, ev: f"Shipment status is '{ev.require_order.shipment.status}'",
    ),
    ConditionSpec(
        "shipment_status_not_in", _set_of(SHIPMENT_STATUSES),
        lambda p, ev: ev.require_order.shipment.status not in p,
        lambda p, ev: (f"Shipment status is '{ev.require_order.shipment.status}' "
                       f"(required: {', '.join(sorted(p))})"),
    ),
    ConditionSpec(
        "order_status_in", _set_of(ORDER_STATUSES),
        lambda p, ev: ev.require_order.status in p,
        lambda p, ev: f"Order status is '{ev.require_order.status}'",
    ),
    ConditionSpec(
        "days_since_delivery_gt", _int,
        lambda p, ev: (d := _delivered_days(ev)) is not None and d > p,
        lambda p, ev: f"Delivered {_delivered_days(ev)} days ago (limit {p} days)",
    ),
    ConditionSpec(
        "hours_since_delivery_lt", _int,
        lambda p, ev: (h := _delivered_hours(ev)) is not None and h < p,
        lambda p, ev: f"Delivered {_delivered_hours(ev)} hours ago (must wait {p} hours)",
    ),
    ConditionSpec(
        "within_carrier_lost_threshold", _flag,
        lambda p, ev: _within_lost_threshold(ev),
        lambda p, ev: (f"Last carrier scan {_days_since_scan(ev)} days ago; "
                       f"{ev.require_order.shipment.carrier} declares lost after "
                       f"{_lost_threshold(ev)} days"),
    ),
    ConditionSpec(
        "existing_refund_on_order", _flag,
        lambda p, ev: bool(ev.require_order.refunds),
        lambda p, ev: f"Order {ev.require_order.id} already has a refund",
    ),
    ConditionSpec(
        "existing_reship_on_order", _flag,
        lambda p, ev: bool(ev.require_order.reships),
        lambda p, ev: f"Order {ev.require_order.id} already has a replacement shipment",
    ),
    ConditionSpec(
        "refunds_in_days", _refund_window,
        lambda p, ev: refunds_within(ev.facts.customer_refunds, p[0], ev.facts.now) > p[1],
        lambda p, ev: (f"Customer has {refunds_within(ev.facts.customer_refunds, p[0], ev.facts.now)} "
                       f"refunds in the last {p[0]} days (limit {p[1]})"),
    ),
    ConditionSpec(
        "customer_age_days_lt", _int,
        lambda p, ev: _customer_age_days(ev) < p,
        lambda p, ev: f"Account is {_customer_age_days(ev)} days old (threshold {p} days)",
    ),
    ConditionSpec(
        "final_sale_item", _flag,
        lambda p, ev: bool(_final_sale(ev)),
        lambda p, ev: f"Final-sale item(s): {', '.join(_final_sale(ev))}",
    ),
    ConditionSpec(
        "in_stock", _flag,
        lambda p, ev: not _stock_short(ev),
        lambda p, ev: f"Replacement in stock for {', '.join(_skus(ev))}",
    ),
    ConditionSpec(
        "out_of_stock", _flag,
        lambda p, ev: bool(_stock_short(ev)),
        lambda p, ev: f"Out of stock: {', '.join(_stock_short(ev))}",
    ),
    ConditionSpec(
        "evidence_missing", _set_of(EVIDENCE_TYPES),
        lambda p, ev: any(not getattr(ev.facts.evidence, e, False) for e in p),
        lambda p, ev: ("Missing evidence: "
                       + ", ".join(e for e in sorted(p) if not getattr(ev.facts.evidence, e, False))),
    ),
]

CONDITIONS: dict[str, ConditionSpec] = {s.name: s for s in _SPECS}
