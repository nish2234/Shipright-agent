"""Write operations. Each enforces physical truth only (docs/API.md §1.1) — never business policy.

Callers run these inside `run_idempotent`, which owns the transaction (commit/rollback).
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import dto, mailer, repo
from . import models as m
from . import schemas as s
from .carrier import CarrierClient, CarrierError
from .errors import ApiError

CANCELLABLE = ("pending", "label_created")  # physically: nothing has left the warehouse


def _now() -> datetime:
    return datetime.now(UTC)


def issue_refund(db: Session, tenant: str, body: s.RefundCreate) -> s.Refund:
    order = repo.get_order(db, tenant, body.order_id, for_update=True)
    repo.check_skus_in_order(order, body.skus)
    remaining = repo.refundable(order)
    if body.amount > remaining:
        raise ApiError(409, "invalid_state",
                       f"Refund {body.amount} exceeds refundable remainder {remaining} on order {order.id}",
                       {"refundable": str(remaining), "requested": str(body.amount)})
    row = m.Refund(tenant_id=tenant, order_id=order.id, customer_id=order.customer_id, amount=body.amount,
                   skus=list(body.skus), reason=body.reason, status="issued", case_id=body.case_id,
                   seeded=False, created_at=_now())
    db.add(row)
    db.flush()
    return dto.refund(row)


def reship_order(db: Session, tenant: str, carrier: CarrierClient, body: s.ReshipCreate) -> s.Reship:
    order = repo.get_order(db, tenant, body.order_id, for_update=True)
    if order.status == "cancelled":
        raise ApiError(409, "invalid_state", f"Order {order.id} is cancelled", {"order_status": "cancelled"})
    skus = list(dict.fromkeys(body.skus))
    repo.check_skus_in_order(order, skus)

    qty = {sku: sum(i.qty for i in order.items if i.sku == sku) for sku in skus}
    stock = {
        inv.sku: inv
        for inv in db.scalars(select(m.Inventory).where(m.Inventory.sku.in_(skus)).with_for_update())
    }
    short = {sku: {"stock": stock[sku].stock if sku in stock else 0, "needed": n}
             for sku, n in qty.items() if sku not in stock or stock[sku].stock < n}
    if short:
        raise ApiError(409, "invalid_state", f"Out of stock: {sorted(short)}", {"out_of_stock": short})

    now = _now()
    for sku, n in qty.items():
        stock[sku].stock -= n
        stock[sku].updated_at = now

    reship = m.Reship(tenant_id=tenant, order_id=order.id, skus=skus, reason=body.reason, status="created",
                      shipment_id="", case_id=body.case_id, seeded=False, created_at=now)
    db.add(reship)
    db.flush()  # assigns reship.id
    reship.shipment_id = f"S-RS{reship.id}"

    original = order.shipment
    try:
        label = carrier.create_label(carrier=original.carrier, reference=f"RS-{reship.id}",
                                     to=order.shipping_address)
    except CarrierError as e:
        raise ApiError(503 if e.unavailable else 502,
                       "upstream_unavailable" if e.unavailable else "upstream_error",
                       f"Carrier label failed: {e}") from e
    shipment = m.Shipment(
        id=reship.shipment_id, order_id=order.id, reship_id=reship.id, carrier=label["carrier"],
        tracking_number=label["tracking_number"], status="label_created", label_created_at=now,
        events=[{"status": "label_created", "at": now.isoformat(), "location": None,
                 "note": f"Replacement for order {order.id}"}],
        refreshed_at=now, created_at=now,
    )
    db.add(shipment)
    db.flush()
    return dto.reship(reship, shipment)


def _require_not_shipped(db: Session, carrier: CarrierClient, order: m.Order, action: str) -> None:
    if order.status == "cancelled":
        raise ApiError(409, "invalid_state", f"Order {order.id} is already cancelled",
                       {"order_status": "cancelled"})
    shipment = order.shipment
    repo.refresh_shipment(db, carrier, shipment)  # use live status when the carrier is reachable
    if shipment.status not in CANCELLABLE:
        raise ApiError(409, "invalid_state",
                       f"Order {order.id} has shipped ({shipment.status}) and cannot {action}",
                       {"shipment_status": shipment.status})


def cancel_order(db: Session, tenant: str, carrier: CarrierClient, order_id: int,
                 body: s.CancelOrder) -> s.Order:
    order = repo.get_order(db, tenant, order_id, for_update=True)
    _require_not_shipped(db, carrier, order, "be cancelled")
    now = _now()
    remaining = repo.refundable(order)
    if remaining > 0:
        order.refunds.append(m.Refund(
            tenant_id=tenant, order_id=order.id, customer_id=order.customer_id, amount=remaining, skus=[],
            reason="cancelled", status="issued", case_id=body.case_id, seeded=False, created_at=now,
        ))
    order.status = "cancelled"
    order.cancelled_at = now
    db.add(m.Cancellation(tenant_id=tenant, order_id=order.id, reason=body.reason, case_id=body.case_id,
                          created_at=now))
    db.flush()  # assigns the refund id
    return dto.order(order)


def change_address(db: Session, tenant: str, carrier: CarrierClient, order_id: int,
                   body: s.AddressChange) -> s.Order:
    order = repo.get_order(db, tenant, order_id, for_update=True)
    _require_not_shipped(db, carrier, order, "change address")
    new = body.address.model_dump(mode="json")
    db.add(m.AddressChange(tenant_id=tenant, order_id=order.id, old_address=order.shipping_address,
                           new_address=new, case_id=body.case_id, created_at=_now()))
    order.shipping_address = new
    db.flush()
    return dto.order(order)


def create_ticket(db: Session, tenant: str, body: s.TicketCreate) -> s.Ticket:
    repo.get_customer(db, tenant, body.customer_id)
    if body.order_id is not None:
        order = repo.get_order(db, tenant, body.order_id)
        if order.customer_id != body.customer_id:
            raise ApiError(409, "invalid_state",
                           f"Order {order.id} does not belong to customer {body.customer_id}")
    row = m.Ticket(tenant_id=tenant, customer_id=body.customer_id, order_id=body.order_id,
                   category=body.category, summary=body.summary, priority=body.priority, status="open",
                   case_id=body.case_id, seeded=False, created_at=_now())
    db.add(row)
    db.flush()
    return dto.ticket(row)


def send_email(db: Session, tenant: str, body: s.EmailCreate) -> s.Email:
    customer = repo.get_customer(db, tenant, body.customer_id)
    error = mailer.deliver(customer.email, body.subject, body.body)
    now = _now()
    row = m.EmailOutbox(tenant_id=tenant, customer_id=customer.id, to_address=customer.email,
                        subject=body.subject, body=body.body, status="failed" if error else "sent",
                        error=error, case_id=body.case_id, sent_at=None if error else now, created_at=now)
    db.add(row)
    db.flush()
    return dto.email(row)
