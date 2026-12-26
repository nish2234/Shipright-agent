"""Write a Dataset to the database and mirror its tracking into carrier-mock.

Used by POST /v1/admin/reset and the `make seed` CLI.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import models
from ..carrier import CarrierClient, CarrierError
from ..schemas import SeedOverlay
from .dataset import Dataset, build_dataset

log = logging.getLogger(__name__)

_TABLES = {t.name: t for t in models.Base.metadata.sorted_tables}
_IDENTITY_TABLES = ("order_items", "refunds", "reships", "tickets", "emails_outbox", "cancellations",
                    "address_changes")


def write_dataset(session: Session, ds: Dataset) -> None:
    """Replace all biz data with `ds` in one transaction."""
    tables = ", ".join(f"{models.SCHEMA}.{t}" for t in models.RESET_TABLES)
    session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    for name, rows in ds.tables():
        if rows:
            session.execute(_TABLES[name].insert(), rows)
    # Seeded rows carry explicit ids; move identity sequences past them so API inserts don't collide.
    for name in _IDENTITY_TABLES:
        session.execute(text(
            f"SELECT setval(pg_get_serial_sequence('{models.SCHEMA}.{name}', 'id'), "
            f"COALESCE((SELECT max(id) FROM {models.SCHEMA}.{name}), 0) + 1, false)"
        ))
    session.commit()


def tracking_items(ds: Dataset) -> list[dict[str, Any]]:
    def iso(v: datetime | None) -> str | None:
        return v.isoformat() if v else None

    return [
        {"tracking_number": s["tracking_number"], "carrier": s["carrier"], "status": s["status"],
         "reference": s["id"], "last_scan_at": iso(s["last_scan_at"]),
         "delivered_at": iso(s["delivered_at"]), "events": s["events"]}
        for s in ds.shipments if s["tracking_number"]
    ]


def sync_carrier(carrier: CarrierClient, ds: Dataset) -> int:
    carrier.reset()
    items = tracking_items(ds)
    return carrier.bulk_upsert(items) if items else 0


def reset(
    session: Session,
    carrier: CarrierClient | None,
    *,
    base: str = "default",
    overlay: SeedOverlay | None = None,
    seed: int = 42,
    now: datetime | None = None,
) -> tuple[dict[str, int], list[str]]:
    """Rebuild everything. Carrier sync failure is a warning, not an error: business-api serves
    cached shipments (X-Shipment-Stale) when the carrier doesn't know a tracking number."""
    ds = build_dataset(base=base, overlay=overlay, now=now or datetime.now(UTC), seed=seed)
    write_dataset(session, ds)
    counts, warnings = ds.counts(), []
    if carrier is None:
        warnings.append("carrier sync skipped")
        counts["tracking"] = 0
        return counts, warnings
    try:
        counts["tracking"] = sync_carrier(carrier, ds)
    except CarrierError as e:
        log.warning("carrier sync failed: %s", e)
        warnings.append(f"carrier sync failed ({e}); shipments will be served from cache")
        counts["tracking"] = 0
    return counts, warnings
