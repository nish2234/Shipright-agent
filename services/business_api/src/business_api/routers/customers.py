from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from .. import dto, repo
from .. import models as m
from ..deps import DB, TenantId
from ..schemas import Customer, OrderSummary, Refund, Ticket

router = APIRouter(prefix="/v1/customers", tags=["customers"])


@router.get("", response_model=list[Customer])
def list_customers(
    tenant: TenantId,
    db: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    # Short ids first: demo personas (C-101) sort before generated customers (C-1000).
    stmt = (
        select(m.Customer).where(m.Customer.tenant_id == tenant)
        .order_by(func.length(m.Customer.id), m.Customer.id).limit(limit).offset(offset)
    )
    return [dto.customer(c) for c in db.scalars(stmt)]


@router.get("/{customer_id}", response_model=Customer)
def get_customer(customer_id: str, tenant: TenantId, db: DB):
    return dto.customer(repo.get_customer(db, tenant, customer_id))


@router.get("/{customer_id}/orders", response_model=list[OrderSummary])
def list_customer_orders(
    customer_id: str, tenant: TenantId, db: DB, limit: Annotated[int, Query(ge=1, le=100)] = 10
):
    repo.get_customer(db, tenant, customer_id)
    stmt = (
        select(m.Order).where(m.Order.customer_id == customer_id, m.Order.tenant_id == tenant)
        .order_by(m.Order.placed_at.desc(), m.Order.id.desc()).limit(limit)
    )
    return [dto.order_summary(o) for o in db.scalars(stmt)]


@router.get("/{customer_id}/refunds", response_model=list[Refund])
def list_customer_refunds(
    customer_id: str, tenant: TenantId, db: DB, since_days: Annotated[int, Query(ge=1, le=3650)] = 90
):
    repo.get_customer(db, tenant, customer_id)
    since = datetime.now(UTC) - timedelta(days=since_days)
    stmt = (
        select(m.Refund)
        .where(m.Refund.customer_id == customer_id, m.Refund.tenant_id == tenant,
               m.Refund.created_at >= since)
        .order_by(m.Refund.created_at.desc())
    )
    return [dto.refund(r) for r in db.scalars(stmt)]


@router.get("/{customer_id}/tickets", response_model=list[Ticket])
def list_customer_tickets(
    customer_id: str, tenant: TenantId, db: DB, status: Literal["open", "closed"] | None = None
):
    repo.get_customer(db, tenant, customer_id)
    stmt = select(m.Ticket).where(m.Ticket.customer_id == customer_id, m.Ticket.tenant_id == tenant)
    if status:
        stmt = stmt.where(m.Ticket.status == status)
    return [dto.ticket(t) for t in db.scalars(stmt.order_by(m.Ticket.created_at.desc()))]
