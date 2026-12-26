from fastapi import APIRouter

from .. import dto, ops
from .. import models as m
from ..deps import DB, IdempotencyKey, TenantId
from ..errors import ApiError
from ..idempotency import run_idempotent
from ..schemas import Ticket, TicketCreate

router = APIRouter(prefix="/v1/tickets", tags=["tickets"])


@router.post("", response_model=Ticket, status_code=201)
def create_ticket(body: TicketCreate, tenant: TenantId, key: IdempotencyKey, db: DB):
    return run_idempotent(
        db, tenant=tenant, key=key, method="POST", path="/v1/tickets", body=body, status_code=201,
        handler=lambda: ops.create_ticket(db, tenant, body),
    )


@router.get("/{ticket_id}", response_model=Ticket)
def get_ticket(ticket_id: str, tenant: TenantId, db: DB):
    row = db.get(m.Ticket, dto.parse_id("T-", ticket_id, "Ticket"))
    if row is None or row.tenant_id != tenant:
        raise ApiError(404, "not_found", f"Ticket {ticket_id} not found")
    return dto.ticket(row)
