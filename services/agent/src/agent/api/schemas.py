"""agent-service public API shapes. Source of truth: docs/API.md §4."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models import Evidence, ExtractedRequest, GuardDecision, HumanReviewReason, Intent, Passage, ToolName

CaseStatus = Literal[
    "processing", "human_review", "waiting_customer", "pending_approval",
    "resolved", "blocked", "rejected", "failed",
]
ReviewStatus = Literal["none", "pending", "approved", "rejected"]
ExecStatus = Literal["not_run", "succeeded", "failed", "skipped"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- Chat ----------

class ChatMessage(Model):
    role: Literal["customer", "agent"]
    content: str


class ChatRequest(Model):
    tenant_id: str = Field(min_length=1)
    customer_id: str = Field(min_length=1)
    message: str = Field(min_length=1, max_length=4000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=50)
    evidence: Evidence = Evidence()
    parent_case_id: str | None = None


class ActionView(Model):
    seq: int
    tool: ToolName
    intent: Intent
    args: dict[str, Any]
    citation_ids: list[str] = []
    reason: str
    guard: GuardDecision
    review_status: ReviewStatus = "none"
    exec_status: ExecStatus = "not_run"
    result: dict[str, Any] | None = None


class ChatResponse(Model):
    case_id: str
    status: CaseStatus
    reply: str
    needs_more_info: list[str] = []
    actions: list[ActionView] = []


# ---------- Cases ----------

class CaseSummary(Model):
    id: str
    tenant_id: str
    customer_id: str
    status: CaseStatus
    message: str
    decision: Literal["ALLOW", "NEEDS_APPROVAL", "BLOCK"] | None = None
    created_at: datetime
    updated_at: datetime


class CaseDetail(CaseSummary):
    parent_case_id: str | None = None
    evidence: Evidence = Evidence()
    extracted: ExtractedRequest | None = None
    human_review_reason: HumanReviewReason | None = None
    passages: list[Passage] = []
    actions: list[ActionView] = []
    needs_more_info: list[str] = []
    reply: str | None = None


class ReviewRequest(Model):
    decision: Literal["approve", "reject", "plan_anyway"]
    reviewer: str = Field(min_length=1, max_length=100)
    reason: str | None = Field(default=None, max_length=2000)


# ---------- Tenants / proxies ----------

class TenantInfo(Model):
    tenant_id: str
    display_name: str


class CustomerView(BaseModel):
    """Proxied from business-api; extra fields tolerated."""

    model_config = ConfigDict(extra="allow")
    id: str
    name: str
    email: str


class OrderSummaryView(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: int
    placed_at: datetime
    status: str
    total: str
    item_names: list[str]
    shipment_status: str
