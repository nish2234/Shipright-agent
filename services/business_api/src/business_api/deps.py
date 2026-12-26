"""Request dependencies: service auth, admin auth, tenant scope, idempotency key, DB, carrier."""

from typing import Annotated

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from .carrier import CarrierClient, get_carrier
from .config import Settings, get_settings
from .db import get_session
from .errors import ApiError


def require_service_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_api_key: Annotated[str | None, Header()] = None,
) -> None:
    if settings.service_api_key and x_api_key != settings.service_api_key:
        raise ApiError(401, "unauthorized", "Missing or invalid X-Api-Key")


def require_admin_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_admin_key: Annotated[str | None, Header()] = None,
) -> None:
    if settings.admin_api_key and x_admin_key != settings.admin_api_key:
        raise ApiError(401, "unauthorized", "Missing or invalid X-Admin-Key")


def tenant_id(x_tenant_id: Annotated[str, Header(min_length=1)]) -> str:
    return x_tenant_id


def idempotency_key(idempotency_key: Annotated[str, Header(min_length=1, max_length=128)]) -> str:
    return idempotency_key


TenantId = Annotated[str, Depends(tenant_id)]
IdempotencyKey = Annotated[str, Depends(idempotency_key)]
DB = Annotated[Session, Depends(get_session)]
Carrier = Annotated[CarrierClient, Depends(get_carrier)]
