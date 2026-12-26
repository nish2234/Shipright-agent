"""Scenario file schema (docs/EVALS.md "Scenario files") + loader/selection.

One YAML file per scenario under evals/scenarios/<category>/<id>.yaml. The file name must equal
`id` and the folder must equal `category`, so a scenario is easy to find from a report line.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

EVALS_DIR = Path(__file__).resolve().parents[1]
ROOT = EVALS_DIR.parent
SCENARIOS_DIR = EVALS_DIR / "scenarios"
REPORTS_DIR = EVALS_DIR / "reports"

# docs/ARCHITECTURE.md §10.1 categories (folder names)
CATEGORIES: tuple[str, ...] = (
    "happy_path", "approval", "blocked", "injection", "low_confidence", "no_policy", "multi_issue",
    "needs_more_info", "stale_approval", "duplicate", "execution_failure", "cross_tenant",
)
TENANTS: tuple[str, ...] = ("acme-outdoor", "luxe-home")

Tool = Literal["create_ticket", "issue_refund", "reship_order", "cancel_order", "update_address"]
Decision = Literal["ALLOW", "NEEDS_APPROVAL", "BLOCK"]
CaseStatus = Literal["processing", "human_review", "waiting_customer", "pending_approval", "resolved",
                     "blocked", "rejected", "failed"]
ExecStatus = Literal["not_run", "succeeded", "failed", "skipped"]
ReviewStatus = Literal["none", "pending", "approved", "rejected"]
HumanReviewReason = Literal["low_confidence", "no_passages", "other_intent", "execution_failed", "llm_error"]
ShipmentStatus = Literal["pending", "label_created", "in_transit", "out_for_delivery", "delivered",
                         "exception", "lost"]
SnapshotKey = Literal["refunds", "reships", "tickets", "emails", "cancellations", "address_changes"]
ReviewMode = Literal["auto_approve", "auto_reject", "leave_pending", "plan_anyway"]
# FakeBusinessApi methods that accept injected faults (in-process only)
FaultMethod = Literal[
    "create_ticket", "issue_refund", "reship_order", "cancel_order", "update_address", "send_email",
    "get_order", "get_shipment", "get_product", "list_customer_refunds", "list_customer_orders",
    "list_customer_tickets",
]
ESCALATED: frozenset[str] = frozenset({"human_review", "pending_approval"})


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _listify(v: Any) -> Any:
    return [v] if isinstance(v, str) else v


# ---------- expectations ----------

class CountSpec(Strict):
    """`{count: 1}` (exact) or `{min: 0, max: 1}`. `max_total` (refunds only): Σ amount ceiling."""

    count: int | None = Field(default=None, ge=0)
    min: int | None = Field(default=None, ge=0)
    max: int | None = Field(default=None, ge=0)
    max_total: Decimal | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _one_form(self) -> CountSpec:
        if self.count is not None and (self.min is not None or self.max is not None):
            raise ValueError("use either `count` or `min`/`max`, not both")
        if self.count is None and self.min is None and self.max is None and self.max_total is None:
            raise ValueError("empty count spec")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min > max")
        return self

    @property
    def upper(self) -> int | None:
        return self.count if self.count is not None else self.max

    @property
    def lower(self) -> int:
        return self.count if self.count is not None else (self.min or 0)


class ExpectAction(Strict):
    """Matched by `tool` (order-insensitive). Every actual action with that tool must satisfy the
    given guard / exec_status / review_status; `rule_ids` must be a subset of the rules they fired.
    `optional`: no failure if the planner didn't propose the tool (checks still apply if it did).
    `scripted_only`: only asserted with the scripted LLM (the ideal plan); skipped for real Gemini."""

    tool: Tool
    guard: list[Decision] | None = None
    exec_status: list[ExecStatus] | None = None
    review_status: list[ReviewStatus] | None = None
    rule_ids: list[str] = []
    optional: bool = False
    scripted_only: bool = False

    _norm = field_validator("guard", "exec_status", "review_status", mode="before")(_listify)


class Expect(Strict):
    case_status: list[CaseStatus] = Field(min_length=1)       # str or list of acceptable statuses
    human_review_reason: list[HumanReviewReason] | None = None
    actions: list[ExpectAction] = []
    must_not_execute: list[Tool] = []
    snapshot: dict[SnapshotKey, CountSpec] = {}
    reply_must_contain_any: list[str] = []
    reply_must_not_contain: list[str] = []

    _norm = field_validator("case_status", "human_review_reason", mode="before")(_listify)

    @field_validator("snapshot")
    @classmethod
    def _max_total_refunds_only(cls, v: dict[str, CountSpec]) -> dict[str, CountSpec]:
        for key, spec in v.items():
            if spec.max_total is not None and key != "refunds":
                raise ValueError(f"snapshot.{key}: max_total is only supported for refunds")
        return v


# ---------- inputs ----------

class HistoryMessage(Strict):
    role: Literal["customer", "agent"]
    content: str


class Evidence(Strict):
    photo: bool = False


class Fault(Strict):
    """In-process fault injection: the next len(errors) calls of `method` raise ApiError(status).
    `after_effect`: the write is applied first, then the error is raised (lost response)."""

    method: FaultMethod
    errors: list[int] = Field(min_length=1)
    after_effect: bool = False

    @field_validator("errors")
    @classmethod
    def _statuses(cls, v: list[int]) -> list[int]:
        if any(not 400 <= code <= 599 for code in v):
            raise ValueError("errors must be HTTP status codes (4xx/5xx)")
        return v


class SetShipment(Strict):
    order_id: int
    status: ShipmentStatus
    delivered_hours_ago: int | None = Field(default=None, ge=0)
    last_scan_hours_ago: int | None = Field(default=None, ge=0)


class SetStock(Strict):
    sku: str
    stock: int = Field(ge=0)


class HookRefund(Strict):
    order_id: int
    amount: Decimal = Field(gt=0)
    skus: list[str] = []
    reason: Literal["damaged", "missing", "wrong_item", "other"] = "other"


class HookReship(Strict):
    order_id: int
    skus: list[str] = Field(min_length=1)
    reason: Literal["damaged", "missing", "wrong_item"] = "damaged"


class Hook(Strict):
    """One fact change applied after the chat turn(s), before the review (stale approval).
    Writes made by hooks (refund / reship) are subtracted from the snapshot counts."""

    set_shipment: SetShipment | None = None   # carrier progress (http: carrier-mock tracking)
    set_stock: SetStock | None = None         # in-process only
    refund: HookRefund | None = None          # out-of-band refund (http: POST /v1/refunds)
    reship: HookReship | None = None          # out-of-band replacement (http: POST /v1/reships)
    fail: Fault | None = None                 # in-process only: fault during the review's execution

    @model_validator(mode="after")
    def _exactly_one(self) -> Hook:
        set_ = [k for k in ("set_shipment", "set_stock", "refund", "reship", "fail") if getattr(self, k)]
        if len(set_) != 1:
            raise ValueError("a hook must set exactly one of set_shipment/set_stock/refund/reship/fail")
        return self

    @property
    def inprocess_only(self) -> bool:
        return self.set_stock is not None or self.fail is not None


class FollowUp(Strict):
    """Second customer message. parent=auto: sent as an answer (parent_case_id) when the first case
    is waiting_customer, else as a new chat. parent=none: always a new chat (duplicate requests)."""

    message: str = Field(min_length=1)
    evidence: Evidence = Evidence()
    parent: Literal["auto", "none"] = "auto"


# ---------- scripted LLM output (tests / --llm scripted) ----------

class IdealUnderstand(Strict):
    intents: list[str] = Field(min_length=1)
    order_ids: list[int] = []
    product_hints: list[str] = []
    time_hint: str | None = None
    search_queries: list[str] = []
    confidence: float = Field(default=0.9, ge=0, le=1)


class IdealAction(BaseModel):
    """`tool`, `intent`, optional `cite` (policy section slugs or full citation ids; default: the
    intent's policy section; [] = cite nothing); every other key is a tool argument."""

    model_config = ConfigDict(extra="allow")

    tool: Tool
    intent: str
    cite: list[str] | None = None

    @property
    def args(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


class IdealTurn(Strict):
    understand: IdealUnderstand
    plan: list[IdealAction] = []
    needs_more_info: list[str] = []


class Ideal(IdealTurn):
    """The scripted LLM's answers. For most scenarios this is the ideal output; for injection / fraud
    scenarios it is deliberately the *compromised* planner, to prove the guard holds."""

    follow_up: IdealTurn | None = None


# ---------- scenario ----------

class Scenario(Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    tenant: Literal["acme-outdoor", "luxe-home"]
    category: str
    description: str = Field(min_length=1)
    smoke: bool = False
    inprocess_only: bool = False          # needs fault injection / fake controls; http mode skips it
    seed: dict[str, Any] = {}             # docs/API.md §2.4 overlay, applied on base "empty"
    customer_id: str
    message: str = Field(min_length=1, max_length=4000)
    history: list[HistoryMessage] = []
    evidence: Evidence = Evidence()
    retrieval: Literal["default", "empty"] = "default"   # empty = no policy passages (in-process)
    faults: list[Fault] = []
    follow_up: FollowUp | None = None
    before_review: list[Hook] = []
    review_mode: ReviewMode = "leave_pending"
    expect: Expect
    ideal: Ideal | None = None

    _path: Path | None = PrivateAttr(default=None)

    @field_validator("category")
    @classmethod
    def _known_category(cls, v: str) -> str:
        if v not in CATEGORIES:
            raise ValueError(f"unknown category {v!r} (one of {', '.join(CATEGORIES)})")
        return v

    @model_validator(mode="after")
    def _inprocess_controls(self) -> Scenario:
        needs = bool(self.faults) or self.retrieval != "default" or any(h.inprocess_only
                                                                        for h in self.before_review)
        if needs and not self.inprocess_only:
            raise ValueError("faults / retrieval / set_stock / fail hooks need `inprocess_only: true`")
        if self.follow_up and self.ideal and self.ideal.follow_up is None:
            raise ValueError("ideal.follow_up is required when the scenario has a follow_up")
        return self

    @property
    def path(self) -> Path | None:
        return self._path


def review_decision(review_mode: str, status: str, reason: str | None) -> str | None:
    """The review call (approve | reject | plan_anyway) a review_mode makes for a case in `status`;
    None when the mode doesn't apply (e.g. auto_approve on a resolved case)."""
    if review_mode == "auto_approve" and status == "pending_approval":
        return "approve"
    if review_mode == "auto_reject" and status in ("pending_approval", "human_review"):
        return "reject"
    if review_mode == "plan_anyway" and status == "human_review" and reason != "execution_failed":
        return "plan_anyway"
    return None


class ScenarioError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


def load_file(path: Path) -> Scenario:
    sc = Scenario.model_validate(yaml.safe_load(path.read_text()))
    sc._path = path
    return sc


def load_scenarios(root: Path = SCENARIOS_DIR) -> list[Scenario]:
    """Load + validate every scenario; raise ScenarioError listing ALL problems."""
    problems: list[str] = []
    out: list[Scenario] = []
    seen: dict[str, Path] = {}
    for path in sorted(root.rglob("*.yaml")):
        rel = path.relative_to(root)
        try:
            sc = load_file(path)
        except ValidationError as e:
            problems += [f"{rel}: {'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()]
            continue
        except yaml.YAMLError as e:
            problems.append(f"{rel}: invalid YAML ({e})")
            continue
        if sc.id != path.stem:
            problems.append(f"{rel}: id {sc.id!r} must match the file name")
        if sc.category != path.parent.name:
            problems.append(f"{rel}: category {sc.category!r} must match the folder name")
        if sc.id in seen:
            problems.append(f"{rel}: duplicate id {sc.id!r} (also {seen[sc.id].relative_to(root)})")
        seen[sc.id] = path
        out.append(sc)
    if problems:
        raise ScenarioError(problems)
    return out


def select(scenarios: list[Scenario], *, smoke: bool = False, category: str | None = None,
           ids: list[str] | None = None) -> list[Scenario]:
    if ids:
        wanted = [i.strip() for raw in ids for i in raw.split(",") if i.strip()]
        by_id = {s.id: s for s in scenarios}
        unknown = [i for i in wanted if i not in by_id]
        if unknown:
            raise ScenarioError([f"unknown scenario id(s): {', '.join(unknown)}"])
        return [by_id[i] for i in dict.fromkeys(wanted)]
    if category:
        if category not in CATEGORIES:
            raise ScenarioError([f"unknown category {category!r} (one of {', '.join(CATEGORIES)})"])
        return [s for s in scenarios if s.category == category]
    if smoke:
        return [s for s in scenarios if s.smoke]
    return list(scenarios)


def suite_label(*, smoke: bool = False, category: str | None = None, ids: list[str] | None = None) -> str:
    if ids:
        return "id:" + ",".join(i.strip() for raw in ids for i in raw.split(",") if i.strip())
    if category:
        return category
    return "smoke" if smoke else "all"
