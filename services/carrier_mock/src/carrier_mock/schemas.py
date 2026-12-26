"""carrier-mock DTOs. Source of truth: docs/API.md §3."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Carrier = Literal["swiftship", "parcelgo"]
TrackingStatus = Literal[
    "pending", "label_created", "in_transit", "out_for_delivery", "delivered", "exception", "lost"
]
FaultMode = Literal["none", "latency", "timeout", "error_5xx", "flaky"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Address(Model):
    line1: str
    line2: str | None = None
    city: str
    state: str
    postal_code: str
    country: str = "US"


class TrackingEvent(Model):
    status: TrackingStatus
    at: datetime
    location: str | None = None
    note: str | None = None


class Tracking(Model):
    tracking_number: str
    carrier: Carrier
    status: TrackingStatus
    last_scan_at: datetime | None = None
    delivered_at: datetime | None = None
    events: list[TrackingEvent] = []


class LabelCreate(Model):
    carrier: Carrier
    reference: str
    to: Address


class Label(Model):
    tracking_number: str
    carrier: Carrier
    status: Literal["label_created"] = "label_created"


class TrackingUpsert(Model):
    carrier: Carrier
    status: TrackingStatus
    last_scan_at: datetime | None = None
    delivered_at: datetime | None = None
    events: list[TrackingEvent] = []


class TrackingBulkItem(TrackingUpsert):
    tracking_number: str
    reference: str | None = None


class TrackingBulk(Model):
    items: list[TrackingBulkItem] = Field(max_length=5000)


class BulkResult(Model):
    count: int


class FaultConfig(Model):
    mode: FaultMode = "none"
    rate: float = Field(default=0.0, ge=0.0, le=1.0)
    latency_ms: int = Field(default=0, ge=0, le=60_000)
