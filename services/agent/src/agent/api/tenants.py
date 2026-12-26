from typing import Annotated

from fastapi import APIRouter, Depends

from ..errors import ApiError
from ..pipeline import ApiFactory, get_api_factory
from ..policy.loader import list_tenants, load_tenant
from .schemas import CustomerView, OrderSummaryView, TenantInfo

router = APIRouter(prefix="/v1/tenants", tags=["tenants"])

# HTTP BusinessApiClient; the in-memory demo fakes in demo mode (pipeline.get_api_factory).
Api = Annotated[ApiFactory, Depends(get_api_factory)]


def _ensure_tenant(tenant_id: str) -> None:
    try:
        load_tenant(tenant_id)
    except KeyError as e:
        raise ApiError(404, "not_found", f"Unknown tenant '{tenant_id}'") from e


@router.get("", response_model=list[TenantInfo])
def get_tenants():
    return list_tenants()


@router.get("/{tenant_id}/customers", response_model=list[CustomerView])
async def get_customers(tenant_id: str, api_factory: Api):
    _ensure_tenant(tenant_id)
    async with api_factory(tenant_id) as api:
        return await api.list_customers()


@router.get("/{tenant_id}/customers/{customer_id}/orders", response_model=list[OrderSummaryView])
async def get_customer_orders(tenant_id: str, customer_id: str, api_factory: Api):
    _ensure_tenant(tenant_id)
    async with api_factory(tenant_id) as api:
        return await api.list_customer_orders(customer_id)
