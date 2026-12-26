from fastapi import APIRouter

from .. import ops
from ..deps import DB, Carrier, IdempotencyKey, TenantId
from ..idempotency import run_idempotent
from ..schemas import Reship, ReshipCreate

router = APIRouter(prefix="/v1/reships", tags=["reships"])


@router.post("", response_model=Reship, status_code=201)
def create_reship(body: ReshipCreate, tenant: TenantId, key: IdempotencyKey, db: DB, carrier: Carrier):
    """409 invalid_state if out of stock or order cancelled. Decrements inventory, creates carrier label."""
    return run_idempotent(
        db, tenant=tenant, key=key, method="POST", path="/v1/reships", body=body, status_code=201,
        handler=lambda: ops.reship_order(db, tenant, carrier, body),
    )
