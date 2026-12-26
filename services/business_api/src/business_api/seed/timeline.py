"""Consistent shipment timelines (pure, no DB).

Every shipment is built backwards from its anchor event (delivery or last scan) so timestamps are
always ordered: placed_at < label_created_at < shipped_at <= last_scan_at (<= delivered_at) <= now.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

HUBS = {
    "swiftship": ["Denver, CO", "Salt Lake City, UT", "Kansas City, MO", "Dallas, TX", "Phoenix, AZ"],
    "parcelgo": ["Newark, NJ", "Chicago, IL", "Atlanta, GA", "Los Angeles, CA", "Seattle, WA"],
}
TRACKING_PREFIX = {"swiftship": "SW", "parcelgo": "PG"}

# Defaults when a status is requested without explicit relative times.
DEFAULT_DELIVERED_HOURS_AGO = 24
DEFAULT_LAST_SCAN_HOURS_AGO = {"in_transit": 8, "out_for_delivery": 3, "exception": 20, "lost": 24 * 10}


@dataclass
class ShipmentTimeline:
    status: str
    carrier: str
    tracking_number: str | None
    label_created_at: datetime | None = None
    shipped_at: datetime | None = None
    delivered_at: datetime | None = None
    last_scan_at: datetime | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    earliest_placed_at: datetime | None = None  # order must be placed before this


def _event(status: str, at: datetime, location: str | None, note: str | None = None) -> dict[str, Any]:
    return {"status": status, "at": at.isoformat(), "location": location, "note": note}


class TrackingNumbers:
    """Deterministic, unique tracking numbers for seeded shipments (carrier-mock labels use 9xxxxxxxx)."""

    def __init__(self, rng: random.Random):
        self._rng = rng
        self._used: set[str] = set()

    def next(self, carrier: str) -> str:
        while True:
            tn = f"{TRACKING_PREFIX[carrier]}{self._rng.randint(100_000_000, 899_999_999)}"
            if tn not in self._used:
                self._used.add(tn)
                return tn


def _fit(label: datetime, shipped: datetime, anchor: datetime,
         placed_at: datetime | None) -> tuple[datetime, datetime]:
    """Pull label/shipment after the requested order time when the anchor leaves room for it."""
    if placed_at is None or label >= placed_at + timedelta(hours=1):
        return label, shipped
    if placed_at + timedelta(hours=3) > anchor:
        return label, shipped  # no room: the caller moves placed_at earlier instead
    label = placed_at + timedelta(hours=1)
    return label, min(max(shipped, label + timedelta(hours=1)), anchor)


def build_timeline(
    *,
    status: str,
    carrier: str,
    now: datetime,
    tracking: TrackingNumbers,
    rng: random.Random,
    delivered_hours_ago: int | None = None,
    last_scan_hours_ago: int | None = None,
    placed_at: datetime | None = None,
) -> ShipmentTimeline:
    hubs = HUBS[carrier]
    origin, dest = hubs[0], rng.choice(hubs[1:])

    if status == "pending":
        return ShipmentTimeline(status, carrier, None, earliest_placed_at=now)

    if status == "label_created":
        label = now - timedelta(hours=rng.randint(1, 10))
        if placed_at and placed_at + timedelta(hours=1) <= now:
            label = max(label, placed_at + timedelta(hours=1))
        return ShipmentTimeline(
            status, carrier, tracking.next(carrier), label_created_at=label,
            events=[_event("label_created", label, origin)],
            earliest_placed_at=label - timedelta(hours=1),
        )

    if status == "delivered":
        delivered = now - timedelta(hours=DEFAULT_DELIVERED_HOURS_AGO if delivered_hours_ago is None
                                    else delivered_hours_ago)
        shipped = delivered - timedelta(days=rng.randint(2, 4), hours=rng.randint(0, 8))
        label = shipped - timedelta(hours=rng.randint(4, 16))
        label, shipped = _fit(label, shipped, delivered - timedelta(hours=6), placed_at)
        mid = shipped + (delivered - shipped) / 2
        return ShipmentTimeline(
            status, carrier, tracking.next(carrier), label_created_at=label, shipped_at=shipped,
            delivered_at=delivered, last_scan_at=delivered,
            events=[
                _event("label_created", label, origin),
                _event("in_transit", shipped, origin),
                _event("in_transit", mid, rng.choice(hubs[1:])),
                _event("out_for_delivery", delivered - timedelta(hours=5), dest),
                _event("delivered", delivered, dest, "Left at front door"),
            ],
            earliest_placed_at=label - timedelta(hours=1),
        )

    # in_transit | out_for_delivery | exception | lost: anchored on the last scan
    hours = DEFAULT_LAST_SCAN_HOURS_AGO[status] if last_scan_hours_ago is None else last_scan_hours_ago
    last_scan = now - timedelta(hours=hours)
    shipped = last_scan - timedelta(hours=rng.randint(12, 30))
    label = shipped - timedelta(hours=rng.randint(4, 16))
    label, shipped = _fit(label, shipped, last_scan - timedelta(hours=1), placed_at)
    events = [_event("label_created", label, origin), _event("in_transit", shipped, origin)]
    if status == "out_for_delivery":
        events.append(_event("out_for_delivery", last_scan, dest))
    elif status == "exception":
        events.append(_event("exception", last_scan, rng.choice(hubs[1:]), "Delivery attempt failed"))
    elif status == "lost":
        events.append(_event("in_transit", last_scan, rng.choice(hubs[1:])))
        events.append(_event("lost", now - timedelta(hours=1), None, "Declared lost by carrier"))
    else:
        events.append(_event("in_transit", last_scan, rng.choice(hubs[1:])))
    return ShipmentTimeline(
        status, carrier, tracking.next(carrier), label_created_at=label, shipped_at=shipped,
        last_scan_at=last_scan, events=events, earliest_placed_at=label - timedelta(hours=1),
    )


def natural_status(
    *, placed_at: datetime, now: datetime, transit_days: tuple[int, int], rng: random.Random
) -> tuple[str, dict[str, int]]:
    """Status an order of this age would plausibly have, plus relative-time kwargs for build_timeline."""
    label_at = placed_at + timedelta(hours=rng.randint(2, 10))
    shipped_at = label_at + timedelta(hours=rng.randint(6, 18))
    delivered_at = shipped_at + timedelta(days=rng.randint(*transit_days), hours=rng.randint(0, 10))
    if now < label_at:
        return "pending", {}
    if now < shipped_at:
        return "label_created", {}
    if now < delivered_at:
        if delivered_at - now < timedelta(hours=10):
            return "out_for_delivery", {"last_scan_hours_ago": rng.randint(1, 4)}
        hours_since_ship = int((now - shipped_at).total_seconds() // 3600)
        return "in_transit", {"last_scan_hours_ago": rng.randint(1, max(1, min(12, hours_since_ship)))}
    return "delivered", {"delivered_hours_ago": int((now - delivered_at).total_seconds() // 3600)}
