"""Stage A — Understand (Gemini Flash-Lite, structured output). Spec: ARCHITECTURE.md §3.A.

The LLM only extracts; this module normalises its answer into a strict `ExtractedRequest`:
intents restricted to the tenant's (+ "other"), positive de-duplicated order ids, ≤ 3 queries,
confidence clamped to [0, 1]. Any LLM failure falls back to `other` with confidence 0 (→ human
review); this stage never raises for LLM problems.
"""

from __future__ import annotations

import logging
import math
from typing import Any, get_args

from pydantic import ValidationError

from ..llm.base import LLMError, StructuredLLM
from ..llm.schemas import UnderstandOut
from ..models import ExtractedRequest, Intent

log = logging.getLogger(__name__)

HISTORY_TURNS = 10
MAX_QUERIES = 3
MAX_HINTS = 5
MAX_QUERY_CHARS = 200
KNOWN_INTENTS = frozenset(get_args(Intent))


def _dedupe_str(values: list[str], *, limit: int, max_chars: int = MAX_QUERY_CHARS) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for v in values:
        s = " ".join(str(v).split())[:max_chars]
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
        if len(out) == limit:
            break
    return out


def _fallback(message: str) -> ExtractedRequest:
    return ExtractedRequest(intents=["other"], confidence=0.0, search_queries=_default_queries(message))


def _default_queries(message: str) -> list[str]:
    q = " ".join(message.split())[:MAX_QUERY_CHARS]
    return [q] if q else []


def to_extracted(out: UnderstandOut, message: str, allowed: list[str]) -> ExtractedRequest:
    allowed_set = set(allowed) & KNOWN_INTENTS
    intents: list[str] = []
    for raw in out.intents:
        i = str(raw).strip().lower()
        if i in allowed_set and i not in intents:
            intents.append(i)
    if not intents:
        intents = ["other"]

    order_ids: list[int] = []
    for oid in out.order_ids:
        if isinstance(oid, int) and not isinstance(oid, bool) and oid > 0 and oid not in order_ids:
            order_ids.append(oid)

    conf = out.confidence
    conf = 0.0 if conf is None or math.isnan(conf) else min(1.0, max(0.0, float(conf)))
    time_hint = " ".join(out.time_hint.split()) if out.time_hint else None

    return ExtractedRequest(
        intents=intents,  # type: ignore[arg-type]
        order_ids=order_ids,
        product_hints=_dedupe_str(out.product_hints, limit=MAX_HINTS),
        time_hint=time_hint or None,
        search_queries=_dedupe_str(out.search_queries, limit=MAX_QUERIES) or _default_queries(message),
        confidence=conf,
    )


def build_payload(message: str, history: list[dict], tenant_intents: list[str]) -> dict[str, Any]:
    allowed = [i for i in tenant_intents if i != "other"] + ["other"]
    recent = [{"role": str(m.get("role", "")), "content": str(m.get("content", ""))}
              for m in (history or [])[-HISTORY_TURNS:]]
    return {"message": message, "history": recent, "allowed_intents": allowed}


async def understand(message: str, history: list[dict], tenant_intents: list[str], *,
                     llm: StructuredLLM) -> ExtractedRequest:
    """Never raises for LLM problems: on LLMError returns intents=["other"], confidence=0.0
    (→ human review). See WP2 spec."""
    payload = build_payload(message, history, tenant_intents)
    try:
        out = await llm.generate("understand", payload, UnderstandOut)
        return to_extracted(out, message, payload["allowed_intents"])
    except (LLMError, ValidationError, TypeError, ValueError) as e:
        log.warning("understand failed, falling back to 'other': %s", type(e).__name__)
        return _fallback(message)
