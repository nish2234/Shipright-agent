"""Write-tool argument schemas (docs/RULES.md §4). Used by guard check G1.schema."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models import Intent


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Address(_Args):
    line1: str = Field(min_length=1)
    line2: str | None = None
    city: str = Field(min_length=1)
    state: str = Field(min_length=1)
    postal_code: str = Field(min_length=1)
    country: str = "US"


class CreateTicketArgs(_Args):
    order_id: int | None = None
    category: Intent
    summary: str = Field(min_length=1, max_length=2000)
    priority: Literal["low", "normal", "high"] = "normal"


class CancelOrderArgs(_Args):
    order_id: int
    reason: str = Field(min_length=1)


class UpdateAddressArgs(_Args):
    order_id: int
    new_address: Address


class ReshipOrderArgs(_Args):
    order_id: int
    skus: list[str] = Field(min_length=1)
    reason: Literal["damaged", "missing", "wrong_item"]


class IssueRefundArgs(_Args):
    order_id: int
    amount: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    skus: list[str] = []
    reason: Literal["damaged", "missing", "wrong_item", "other"]


TOOL_ARGS: dict[str, type[_Args]] = {
    "create_ticket": CreateTicketArgs,
    "cancel_order": CancelOrderArgs,
    "update_address": UpdateAddressArgs,
    "reship_order": ReshipOrderArgs,
    "issue_refund": IssueRefundArgs,
}

# Tools whose args must reference an order owned by the customer (G3). create_ticket: only if given.
ORDER_REQUIRED = {"cancel_order", "update_address", "reship_order", "issue_refund"}
