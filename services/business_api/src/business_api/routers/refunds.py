from fastapi import APIRouter

from .. import ops
from ..deps import DB, IdempotencyKey, TenantId
from ..idempotency import run_idempotent
from ..schemas import Refund, RefundCreate

router = APIRouter(prefix="/v1/refunds", tags=["refunds"])


@router.post("", response_model=Refund, status_code=201)
def create_refund(body: RefundCreate, tenant: TenantId, key: IdempotencyKey, db: DB):
    """409 invalid_state if amount exceeds the refundable remainder or skus aren't in the order."""
    return run_idempotent(
        db, tenant=tenant, key=key, method="POST", path="/v1/refunds", body=body, status_code=201,
        handler=lambda: ops.issue_refund(db, tenant, body),
    )
