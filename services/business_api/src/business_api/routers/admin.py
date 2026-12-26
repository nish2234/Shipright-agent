from fastapi import APIRouter, Depends
from sqlalchemy import select

from .. import dto
from .. import models as m
from ..config import get_settings
from ..deps import DB, Carrier, require_admin_key
from ..errors import ApiError
from ..schemas import Address, AddressChangeRecord, Cancellation, ResetRequest, ResetResponse, Snapshot
from ..seed.dataset import SeedError
from ..seed.loader import reset as reset_data

router = APIRouter(prefix="/v1/admin", tags=["admin"], dependencies=[Depends(require_admin_key)])


@router.post("/reset", response_model=ResetResponse)
def reset(body: ResetRequest, db: DB, carrier: Carrier):
    """Truncate biz schema, load base seed, apply overlay (relative times resolved now), sync carrier."""
    try:
        counts, warnings = reset_data(db, carrier, base=body.base, overlay=body.overlay,
                                      seed=get_settings().seed)
    except SeedError as e:
        db.rollback()
        raise ApiError(400, "bad_request", str(e)) from e
    return ResetResponse(ok=True, counts=counts, warnings=warnings)


@router.get("/snapshot", response_model=Snapshot)
def snapshot(db: DB):
    """All writes made through the API since the last reset (seeded history excluded)."""
    reships = db.scalars(select(m.Reship).where(m.Reship.seeded.is_(False)).order_by(m.Reship.id)).all()
    shipments = {s.id: s for s in db.scalars(
        select(m.Shipment).where(m.Shipment.id.in_([r.shipment_id for r in reships])))}
    return Snapshot(
        refunds=[dto.refund(r) for r in db.scalars(
            select(m.Refund).where(m.Refund.seeded.is_(False)).order_by(m.Refund.id))],
        reships=[dto.reship(r, shipments[r.shipment_id]) for r in reships],
        tickets=[dto.ticket(t) for t in db.scalars(
            select(m.Ticket).where(m.Ticket.seeded.is_(False)).order_by(m.Ticket.id))],
        emails=[dto.email(e) for e in db.scalars(select(m.EmailOutbox).order_by(m.EmailOutbox.id))],
        cancellations=[Cancellation(order_id=c.order_id, at=c.created_at) for c in db.scalars(
            select(m.Cancellation).order_by(m.Cancellation.id))],
        address_changes=[AddressChangeRecord(order_id=a.order_id, address=Address(**a.new_address),
                                             at=a.created_at)
                         for a in db.scalars(select(m.AddressChange).order_by(m.AddressChange.id))],
    )
