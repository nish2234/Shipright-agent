from fastapi import APIRouter, Response

from .. import dto, ops, repo
from ..deps import DB, Carrier, IdempotencyKey, TenantId
from ..idempotency import run_idempotent
from ..schemas import AddressChange, CancelOrder, Order, Shipment

router = APIRouter(prefix="/v1/orders", tags=["orders"])

STALE_HEADER = "X-Shipment-Stale"


@router.get("/{order_id}", response_model=Order)
def get_order(order_id: int, tenant: TenantId, db: DB):
    """Order with the cached shipment (no carrier call)."""
    return dto.order(repo.get_order(db, tenant, order_id))


@router.get("/{order_id}/shipment", response_model=Shipment)
def get_shipment(order_id: int, tenant: TenantId, db: DB, carrier: Carrier, response: Response):
    """Refreshes tracking from carrier-mock; on carrier failure returns cached + X-Shipment-Stale."""
    order = repo.get_order(db, tenant, order_id)
    shipment = order.shipment
    stale = repo.refresh_shipment(db, carrier, shipment)
    db.commit()
    if stale:
        response.headers[STALE_HEADER] = "true"
    return dto.shipment(shipment)


@router.post("/{order_id}/cancel", response_model=Order)
def cancel_order(order_id: int, body: CancelOrder, tenant: TenantId, key: IdempotencyKey, db: DB,
                 carrier: Carrier):
    """409 invalid_state if already cancelled or the shipment is past label_created."""
    return run_idempotent(
        db, tenant=tenant, key=key, method="POST", path=f"/v1/orders/{order_id}/cancel", body=body,
        status_code=200, handler=lambda: ops.cancel_order(db, tenant, carrier, order_id, body),
    )


@router.post("/{order_id}/address", response_model=Order)
def change_address(order_id: int, body: AddressChange, tenant: TenantId, key: IdempotencyKey, db: DB,
                   carrier: Carrier):
    """409 invalid_state if cancelled or the shipment is past label_created."""
    return run_idempotent(
        db, tenant=tenant, key=key, method="POST", path=f"/v1/orders/{order_id}/address", body=body,
        status_code=200, handler=lambda: ops.change_address(db, tenant, carrier, order_id, body),
    )
