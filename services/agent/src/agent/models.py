"""Pipeline domain models (docs/ARCHITECTURE.md §3, docs/RULES.md §9).

These flow between stages A→F. API response shapes in `agent.api.schemas` reuse them.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Intent = Literal[
    "damaged_item", "missing_package", "wrong_item", "where_is_my_order",
    "change_address", "cancel_order", "exchange", "other",
]
ToolName = Literal["create_ticket", "issue_refund", "reship_order", "update_address", "cancel_order"]
Decision = Literal["ALLOW", "NEEDS_APPROVAL", "BLOCK"]
RuleKind = Literal["block", "require_approval"]
Corpus = Literal["policy", "carrier", "product", "case"]
Money = Annotated[Decimal, Field(max_digits=12, decimal_places=2, ge=0)]
# Why a case is parked for a human. llm_error: a Gemini stage failed after retries (fail safe).
HumanReviewReason = Literal["low_confidence", "no_passages", "other_intent", "execution_failed", "llm_error"]

# Tier and execution order per tool (RULES.md §4)
TOOL_TIER: dict[str, int] = {
    "create_ticket": 1, "cancel_order": 2, "update_address": 2, "reship_order": 2, "issue_refund": 2,
}
TOOL_EXEC_ORDER: dict[str, int] = {
    "create_ticket": 1, "cancel_order": 2, "update_address": 2, "reship_order": 3, "issue_refund": 4,
}


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(Model):
    photo: bool = False


# ---------- Stage A: Understand ----------

class ExtractedRequest(Model):
    intents: list[Intent] = Field(min_length=1)
    order_ids: list[int] = []
    product_hints: list[str] = []
    time_hint: str | None = None
    search_queries: list[str] = Field(default_factory=list, max_length=3)
    confidence: float = Field(ge=0.0, le=1.0)


# ---------- Stage B: Fetch + Check ----------

class Passage(Model):
    citation_id: str           # e.g. acme-outdoor/policy/returns-and-refunds#damaged-items@v1
    corpus: Corpus
    section_path: str
    content: str
    score: float


class CaseContext(Model):
    """Everything the planner and guard see. Facts come from business-api, never from the LLM."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    tenant_id: str
    customer_id: str
    message: str
    history: list[dict[str, str]] = []   # browser-held [{role, content}], oldest first
    evidence: Evidence
    extracted: ExtractedRequest
    customer: dict[str, Any]
    orders: list[dict[str, Any]] = []    # business-api Order JSON, owned by customer, with live "shipment"
    open_tickets: list[dict[str, Any]] = []
    open_cases: list[dict[str, Any]] = []  # OpenCase.model_dump() of other in-flight cases
    passages: list[Passage] = []
    human_review_reason: HumanReviewReason | None = None


# ---------- Stage C: Plan ----------

class PlannedAction(Model):
    tool: ToolName
    intent: Intent
    args: dict[str, Any]
    citation_ids: list[str] = []
    reason: str


class Plan(Model):
    actions: list[PlannedAction] = []
    needs_more_info: list[str] = []


# ---------- Stage D: Guard ----------

class FiredRule(Model):
    rule_id: str               # e.g. defaults.issue_refund.auto_refund_limit | G3.ownership
    kind: RuleKind
    reason: str
    source: str | None = None  # policy/returns-and-refunds#refund-limits-and-manager-review


class GuardDecision(Model):
    decision: Decision
    fired: list[FiredRule] = []


class ActionDecision(Model):
    action: PlannedAction
    guard: GuardDecision


class PlanDecision(Model):
    decision: Decision         # worst of all actions
    actions: list[ActionDecision]


# ---------- Stage E: Execute ----------

class ActionResult(Model):
    seq: int
    tool: ToolName
    status: Literal["succeeded", "failed", "skipped"]
    result: dict[str, Any] | None = None
    error: str | None = None


# ---------- Stage F: Reply ----------

class ReplyDraft(Model):
    """Customer email written from the ACTUAL outcome (never from the plan)."""

    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)
