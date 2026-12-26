"""Typed shape of tenants/<id>/tenant.yaml and tenants/_shared/carriers.yaml (docs/RULES.md §8)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..models import Intent, ToolName

RULE_ID_PATTERN = r"^[a-z][a-z0-9_]*$"
SOURCE_PATTERN = r"^[A-Za-z0-9_./-]+#[a-z0-9-]+$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RuleSpec(_Strict):
    id: str = Field(pattern=RULE_ID_PATTERN)
    if_: dict[str, Any] = Field(alias="if", min_length=1)
    source: str = Field(pattern=SOURCE_PATTERN)


class ToolRules(_Strict):
    block: list[RuleSpec] = []
    require_approval: list[RuleSpec] = []

    @model_validator(mode="after")
    def _unique_ids(self) -> ToolRules:
        ids = [r.id for r in (*self.block, *self.require_approval)]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate rule id(s): {dupes}")
        return self


class IntentSpec(_Strict):
    allowed_tools: list[ToolName] = []
    rules: dict[ToolName, ToolRules] = {}

    @model_validator(mode="after")
    def _rules_only_for_allowed(self) -> IntentSpec:
        extra = sorted(set(self.rules) - set(self.allowed_tools))
        if extra:
            raise ValueError(f"rules defined for tools not in allowed_tools: {extra}")
        return self


class CaseLimits(_Strict):
    max_actions: int = Field(ge=1)
    max_refund_total: Decimal = Field(ge=0)
    min_confidence: float = Field(ge=0, le=1)
    min_passage_score: float = Field(ge=0, le=1)


class TenantConfig(_Strict):
    tenant_id: str = Field(pattern=r"^[a-z0-9-]+$")
    display_name: str
    currency: str = "USD"
    case_limits: CaseLimits
    tool_defaults: dict[ToolName, ToolRules] = {}
    intents: dict[Intent, IntentSpec]

    @model_validator(mode="after")
    def _no_other_intent(self) -> TenantConfig:
        if "other" in self.intents:
            raise ValueError("'other' is routed to human review by the pipeline; do not configure it")
        return self


class TransitDays(_Strict):
    min: int = Field(ge=0)
    max: int = Field(ge=0)


class CarrierConfig(_Strict):
    display_name: str
    service_level: str
    transit_days: TransitDays
    lost_after_days_without_scan: int = Field(ge=1)
    delivery_investigation_hours: int = Field(ge=0)
    claim_window_days: int = Field(ge=1)
    liability_cap: Decimal = Field(ge=0)
    source: str = Field(pattern=SOURCE_PATTERN)
