from datetime import datetime

from fastapi import APIRouter
from sqlalchemy import or_, select

from .. import dto, repo
from .. import models as m
from ..deps import DB, TenantId
from ..schemas import Product

router = APIRouter(prefix="/v1/products", tags=["products"])


@router.get("", response_model=list[Product])
def list_products(tenant: TenantId, db: DB, updated_since: datetime | None = None):
    stmt = select(m.Product).where(m.Product.tenant_id == tenant)
    if updated_since:
        stmt = stmt.outerjoin(m.Inventory).where(
            or_(m.Product.updated_at > updated_since, m.Inventory.updated_at > updated_since)
        )
    return [dto.product(p) for p in db.scalars(stmt.order_by(m.Product.sku)).unique()]


@router.get("/{sku}", response_model=Product)
def get_product(sku: str, tenant: TenantId, db: DB):
    return dto.product(repo.get_product(db, tenant, sku))
