"""Tenant-scoped reads. Rows of another tenant are indistinguishable from missing ones (404)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as m
from .carrier import CarrierClient, CarrierError
from .errors import ApiError


def get_customer(db: Session, tenant: str, customer_id: str) -> m.Customer:
    row = db.get(m.Customer, customer_id)
    if row is None or row.tenant_id != tenant:
        raise ApiError(404, "not_found", f"Customer {customer_id} not found")
    return row


def get_order(db: Session, tenant: str, order_id: int, *, for_update: bool = False) -> m.Order:
    stmt = select(m.Order).where(m.Order.id == order_id, m.Order.tenant_id == tenant)
    if for_update:
        stmt = stmt.with_for_update(of=m.Order)
    row = db.scalars(stmt).first()
    if row is None:
        raise ApiError(404, "not_found", f"Order {order_id} not found")
    return row


def get_product(db: Session, tenant: str, sku: str) -> m.Product:
    row = db.get(m.Product, sku)
    if row is None or row.tenant_id != tenant:
        raise ApiError(404, "not_found", f"Product {sku} not found")
    return row


def refundable(order: m.Order) -> Decimal:
    return order.total - sum((r.amount for r in order.refunds), Decimal("0.00"))


def check_skus_in_order(order: m.Order, skus: list[str]) -> None:
    in_order = {i.sku for i in order.items}
    missing = sorted(set(skus) - in_order)
    if missing:
        raise ApiError(409, "invalid_state", f"Order {order.id} has no items {missing}",
                       {"missing_skus": missing})


def _parse_ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def refresh_shipment(db: Session, carrier: CarrierClient, shipment: m.Shipment) -> bool:
    """Pull live tracking into the cached row. Returns True when the result is stale (carrier down or
    unaware of the tracking number). Does not commit."""
    if not shipment.tracking_number:
        return False
    try:
        live = carrier.get_tracking(shipment.tracking_number)
    except CarrierError:
        return True
    if live is None:
        return True
    shipment.status = live["status"]
    shipment.last_scan_at = _parse_ts(live.get("last_scan_at"))
    shipment.delivered_at = _parse_ts(live.get("delivered_at"))
    shipment.events = live.get("events") or []
    shipment.refreshed_at = datetime.now(UTC)
    if shipment.status not in ("pending", "label_created") and shipment.shipped_at is None:
        shipment.shipped_at = next(
            (_parse_ts(e["at"]) for e in shipment.events if e.get("status") == "in_transit"), None
        )
    return False
