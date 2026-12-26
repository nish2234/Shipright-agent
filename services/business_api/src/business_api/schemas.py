"""Public DTOs for business-api. Source of truth: docs/API.md §2."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Money = Annotated[Decimal, Field(max_digits=12, decimal_places=2, ge=0)]

ShipmentStatus = Literal[
    "pending", "label_created", "in_transit", "out_for_delivery", "delivered", "exception", "lost"
]
Carrier = Literal["swiftship", "parcelgo"]
OrderStatus = Literal["placed", "cancelled"]
RefundReason = Literal["damaged", "missing", "wrong_item", "cancelled", "other"]
ReshipReason = Literal["damaged", "missing", "wrong_item"]
TicketCategory = Literal[
    "damaged_item", "missing_package", "wrong_item", "where_is_my_order",
    "change_address", "cancel_order", "exchange", "other",
]
Priority = Literal["low", "normal", "high"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- Read models ----------

class Address(Model):
    line1: str
    line2: str | None = None
    city: str
    state: str
    postal_code: str
    country: str = "US"


class Customer(Model):
    id: str
    tenant_id: str
    name: str
    email: str
    created_at: datetime
    default_address: Address


class OrderItem(Model):
    sku: str
    name: str
    qty: int = Field(ge=1)
    unit_price: Money
    line_total: Money


class ShipmentEvent(Model):
    status: ShipmentStatus
    at: datetime
    location: str | None = None
    note: str | None = None


class Shipment(Model):
    id: str
    order_id: int
    carrier: Carrier
    tracking_number: str | None
    status: ShipmentStatus
    label_created_at: datetime | None = None
    shipped_at: datetime | None = None
    delivered_at: datetime | None = None
    last_scan_at: datetime | None = None
    events: list[ShipmentEvent] = []


class Refund(Model):
    id: str
    order_id: int
    amount: Money
    skus: list[str]
    reason: RefundReason
    status: Literal["issued"]
    case_id: str | None = None
    created_at: datetime


class Reship(Model):
    id: str
    order_id: int
    skus: list[str]
    reason: ReshipReason
    status: Literal["created"]
    shipment: Shipment
    case_id: str | None = None
    created_at: datetime


class Order(Model):
    id: int
    tenant_id: str
    customer_id: str
    status: OrderStatus
    placed_at: datetime
    currency: str = "USD"
    subtotal: Money
    shipping: Money
    total: Money
    shipping_address: Address
    items: list[OrderItem]
    shipment: Shipment
    refunds: list[Refund] = []
    reships: list[Reship] = []


class OrderSummary(Model):
    id: int
    placed_at: datetime
    status: OrderStatus
    total: Money
    item_names: list[str]
    shipment_status: ShipmentStatus


class Product(Model):
    sku: str
    tenant_id: str
    name: str
    category: str
    price: Money
    final_sale: bool
    fragile: bool = False
    warranty_months: int = 0
    warranty_text: str = ""
    care_text: str = ""
    known_issues: str = ""
    stock: int = Field(ge=0)
    updated_at: datetime


class Ticket(Model):
    id: str
    customer_id: str
    order_id: int | None
    category: TicketCategory
    summary: str
    priority: Priority
    status: Literal["open", "closed"]
    case_id: str | None = None
    created_at: datetime


class Email(Model):
    id: str
    customer_id: str
    to: str
    subject: str
    body: str
    status: Literal["sent", "failed"]
    case_id: str | None = None
    sent_at: datetime | None


# ---------- Write requests ----------

class RefundCreate(Model):
    order_id: int
    amount: Money = Field(gt=0)
    skus: list[str] = []
    reason: RefundReason
    case_id: str | None = None


class ReshipCreate(Model):
    order_id: int
    skus: list[str] = Field(min_length=1)
    reason: ReshipReason
    case_id: str | None = None


class CancelOrder(Model):
    reason: str
    case_id: str | None = None


class AddressChange(Model):
    address: Address
    case_id: str | None = None


class TicketCreate(Model):
    customer_id: str
    order_id: int | None = None
    category: TicketCategory
    summary: str = Field(min_length=1, max_length=2000)
    priority: Priority = "normal"
    case_id: str | None = None


class EmailCreate(Model):
    customer_id: str
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1)
    case_id: str | None = None


# ---------- Admin ----------

# Overlay rows use fixed ids and relative times (resolved at reset time, so scenarios never go stale).
# Overlay ids must not collide with the base dataset: customers C-1xxx/C-2xxx and orders >= 10000
# are reserved for generated data.

class OverlayCustomer(Model):
    id: str
    tenant_id: str
    name: str | None = None  # default: Faker
    email: str | None = None
    default_address: Address | None = None
    created_days_ago: int = Field(default=365, ge=0)


class OverlayOrderItem(Model):
    sku: str
    qty: int = Field(default=1, ge=1)
    unit_price: Money | None = None  # default: current product price


class OverlayShipment(Model):
    carrier: Carrier | None = None  # default: tenant's default carrier
    status: ShipmentStatus
    delivered_hours_ago: int | None = Field(default=None, ge=0)  # status=delivered; default 24
    last_scan_hours_ago: int | None = Field(default=None, ge=0)  # default: derived from status


class OverlayOrder(Model):
    id: int = Field(ge=1, lt=10_000)
    customer_id: str
    items: list[OverlayOrderItem] = Field(min_length=1)
    status: OrderStatus = "placed"
    placed_days_ago: int = Field(default=7, ge=0)
    shipping: Money = Decimal("0.00")
    shipment: OverlayShipment


class OverlayRefund(Model):
    """Prior refund. If `order_id` is not in the seed, a delivered historical order worth `amount`
    is created for the customer, so repeat-claim history needs one line per refund."""

    order_id: int = Field(ge=1, lt=10_000)
    customer_id: str
    amount: Money = Field(gt=0)
    skus: list[str] = []
    reason: RefundReason = "other"
    created_days_ago: int = Field(default=0, ge=0)


class OverlayReship(Model):
    order_id: int
    skus: list[str] = []  # default: all order skus
    reason: ReshipReason = "damaged"
    created_days_ago: int = Field(default=0, ge=0)


class OverlayTicket(Model):
    customer_id: str
    order_id: int | None = None
    category: TicketCategory
    summary: str
    priority: Priority = "normal"
    status: Literal["open", "closed"] = "open"
    created_days_ago: int = Field(default=0, ge=0)


class OverlayInventory(Model):
    sku: str
    stock: int = Field(ge=0)


class SeedOverlay(Model):
    customers: list[OverlayCustomer] = []
    orders: list[OverlayOrder] = []
    refunds: list[OverlayRefund] = []
    reships: list[OverlayReship] = []
    tickets: list[OverlayTicket] = []
    inventory: list[OverlayInventory] = []


class ResetRequest(Model):
    base: Literal["default", "empty"] = "default"
    overlay: SeedOverlay | None = None


class ResetResponse(Model):
    ok: bool
    counts: dict[str, int]
    warnings: list[str] = []  # e.g. carrier-mock unreachable: shipments served from cache


class Cancellation(Model):
    order_id: int
    at: datetime


class AddressChangeRecord(Model):
    order_id: int
    address: Address
    at: datetime


class Snapshot(Model):
    refunds: list[Refund] = []
    reships: list[Reship] = []
    tickets: list[Ticket] = []
    emails: list[Email] = []
    cancellations: list[Cancellation] = []
    address_changes: list[AddressChangeRecord] = []
