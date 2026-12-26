import secrets
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Header
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .config import Settings, get_settings
from .db import get_session
from .errors import ApiError, install_error_handlers
from .faults import fault_middleware, get_config, set_config
from .models import Tracking as TrackingRow
from .schemas import (
    BulkResult,
    FaultConfig,
    Label,
    LabelCreate,
    Tracking,
    TrackingBulk,
    TrackingUpsert,
)

TRACKING_PREFIX = {"swiftship": "SW", "parcelgo": "PG"}


def require_admin_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_admin_key: Annotated[str | None, Header()] = None,
) -> None:
    if settings.admin_api_key and x_admin_key != settings.admin_api_key:
        raise ApiError(401, "unauthorized", "Missing or invalid X-Admin-Key")


DB = Annotated[Session, Depends(get_session)]

app = FastAPI(title="ShipRight carrier-mock", version="0.1.0")
install_error_handlers(app)
app.middleware("http")(fault_middleware)

public = APIRouter(prefix="/v1", tags=["carrier"])
admin = APIRouter(prefix="/v1/admin", tags=["admin"], dependencies=[Depends(require_admin_key)])


def _to_dto(row: TrackingRow) -> Tracking:
    return Tracking(
        tracking_number=row.tracking_number, carrier=row.carrier, status=row.status,
        last_scan_at=row.last_scan_at, delivered_at=row.delivered_at, events=row.events or [],
    )


def _upsert_values(tracking_number: str, body: TrackingUpsert, reference: str | None) -> dict[str, Any]:
    return {
        "tracking_number": tracking_number, "carrier": body.carrier, "status": body.status,
        "reference": reference, "last_scan_at": body.last_scan_at, "delivered_at": body.delivered_at,
        "events": [e.model_dump(mode="json") for e in body.events],
    }


def _upsert(db: Session, rows: list[dict[str, Any]]) -> None:
    stmt = insert(TrackingRow).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[TrackingRow.tracking_number],
        set_={
            "carrier": stmt.excluded.carrier,
            "status": stmt.excluded.status,
            "last_scan_at": stmt.excluded.last_scan_at,
            "delivered_at": stmt.excluded.delivered_at,
            "events": stmt.excluded.events,
            # PUT without a reference keeps the label's original reference
            "reference": func.coalesce(stmt.excluded.reference, TrackingRow.reference),
            "updated_at": datetime.now(UTC),
        },
    )
    db.execute(stmt)


@app.get("/healthz", tags=["health"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@public.get("/tracking/{tracking_number}", response_model=Tracking)
def get_tracking(tracking_number: str, db: DB):
    row = db.get(TrackingRow, tracking_number)
    if row is None:
        raise ApiError(404, "not_found", f"Unknown tracking number {tracking_number}")
    return _to_dto(row)


@public.post("/labels", response_model=Label, status_code=201)
def create_label(body: LabelCreate, db: DB):
    """Idempotent per (carrier, reference): a retried label request returns the same tracking number."""
    existing = db.scalars(select(TrackingRow).where(
        TrackingRow.carrier == body.carrier, TrackingRow.reference == body.reference
    )).first()
    if existing is not None:
        return Label(tracking_number=existing.tracking_number, carrier=existing.carrier)

    now = datetime.now(UTC)
    for _ in range(5):
        tn = f"{TRACKING_PREFIX[body.carrier]}{900_000_000 + secrets.randbelow(100_000_000)}"
        if db.get(TrackingRow, tn) is None:
            break
    else:  # pragma: no cover - 1e8 space
        raise ApiError(503, "upstream_unavailable", "Could not allocate a tracking number")
    db.add(TrackingRow(
        tracking_number=tn, carrier=body.carrier, status="label_created", reference=body.reference,
        last_scan_at=None, delivered_at=None,
        events=[{"status": "label_created", "at": now.isoformat(), "location": None,
                 "note": f"Label created for {body.to.city}, {body.to.state}"}],
    ))
    db.commit()
    return Label(tracking_number=tn, carrier=body.carrier)


@admin.get("/faults", response_model=FaultConfig)
def read_faults():
    return get_config()


@admin.post("/faults", response_model=FaultConfig)
def write_faults(body: FaultConfig):
    return set_config(body)


@admin.put("/tracking/{tracking_number}", response_model=Tracking)
def force_tracking(tracking_number: str, body: TrackingUpsert, db: DB):
    _upsert(db, [_upsert_values(tracking_number, body, None)])
    db.commit()
    return _to_dto(db.get(TrackingRow, tracking_number, populate_existing=True))


@admin.post("/tracking/bulk", response_model=BulkResult)
def bulk_tracking(body: TrackingBulk, db: DB):
    """Seed/reset helper: upsert many tracking records in one call."""
    rows = [_upsert_values(i.tracking_number, i, i.reference) for i in body.items]
    for start in range(0, len(rows), 500):
        _upsert(db, rows[start:start + 500])
    db.commit()
    return BulkResult(count=len(rows))


@admin.post("/reset")
def reset(db: DB) -> dict[str, bool]:
    set_config(FaultConfig())
    db.execute(delete(TrackingRow))
    db.commit()
    return {"ok": True}


app.include_router(public)
app.include_router(admin)
