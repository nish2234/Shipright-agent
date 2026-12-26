"""Stage B — Fetch + Check (code only): ownership, facts, RAG, thresholds. Spec: ARCHITECTURE.md §3.B.

The LLM's ExtractedRequest is only a *hint*. customer_id comes from the session; every order id is
re-fetched and kept only if it belongs to that customer. Thresholds come from tenant case_limits.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from ..errors import ApiError
from ..models import CaseContext, Evidence, ExtractedRequest, HumanReviewReason, Passage
from ..policy.facts import OpenCase
from ..policy.loader import load_policy

log = logging.getLogger(__name__)

MAX_ORDERS = 5
RECENT_LIMIT = 10


class ContextSource(Protocol):
    """Reads needed here (BusinessApiClient satisfies this)."""

    async def get_customer(self, customer_id: str) -> dict | None: ...
    async def list_customer_orders(self, customer_id: str, limit: int = 10) -> list[dict]: ...
    async def list_customer_tickets(self, customer_id: str, status: str = "open") -> list[dict]: ...
    async def get_order(self, order_id: int) -> dict | None: ...
    async def get_shipment(self, order_id: int) -> dict | None: ...


class PassageSearch(Protocol):
    """agent.rag.retriever.Retriever satisfies this (sync; call via asyncio.to_thread)."""

    def search(self, tenant_id: str, queries: list[str], *, corpora: tuple[str, ...] | None = None,
               top_k: int | None = None) -> list[Passage]: ...


# ---------- fuzzy order matching (pure) ----------

_STOPWORDS = {"the", "a", "an", "my", "i", "of", "for", "and", "with", "new", "one", "item", "order"}
_NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
            "seven": 7, "eight": 8, "nine": 9, "ten": 10, "few": 3, "couple": 2, "couple of": 2}
_N = r"(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|few|couple(?: of)?)"


def _now() -> datetime:
    return datetime.now(UTC)


def _tokens(text: str) -> set[str]:
    out = set()
    for t in re.findall(r"[a-z0-9]+", text.lower()):
        if t in _STOPWORDS:
            continue
        out.add(t[:-1] if len(t) > 3 and t.endswith("s") and not t.endswith("ss") else t)
    return out


def _haystacks(order: dict[str, Any]) -> list[str]:
    """Item names (OrderSummary.item_names) plus names/skus when full items are present."""
    texts = [str(n) for n in order.get("item_names") or []]
    for item in order.get("items") or []:
        texts += [str(item.get("name") or ""), str(item.get("sku") or "")]
    return [t for t in texts if t]


def product_matches(order: dict[str, Any], hints: list[str]) -> bool:
    texts = _haystacks(order)
    lowered = [t.lower() for t in texts]
    item_tokens = set().union(*(_tokens(t) for t in texts)) if texts else set()
    for hint in hints:
        h = hint.strip().lower()
        if not h:
            continue
        if any(h in t for t in lowered) or _tokens(h) & item_tokens:
            return True
    return False


MAX_HINT_DAYS = 365  # LLM-supplied hints are untrusted: cap so date math can never overflow


def time_window(hint: str | None, now: datetime) -> tuple[datetime, datetime] | None:
    """placed_at window for a relative time hint; None for unknown hints (ignored)."""
    if not hint:
        return None
    h = " ".join(hint.lower().split())
    day = timedelta(days=1)
    if "today" in h or "this morning" in h or "tonight" in h:
        return now - day, now
    if "yesterday" in h:
        return now - 2 * day, now
    if "this week" in h:
        return now - 7 * day, now
    if "last week" in h:
        return now - 14 * day, now - 2 * day
    if "this month" in h:
        return now - 31 * day, now
    if "last month" in h:
        return now - 62 * day, now - 14 * day
    if m := re.search(_N + r" days? ago", h):
        n = min(_NUMBERS.get(m.group(1)) or int(m.group(1)), MAX_HINT_DAYS)
        return now - (n + 1) * day, now - max(n - 1, 0) * day
    if m := re.search(_N + r" weeks? ago", h):
        n = min(_NUMBERS.get(m.group(1)) or int(m.group(1)), MAX_HINT_DAYS // 7)
        return now - (7 * n + 4) * day, now - max(7 * n - 4, 0) * day
    return None


def _placed_at(order: dict[str, Any]) -> datetime | None:
    raw = order.get("placed_at")
    if isinstance(raw, datetime):
        return raw
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def match_recent(recent: list[dict[str, Any]], extracted: ExtractedRequest,
                 now: datetime) -> list[dict[str, Any]]:
    """Recent orders matching product/time hints (AND of the usable hints), else the latest 5."""
    hints = [h for h in extracted.product_hints if h.strip()]
    window = time_window(extracted.time_hint, now)
    candidates = recent
    if hints:
        candidates = [o for o in candidates if product_matches(o, hints)]
    if window:
        lo, hi = window
        candidates = [o for o in candidates if (p := _placed_at(o)) is not None and lo <= p <= hi]
    if (hints or window) and candidates:
        return candidates[:MAX_ORDERS]
    return recent[:MAX_ORDERS]


# ---------- stage ----------

def _dedupe(ids: list[int]) -> list[int]:
    return list(dict.fromkeys(i for i in ids if isinstance(i, int) and not isinstance(i, bool)))


async def _owned_orders(api: ContextSource, customer_id: str, ids: list[int]) -> list[dict[str, Any]]:
    """Fetch orders and keep only those of this customer. Others are dropped silently (no leak)."""
    fetched = await asyncio.gather(*(api.get_order(oid) for oid in ids))
    kept = []
    for oid, order in zip(ids, fetched, strict=True):
        if order and order.get("customer_id") == customer_id:
            kept.append(dict(order))
        elif order:
            log.info("dropping order %s: not owned by the session customer", oid)
    return kept


async def _live_shipment(api: ContextSource, order_id: int) -> dict | None:
    try:
        return await api.get_shipment(order_id)
    except Exception as e:  # the cached copy on the order is still a valid fact source
        log.warning("live shipment for order %s unavailable (%s); using cached copy", order_id, e)
        return None


async def _search(retriever: PassageSearch, tenant_id: str, queries: list[str]) -> list[Passage]:
    try:
        return list(await asyncio.to_thread(retriever.search, tenant_id, queries))
    except Exception as e:  # embeddings/DB down -> no passages -> human review (fail safe)
        log.warning("retrieval failed for tenant %s: %s: %s", tenant_id, type(e).__name__, e)
        return []


async def _empty() -> list[dict]:
    return []


def review_reason(extracted: ExtractedRequest, passages: list[Passage], *, min_confidence: float,
                  min_passage_score: float) -> HumanReviewReason | None:
    if "other" in extracted.intents:
        return "other_intent"
    if extracted.confidence < min_confidence:
        return "low_confidence"
    if not any(p.score >= min_passage_score for p in passages):
        return "no_passages"
    return None


async def build_context(
    tenant_id: str,
    customer_id: str,
    message: str,
    evidence: Evidence,
    extracted: ExtractedRequest,
    *,
    api: ContextSource,
    retriever: PassageSearch,
    open_cases: list[OpenCase] | None = None,
    history: list[dict[str, Any]] | None = None,
    ignore_thresholds: bool = False,
) -> CaseContext:
    """Raise ApiError(404, "not_found") if the customer does not exist. See WP3 spec."""
    limits = load_policy(tenant_id).config.case_limits
    order_ids = _dedupe(extracted.order_ids)[:MAX_ORDERS]
    queries = [q for q in extracted.search_queries if q.strip()] or [message]

    recent_call: Awaitable[list[dict]] = (
        _empty() if order_ids else api.list_customer_orders(customer_id, limit=RECENT_LIMIT))
    customer, tickets, passages, recent, orders = await asyncio.gather(
        api.get_customer(customer_id),
        api.list_customer_tickets(customer_id, "open"),
        _search(retriever, tenant_id, queries),
        recent_call,
        _owned_orders(api, customer_id, order_ids),
    )
    if not customer:
        raise ApiError(404, "not_found", "Customer not found")

    if not orders:
        if order_ids:  # every extracted id was invalid or foreign: fall back to recent orders
            recent = await api.list_customer_orders(customer_id, limit=RECENT_LIMIT)
        picked = match_recent(list(recent or []), extracted, _now())
        orders = await _owned_orders(api, customer_id, _dedupe([o.get("id") for o in picked]))

    shipments = await asyncio.gather(*(_live_shipment(api, o["id"]) for o in orders))
    for order, ship in zip(orders, shipments, strict=True):
        if ship:
            order["shipment"] = ship  # live tracking beats the cached copy

    reason = None if ignore_thresholds else review_reason(
        extracted, passages, min_confidence=limits.min_confidence,
        min_passage_score=limits.min_passage_score)

    return CaseContext(
        tenant_id=tenant_id,
        customer_id=customer_id,
        message=message,
        history=[{"role": str(h["role"]), "content": str(h["content"])}
                 for h in history or [] if "role" in h and "content" in h],
        evidence=evidence,
        extracted=extracted,
        customer=customer,
        orders=orders,
        open_tickets=list(tickets or []),
        open_cases=[oc.model_dump() for oc in open_cases or []],
        passages=passages,
        human_review_reason=reason,
    )
