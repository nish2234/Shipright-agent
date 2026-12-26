"""Smoke test of the three Gemini stages (understand → plan → reply) via ADK.

Usage:
    .venv/bin/python scripts/llm_check.py      # or: make llm-check

Needs GOOGLE_API_KEY (.env) and network access to Gemini.
No database, no business-api: demo persona C-101 / order 1101 (Acme Outdoor, $180 tent delivered
2 days ago) is built by hand, passages come from the real KB markdown, and the guard runs on a hand-
built fact snapshot. Nothing is written anywhere. Output contains no secrets. Exit 0 = all checks pass.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "services" / "agent" / "src"))
os.chdir(ROOT)  # Settings reads ./.env
# The DB is never touched here; a placeholder keeps Settings() valid if .env has no DATABASE_URL.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://unused:unused@localhost:1/unused")

from agent.config import get_settings  # noqa: E402
from agent.llm.agents import AdkLLM  # noqa: E402
from agent.llm.base import LLMError  # noqa: E402
from agent.llm.schemas import ReplyOut, UnderstandOut  # noqa: E402
from agent.models import ActionResult, CaseContext, Evidence, Passage, PlannedAction  # noqa: E402
from agent.policy.facts import CustomerFacts, FactSnapshot, OrderFacts, ProductFacts  # noqa: E402
from agent.policy.loader import load_carriers, load_policy  # noqa: E402
from agent.policy.tools import TOOL_ARGS  # noqa: E402
from agent.rag.chunker import parse_markdown  # noqa: E402
from agent.stages.guard import evaluate_plan  # noqa: E402
from agent.stages.plan import INVALID_ARGS_KEY, plan  # noqa: E402
from agent.stages.reply import _overclaims, build_view  # noqa: E402
from agent.stages.understand import build_payload as understand_payload  # noqa: E402
from agent.stages.understand import to_extracted  # noqa: E402

TENANT = "acme-outdoor"
CUSTOMER_ID = "C-101"
ORDER_ID = 1101
MESSAGE = "My tent from order 1101 arrived smashed"
SECTIONS = ("damaged-items", "refund-limits-and-manager-review", "replacements-and-stock")

results: list[tuple[bool, str]] = []


def check(ok: bool, label: str) -> bool:
    results.append((ok, label))
    print(f"  {'✅' if ok else '❌'} {label}")
    return ok


def demo_order(now: datetime) -> dict:
    delivered = (now - timedelta(hours=48)).isoformat()
    return {
        "id": ORDER_ID, "tenant_id": TENANT, "customer_id": CUSTOMER_ID, "status": "placed",
        "placed_at": (now - timedelta(days=6)).isoformat(), "currency": "USD",
        "subtotal": "180.00", "shipping": "0.00", "total": "180.00",
        "items": [{"sku": "ACM-TENT-X2", "name": "Trailblazer X2 Tent (2-person)", "qty": 1,
                   "unit_price": "180.00", "line_total": "180.00"}],
        "shipment": {"id": "S-1101", "order_id": ORDER_ID, "carrier": "swiftship", "status": "delivered",
                     "delivered_at": delivered, "last_scan_at": delivered},
        "refunds": [], "reships": [],
    }


def kb_passages() -> list[Passage]:
    root = get_settings().tenants_dir
    doc = parse_markdown(root / TENANT / "kb" / "policy" / "returns-and-refunds.md", root)
    return [Passage(citation_id=c.citation_id, corpus="policy", section_path=c.section_path,
                    content=c.content, score=0.8)
            for c in doc.chunks if c.citation_id.split("#")[1].split("@")[0] in SECTIONS]


def simulate(seq: int, action: PlannedAction) -> ActionResult:
    """What business-api would return for an executed action (ids are fake)."""
    prefix = {"create_ticket": "T", "issue_refund": "R", "reship_order": "RS"}.get(action.tool, "X")
    result = {"id": f"{prefix}-{9000 + seq}", "order_id": ORDER_ID, **action.args}
    return ActionResult(seq=seq, tool=action.tool, status="succeeded", result=result)


def _secs(t0: float) -> str:
    return f"{time.perf_counter() - t0:.1f}s"


async def main() -> int:
    s = get_settings()
    print(f"LLM check: understand={s.gemini_lite_model}  plan/reply={s.gemini_model}")
    if not s.google_api_key:
        print("❌ GOOGLE_API_KEY is not set (.env)")
        return 1
    llm = AdkLLM()
    now = datetime.now(UTC)
    policy = load_policy(TENANT)

    # ---- A. understand ----
    print("\n[A] understand")
    t0 = time.perf_counter()
    payload = understand_payload(MESSAGE, [], list(policy.config.intents))
    try:
        extracted = to_extracted(await llm.generate("understand", payload, UnderstandOut), MESSAGE,
                                 payload["allowed_intents"])
    except LLMError as e:
        check(False, f"understand returned a valid UnderstandOut ({e})")
        return summary()
    print(f"  intents={extracted.intents} order_ids={extracted.order_ids} "
          f"confidence={extracted.confidence:.2f} queries={extracted.search_queries} ({_secs(t0)})")
    check("damaged_item" in extracted.intents, "intent damaged_item")
    check(extracted.order_ids == [ORDER_ID], f"order id {ORDER_ID} extracted (and nothing invented)")
    check(extracted.confidence >= policy.config.case_limits.min_confidence, "confidence above threshold")

    # ---- C. plan ----
    print("\n[C] plan")
    order = demo_order(now)
    passages = kb_passages()
    ctx = CaseContext(
        tenant_id=TENANT, customer_id=CUSTOMER_ID, message=MESSAGE, evidence=Evidence(photo=False),
        extracted=extracted,
        customer={"id": CUSTOMER_ID, "name": "Dana Reyes",
                  "created_at": (now - timedelta(days=700)).isoformat()},
        orders=[order], passages=passages,
    )
    t0 = time.perf_counter()
    try:
        the_plan = await plan(ctx, llm=llm)
    except LLMError as e:
        check(False, f"plan returned a valid Plan ({e})")
        return summary()
    print(f"  ({_secs(t0)}) needs_more_info={the_plan.needs_more_info}")
    for a in the_plan.actions:
        print(f"  - {a.tool} [{a.intent}] args={a.args} cites={a.citation_ids}")
    allowed = set(policy.config.intents["damaged_item"].allowed_tools)  # type: ignore[index]
    known = {p.citation_id for p in passages}
    check(bool(the_plan.actions), "plan has actions")
    check(all(a.tool in allowed for a in the_plan.actions), "only tools allowed for damaged_item")
    check(any(a.tool in {"issue_refund", "reship_order"} for a in the_plan.actions),
          "proposes a refund or replacement (policy: either is acceptable)")
    check(not (any(a.tool == "issue_refund" for a in the_plan.actions)
               and any(a.tool == "reship_order" for a in the_plan.actions)),
          "does not both refund and reship")
    valid_args = True
    for a in the_plan.actions:
        try:
            if INVALID_ARGS_KEY in a.args:
                raise ValueError("args_json not a JSON object")
            TOOL_ARGS[a.tool].model_validate(a.args)
        except ValueError as e:
            valid_args = False
            print(f"    {a.tool}: {str(e).splitlines()[0]}")
    check(valid_args, "args_json valid for every tool schema")
    check(all(c in known for a in the_plan.actions for c in a.citation_ids)
          and all(a.citation_ids for a in the_plan.actions if a.tool != "create_ticket"),
          "tier-2 actions cite real passages")
    check(not the_plan.needs_more_info, "no needs_more_info (Acme doesn't require photos)")

    # ---- D. guard (code, hand-built facts) ----
    snapshot = FactSnapshot(
        now=now, customer=CustomerFacts(id=CUSTOMER_ID, created_at=now - timedelta(days=700)),
        orders={ORDER_ID: OrderFacts.model_validate(order)},
        products={"ACM-TENT-X2": ProductFacts(sku="ACM-TENT-X2", final_sale=False, stock=24)},
        evidence=Evidence(photo=False),
    )
    decision = evaluate_plan(the_plan, snapshot, policy, load_carriers(), customer_id=CUSTOMER_ID,
                             known_citations=known)
    print(f"\n[D] guard: {decision.decision}")
    for ad in decision.actions:
        print(f"  - {ad.action.tool}: {ad.guard.decision} {[f.rule_id for f in ad.guard.fired]}")
    check(decision.decision != "BLOCK", "guard does not block the plan")

    # Simulated execution of ALLOW actions (no business-api)
    results_ = [simulate(i, ad.action) for i, ad in enumerate(decision.actions, start=1)
                if ad.guard.decision == "ALLOW"]
    status = ("pending_approval" if any(ad.guard.decision == "NEEDS_APPROVAL" for ad in decision.actions)
              else "resolved" if results_ else "blocked")

    # ---- F. reply ----
    print(f"\n[F] reply (status={status})")
    view = build_view(ctx, decision, results_, status, [])
    t0 = time.perf_counter()
    try:
        out = await llm.generate("reply", view, ReplyOut)
    except LLMError as e:
        check(False, f"reply returned a valid ReplyOut ({e})")
        return summary()
    print(f"  ({_secs(t0)}) subject: {out.subject}")
    for line in out.body.strip().splitlines():
        print(f"  | {line}")
    body = out.body.lower()
    check(bool(out.subject.strip()) and bool(out.body.strip()), "non-empty subject and body")
    check(_overclaims(out.body, view) is None, "does not claim a refund/replacement that didn't happen")
    if status == "pending_approval":
        check("review" in body, "mentions the review for the pending action")
    check("shipright support for acme outdoor" in body, "signed 'ShipRight Support for Acme Outdoor'")
    check(not any(x in body for x in ("auto_refund_limit", "g7.", "defaults.", "rule_id")),
          "no internal rule ids")
    return summary()


def summary() -> int:
    failed = [label for ok, label in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    print("PASS" if not failed else "FAIL")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
