"""ORM rows -> public DTOs (docs/API.md §2.2). Prefixed ids are formatted here."""

from __future__ import annotations

from . import models as m
from . import schemas as s
from .errors import ApiError


def parse_id(prefix: str, value: str, what: str) -> int:
    """'T-1009' -> 1009; anything else is a 404 (ids are opaque to callers)."""
    if value.startswith(prefix) and value[len(prefix):].isdigit():
        return int(value[len(prefix):])
    raise ApiError(404, "not_found", f"{what} {value} not found")


def customer(row: m.Customer) -> s.Customer:
    return s.Customer(
        id=row.id, tenant_id=row.tenant_id, name=row.name, email=row.email, created_at=row.created_at,
        default_address=s.Address(**row.default_address),
    )


def shipment(row: m.Shipment) -> s.Shipment:
    return s.Shipment(
        id=row.id, order_id=row.order_id, carrier=row.carrier, tracking_number=row.tracking_number,
        status=row.status, label_created_at=row.label_created_at, shipped_at=row.shipped_at,
        delivered_at=row.delivered_at, last_scan_at=row.last_scan_at,
        events=[s.ShipmentEvent(**e) for e in row.events or []],
    )


def refund(row: m.Refund) -> s.Refund:
    return s.Refund(
        id=f"R-{row.id}", order_id=row.order_id, amount=row.amount, skus=list(row.skus or []),
        reason=row.reason, status=row.status, case_id=row.case_id, created_at=row.created_at,
    )


def reship(row: m.Reship, shipment_row: m.Shipment) -> s.Reship:
    return s.Reship(
        id=f"RS-{row.id}", order_id=row.order_id, skus=list(row.skus), reason=row.reason,
        status=row.status, shipment=shipment(shipment_row), case_id=row.case_id, created_at=row.created_at,
    )


def order(row: m.Order) -> s.Order:
    shipments = {sh.id: sh for sh in row.shipments}
    return s.Order(
        id=row.id, tenant_id=row.tenant_id, customer_id=row.customer_id, status=row.status,
        placed_at=row.placed_at, currency=row.currency, subtotal=row.subtotal, shipping=row.shipping,
        total=row.total, shipping_address=s.Address(**row.shipping_address),
        items=[
            s.OrderItem(sku=i.sku, name=i.name, qty=i.qty, unit_price=i.unit_price,
                        line_total=i.unit_price * i.qty)
            for i in row.items
        ],
        shipment=shipment(row.shipment),
        refunds=[refund(r) for r in row.refunds],
        reships=[reship(r, shipments[r.shipment_id]) for r in row.reships],
    )


def order_summary(row: m.Order) -> s.OrderSummary:
    return s.OrderSummary(
        id=row.id, placed_at=row.placed_at, status=row.status, total=row.total,
        item_names=[i.name for i in row.items], shipment_status=row.shipment.status,
    )


def product(row: m.Product) -> s.Product:
    return s.Product(
        sku=row.sku, tenant_id=row.tenant_id, name=row.name, category=row.category, price=row.price,
        final_sale=row.final_sale, fragile=row.fragile, warranty_months=row.warranty_months,
        warranty_text=row.warranty_text, care_text=row.care_text, known_issues=row.known_issues,
        stock=row.inventory.stock if row.inventory else 0,
        updated_at=max(row.updated_at, row.inventory.updated_at) if row.inventory else row.updated_at,
    )


def ticket(row: m.Ticket) -> s.Ticket:
    return s.Ticket(
        id=f"T-{row.id}", customer_id=row.customer_id, order_id=row.order_id, category=row.category,
        summary=row.summary, priority=row.priority, status=row.status, case_id=row.case_id,
        created_at=row.created_at,
    )


def email(row: m.EmailOutbox) -> s.Email:
    return s.Email(
        id=f"E-{row.id}", customer_id=row.customer_id, to=row.to_address, subject=row.subject,
        body=row.body, status=row.status, case_id=row.case_id, sent_at=row.sent_at,
    )
