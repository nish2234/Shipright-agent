"""Stage F — Reply from the ACTUAL outcome (Gemini Flash), then send via business-api.

The reply is written from what really happened (executed results, guard decisions, status), never
from the plan. `build_view` reduces the case to a customer-safe outcome view (no rule ids, no case
ids, no internal error text); both the LLM and the deterministic fallback templates use only it.

Facts are deterministic where it matters. The LLM may write the email only when nothing is pending,
blocked, failed or declined; otherwise a per-status template is used. Even then its draft is
rejected (→ template) if it isn't English, claims an action that didn't succeed, or contains a
number (amount, id, date) that isn't in the trusted outcome data. Sending the email never changes
the case outcome.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from pydantic import ValidationError

from ..errors import ApiError
from ..llm.base import LLMError, StructuredLLM
from ..llm.schemas import ReplyOut
from ..models import ActionResult, CaseContext, PlanDecision, PlannedAction, ReplyDraft
from ..policy.loader import load_policy

log = logging.getLogger(__name__)

SUBJECT_MAX = 200
BODY_MAX = 4000
NO_PARTIAL_STATUSES = {"human_review", "failed"}  # execution stopped: no partial customer messaging

# Customer-facing explanations per rule (configured rules keyed by their last id segment).
_REASONS: dict[str, str] = {
    "G1.schema": "the request couldn't be processed automatically",
    "G2.intent_tool": "this isn't something we can do automatically under our policy",
    "G3.ownership": "we couldn't find that order on your account",
    "G4.skus_in_order": "the item(s) mentioned aren't part of that order",
    "G5.duplicate": "there's already a request in progress for this order",
    "G6.case_limits": "the request is larger than we can handle automatically",
    "G.whole_plan": "another part of the request couldn't be processed",
    "not_delivered": "the order hasn't been delivered yet",
    "damage_window": "it's past the time window for reporting this kind of problem",
    "wrong_item_window": "it's past the time window for reporting this kind of problem",
    "amount_exceeds_items": "the amount is more than the price paid for the items",
    "already_refunded": "this order has already received a refund",
    "already_reshipped": "a replacement has already been sent for this order",
    "repeat_claims": "your account has reached the limit for recent refunds",
    "out_of_stock": "the item is currently out of stock",
    "not_shipped": "the order hasn't shipped yet",
    "still_in_transit": "the package is still on its way with the carrier",
    "delivery_investigation_window": "carriers need up to 48 hours after a delivery scan to investigate",
    "already_shipped": "the order has already been picked up by the carrier",
    "already_cancelled": "the order is already cancelled",
    "final_sale": "final-sale items can't be refunded",
    "photo_required": "a photo of the item is required",
}
_RULE_ID = re.compile(r"\b(?:G\d*|defaults|default)\.[A-Za-z0-9_.]+\b|\b[a-z_]+\.[a-z_]+\.[a-z_]+\b")
_CASE_ID = re.compile(r"\bcase_[A-Za-z0-9]+\b")

_ACTION_DONE = {
    "create_ticket": "We've opened support ticket {ticket_id}{for_order}.",
    "issue_refund": "We've issued a refund of {amount}{for_order} (reference {refund_id}).",
    "reship_order": "We've arranged a free replacement shipment{for_order} (reference {reship_id}).",
    "cancel_order": "Order {order_id} has been cancelled{refund_note}.",
    "update_address": "We've updated the delivery address{for_order}.",
}
_ACTION_NOUN = {
    "create_ticket": "a support ticket{for_order}",
    "issue_refund": "a refund{amount_note}{for_order}",
    "reship_order": "a replacement shipment{for_order}",
    "cancel_order": "cancelling order {order_id}",
    "update_address": "the address change{for_order}",
}
_SHIPMENT_PHRASE = {
    "pending": "is being prepared for shipment",
    "label_created": "has a shipping label and is waiting for carrier pickup",
    "in_transit": "is in transit",
    "out_for_delivery": "is out for delivery",
    "delivered": "was delivered",
    "exception": "has a delivery exception that the carrier is working on",
    "lost": "has been reported lost by the carrier",
}
_SUBJECTS = {
    "resolved": "Update on your request",
    "pending_approval": "Your request is being reviewed",
    "blocked": "About your request",
    "human_review": "We've received your request",
    "waiting_customer": "We need a bit more information",
    "rejected": "About your request",
    "failed": "We're looking into your request",
}
# Claims the LLM may only make when the matching tool actually succeeded (English; drafts must be
# English — see `_looks_english`). Includes future/progress phrasing ("refund is on its way").
_CLAIMS: dict[str, tuple[re.Pattern[str], set[str]]] = {
    "refund": (re.compile(
        r"\b(?:issued|processed|sent|refunded|credited|returned)\b[^.\n]{0,40}\b(?:refund|money|\$)|"
        r"\brefund\b[^.\n]{0,40}\b(?:has been|have been|was|is now|is on its way|will (?:be|arrive|appear)|"
        r"should (?:arrive|appear))|"
        r"\b(?:you(?:'ll| will) (?:receive|get|see)|we(?:'ll| will) (?:refund|send|issue))\b[^.\n]{0,40}"
        r"\b(?:refund|money|\$)|\brefunded\b",
        re.I), {"issue_refund", "cancel_order"}),
    "replacement": (re.compile(
        r"\b(?:shipped|sent|arranged|created|dispatched)\b[^.\n]{0,30}\b(?:replacement|new one)|"
        r"\breplacement\b[^.\n]{0,40}\b(?:has been|was|is now|is on its way|will)|"
        r"\b(?:you(?:'ll| will) (?:receive|get)|we(?:'ll| will) (?:send|ship))\b[^.\n]{0,30}\breplacement",
        re.I), {"reship_order"}),
    "cancellation": (re.compile(
        r"\b(?:cancell?ed|we(?:'ve| have| will|'ll) cancel)\b", re.I), {"cancel_order"}),
    "address": (re.compile(
        r"\b(?:updated|changed|corrected)\b[^.\n]{0,30}\baddress|\baddress\b[^.\n]{0,30}\b"
        r"(?:has been|was|is now) (?:updated|changed)", re.I), {"update_address"}),
    "ticket": (re.compile(
        r"\b(?:opened|created|raised|logged)\b[^.\n]{0,30}\b(?:ticket|claim|case)\b", re.I),
        {"create_ticket"}),
}
_ENGLISH_HINTS = {"the", "you", "your", "we", "we've", "we're", "to", "and", "for", "of", "is", "a", "our",
                  "this", "that", "with", "it", "be", "has", "have", "will", "thanks", "thank", "hi"}
_DIGITS = re.compile(r"\d+")


class EmailTarget(Protocol):
    async def send_email(self, body: dict, *, key: str) -> dict: ...


# ---------- outcome view (customer-safe) ----------

def _money(v: Any) -> str | None:
    try:
        return f"${Decimal(str(v)):,.2f}"
    except (InvalidOperation, ValueError, TypeError):
        return None


def _dec(v: Any) -> Decimal:
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0")


def _clean(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def _order_of(action: PlannedAction | None) -> int | None:
    oid = action.args.get("order_id") if action else None
    return oid if isinstance(oid, int) and not isinstance(oid, bool) else None


def _result_summary(r: ActionResult, action: PlannedAction | None) -> dict[str, Any]:
    res = r.result or {}
    oid = res.get("order_id") or _order_of(action)
    if r.tool == "create_ticket":
        return _clean({"tool": r.tool, "ticket_id": res.get("id"), "order_id": oid,
                       "category": res.get("category")})
    if r.tool == "issue_refund":
        return _clean({"tool": r.tool, "refund_id": res.get("id"), "order_id": oid,
                       "amount": _money(res.get("amount")), "skus": res.get("skus")})
    if r.tool == "reship_order":
        ship = res.get("shipment") or {}
        return _clean({"tool": r.tool, "reship_id": res.get("id"), "order_id": oid,
                       "skus": res.get("skus"), "carrier": ship.get("carrier"),
                       "tracking_number": ship.get("tracking_number")})
    if r.tool == "cancel_order":
        refunds = res.get("refunds") or []
        refunded = sum((_dec(x.get("amount")) for x in refunds), Decimal("0"))
        return _clean({"tool": r.tool, "order_id": res.get("id") or oid, "order_status": res.get("status"),
                       "refunded_amount": _money(refunded) if refunds else None})
    if r.tool == "update_address":
        a = res.get("shipping_address") or {}
        addr = ", ".join(str(a[k]) for k in ("line1", "city", "state", "postal_code") if a.get(k))
        return _clean({"tool": r.tool, "order_id": res.get("id") or oid, "new_address": addr})
    return {"tool": r.tool}


def plain_reasons(fired: list[Any]) -> list[str]:
    """Blocking rules → customer-facing reasons (no rule ids, no case ids), de-duplicated."""
    out: list[str] = []
    for f in fired:
        if f.kind != "block":
            continue
        text = _REASONS.get(f.rule_id) or _REASONS.get(f.rule_id.rsplit(".", 1)[-1])
        if text is None:
            text = _CASE_ID.sub("another request", _RULE_ID.sub("", f.reason)).strip(" :;-") or \
                "it isn't something we can do automatically under our policy"
        if text not in out:
            out.append(text)
    return out


def _amount_of(action: PlannedAction) -> str | None:
    return _money(action.args.get("amount")) if action.tool == "issue_refund" else None


def _order_view(o: dict[str, Any]) -> dict[str, Any]:
    ship = o.get("shipment") or {}
    return _clean({"order_id": o.get("id"), "order_status": o.get("status"),
                   "shipment_status": ship.get("status"), "carrier": ship.get("carrier"),
                   "delivered_at": ship.get("delivered_at"), "last_scan_at": ship.get("last_scan_at")})


def build_view(ctx: CaseContext, decision: PlanDecision | None, results: list[ActionResult],
               status: str, needs_more_info: list[str]) -> dict[str, Any]:
    actions = [ad.action for ad in decision.actions] if decision else []
    by_seq = dict(enumerate(actions, start=1))
    executed = [] if status in NO_PARTIAL_STATUSES else [
        _result_summary(r, by_seq.get(r.seq)) for r in results if r.status == "succeeded"]
    not_completed = [] if status in NO_PARTIAL_STATUSES else [
        _clean({"tool": r.tool, "order_id": _order_of(by_seq.get(r.seq)), "status": r.status})
        for r in results if r.status != "succeeded"]
    blocked, waiting = [], []
    for ad in decision.actions if decision else []:
        a = ad.action
        item = _clean({"tool": a.tool, "order_id": _order_of(a), "amount": _amount_of(a)})
        if ad.guard.decision == "BLOCK":
            blocked.append({**item, "reasons": plain_reasons(ad.guard.fired)})
        elif ad.guard.decision == "NEEDS_APPROVAL":
            waiting.append(item)
    return {
        "tenant_name": _tenant_name(ctx.tenant_id),
        "customer_first_name": _first_name(ctx.customer),
        "customer_message": ctx.message,
        "status": status,
        "intents": list(ctx.extracted.intents),
        "executed": executed,
        "not_completed": not_completed,
        "blocked": blocked if status not in NO_PARTIAL_STATUSES else [],
        "pending_approval": waiting if status == "pending_approval" else [],
        "not_approved": waiting if status == "rejected" else [],
        "needs_more_info": list(needs_more_info),
        "orders": [_order_view(o) for o in ctx.orders[:5]],
    }


def _tenant_name(tenant_id: str) -> str:
    try:
        return load_policy(tenant_id).config.display_name
    except Exception:  # unknown tenant / bad yaml must not break the reply
        return tenant_id


def _first_name(customer: dict[str, Any]) -> str:
    parts = str((customer or {}).get("name") or "").split()
    return parts[0] if parts else ""


# ---------- deterministic templates ----------

def _for_order(oid: Any) -> str:
    return f" for order {oid}" if oid else ""


def _done_line(item: dict[str, Any]) -> str:
    tool = item["tool"]
    fmt = {
        "for_order": _for_order(item.get("order_id")),
        "ticket_id": item.get("ticket_id", ""),
        "refund_id": item.get("refund_id", ""),
        "reship_id": item.get("reship_id", ""),
        "amount": item.get("amount", "the item price"),
        "order_id": item.get("order_id", ""),
        "refund_note": (f" and {item['refunded_amount']} has been refunded to your original payment method"
                        if item.get("refunded_amount") else ""),
    }
    line = _ACTION_DONE.get(tool, "We've completed your request.").format(**fmt)
    return line.replace(" (reference )", "").replace("ticket .", "ticket.")


def _noun(item: dict[str, Any]) -> str:
    fmt = {"for_order": _for_order(item.get("order_id")), "order_id": item.get("order_id", ""),
           "amount_note": f" of {item['amount']}" if item.get("amount") else ""}
    return _ACTION_NOUN.get(item["tool"], "your request").format(**fmt)


def _tracking_lines(orders: list[dict[str, Any]]) -> list[str]:
    lines = []
    for o in orders[:3]:
        phrase = _SHIPMENT_PHRASE.get(str(o.get("shipment_status")))
        if not phrase:
            continue
        carrier = f" with {str(o['carrier']).capitalize()}" if o.get("carrier") else ""
        when = f" on {str(o['delivered_at'])[:10]}" if o.get("shipment_status") == "delivered" and \
            o.get("delivered_at") else ""
        lines.append(f"Order {o['order_id']} {phrase}{carrier}{when}.")
    return lines


def template_reply(view: dict[str, Any]) -> ReplyDraft:
    status = view["status"]
    lines: list[str] = [_done_line(i) for i in view["executed"]]
    if view["not_completed"]:
        lines.append("Some parts of your request couldn't be completed yet; our team will follow up.")

    if status == "pending_approval":
        for item in view["pending_approval"]:
            lines.append(f"Your request for {_noun(item)} is being reviewed by our team. "
                         "We'll email you as soon as a decision has been made.")
    elif status == "rejected":
        for item in view["not_approved"]:
            lines.append(f"After review, we weren't able to approve {_noun(item)}.")
        if not view["not_approved"]:
            lines.append("After review, we weren't able to approve your request.")
    elif status == "waiting_customer":
        asks = "\n".join(f"- {x}" for x in view["needs_more_info"]) or "- a few more details about the issue"
        lines.append(f"To help with your request, could you please send us:\n{asks}\n\n"
                     "Just reply to this message and we'll pick it up from there.")
    elif status == "human_review":
        lines = ["Thanks for getting in touch. A member of our support team will review your request "
                 "and follow up with you shortly."]
    elif status == "failed":
        lines = ["We ran into a problem while processing your request. A member of our support team "
                 "will look into it and follow up with you."]

    for item in view["blocked"]:
        reasons = "; ".join(item.get("reasons") or []) or "it isn't possible under our policy"
        lines.append(f"Unfortunately we couldn't process {_noun(item)} because {reasons}.")

    if status == "resolved" and not view["executed"]:
        lines += _tracking_lines(view["orders"]) or [
            "We've looked into your request. If there's anything else we can help with, just reply."]
    if status == "blocked" and not view["blocked"]:
        lines.append("Unfortunately we weren't able to process your request automatically.")

    name = view["customer_first_name"]
    body = "\n\n".join([f"Hi {name}," if name else "Hello,", *lines,
                        f"Best regards,\nShipRight Support for {view['tenant_name']}"])
    order_ids = {o["order_id"] for o in view["orders"] if o.get("order_id")}
    subject = _SUBJECTS.get(status, "Update on your request")
    if len(order_ids) == 1:
        subject += f" (order {next(iter(order_ids))})"
    return ReplyDraft(subject=subject[:SUBJECT_MAX], body=body[:BODY_MAX])


# ---------- LLM path ----------

def _overclaims(body: str, view: dict[str, Any]) -> str | None:
    done = {i["tool"] for i in view["executed"]}
    for name, (pattern, tools) in _CLAIMS.items():
        if not (done & tools) and pattern.search(body):
            return name
    return None


def _looks_english(body: str) -> bool:
    words = re.findall(r"[a-z']+", body.lower())
    return sum(w in _ENGLISH_HINTS for w in words) >= 2


def _unknown_numbers(body: str, view: dict[str, Any]) -> list[str]:
    """Digit runs in the draft (amounts, ids, dates) that appear nowhere in the trusted outcome data.
    The customer's own message is NOT trusted: echoing "$5000" from an injection must fail."""
    trusted = json.dumps({k: view[k] for k in ("executed", "orders", "needs_more_info", "tenant_name")},
                         default=str)
    return [n for n in _DIGITS.findall(body) if n not in trusted]


def _llm_allowed(view: dict[str, Any]) -> bool:
    """The LLM writes the email only when there is nothing it could misrepresent: no pending, blocked,
    failed/skipped or declined actions. Those outcomes always use the deterministic template."""
    return not any(view[k] for k in ("pending_approval", "blocked", "not_completed", "not_approved"))


def _to_draft(out: ReplyOut, view: dict[str, Any]) -> ReplyDraft | None:
    subject = " ".join(out.subject.split())[:SUBJECT_MAX]
    body = out.body.strip()[:BODY_MAX]
    if not subject or not body:
        return None
    if not _looks_english(f"{subject} {body}"):
        log.warning("reply draft is not English; using template")
        return None
    if (claim := _overclaims(f"{subject}\n{body}", view)) is not None:
        log.warning("reply draft claims a %s that did not happen; using template", claim)
        return None
    if unknown := _unknown_numbers(f"{subject} {body}", view):
        log.warning("reply draft contains numbers not in the outcome (%d); using template", len(unknown))
        return None
    return ReplyDraft(subject=subject, body=body)


async def compose_reply(ctx: CaseContext, decision: PlanDecision | None,
                        results: list[ActionResult], status: str,
                        needs_more_info: list[str], *, llm: StructuredLLM) -> ReplyDraft:
    """Never raises for LLM problems: falls back to a deterministic template per status. See WP2."""
    view = build_view(ctx, decision, results, status, needs_more_info)
    if not _llm_allowed(view):
        return template_reply(view)
    try:
        draft = _to_draft(await llm.generate("reply", view, ReplyOut), view)
    except (LLMError, ValidationError) as e:
        log.warning("reply LLM failed, using template: %s", type(e).__name__)
        draft = None
    return draft or template_reply(view)


def email_key(case_id: str, turn: str) -> str:
    return hashlib.sha256(f"{case_id}|email|{turn}".encode()).hexdigest()


async def send_reply(api: EmailTarget, *, case_id: str, customer_id: str, draft: ReplyDraft,
                     turn: str) -> dict | None:
    """POST /v1/emails with Idempotency-Key sha256(case_id|email|turn). Returns None (and logs) on
    failure — a failed email never changes the case outcome. See WP2 spec."""
    body = {"customer_id": customer_id, "subject": draft.subject, "body": draft.body, "case_id": case_id}
    try:
        return await api.send_email(body, key=email_key(case_id, turn))
    except ApiError as e:
        log.warning("send_email failed for %s: %s %s", case_id, e.status, e.code)
    except Exception as e:  # transport bugs etc. must not change the case outcome either
        log.warning("send_email failed for %s: %s", case_id, type(e).__name__)
    return None
