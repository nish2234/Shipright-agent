"""LLM-facing output DTOs (Gemini `response_schema`s) for stages A, C and F.

Gemini structured output supports only a subset of JSON Schema: no open dicts /
additionalProperties, no unions beyond Optional, no Decimal. So these stay flat and simple, and
the stages convert them into the strict domain models in `agent.models`:

- `UnderstandOut` → `ExtractedRequest` (stages/understand.py)
- `PlanOut`       → `Plan`             (stages/plan.py; `args_json` is parsed there)
- `ReplyOut`      → `ReplyDraft`       (stages/reply.py)
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ..models import Intent, ToolName


class UnderstandOut(BaseModel):
    intents: list[str] = Field(description="One or more of the allowed intents.")
    order_ids: list[int] = Field(default_factory=list,
                                 description="Order numbers literally stated by the customer.")
    product_hints: list[str] = Field(default_factory=list)
    time_hint: str | None = None
    search_queries: list[str] = Field(default_factory=list,
                                      description="Up to 3 short knowledge-base queries.")
    confidence: float = Field(description="0.0-1.0")


class PlanActionOut(BaseModel):
    tool: ToolName
    intent: Intent
    args_json: str = Field(description="The tool arguments as a JSON object encoded in a string.")
    citation_ids: list[str] = Field(default_factory=list)
    reason: str


class PlanOut(BaseModel):
    actions: list[PlanActionOut] = Field(default_factory=list)
    needs_more_info: list[str] = Field(default_factory=list)


class ReplyOut(BaseModel):
    subject: str
    body: str


STAGE_SCHEMAS: dict[str, type[BaseModel]] = {
    "understand": UnderstandOut,
    "plan": PlanOut,
    "reply": ReplyOut,
}
