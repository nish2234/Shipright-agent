"""Stage E — Execute allowed/approved actions in TOOL_EXEC_ORDER; stop on first failure.

Executes exactly the (frozen) args it is given — never regenerates them. Idempotency-Key on every
write = sha256(case_id | tool | canonical_json(args)). Retries transient failures only.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, Protocol

from pydantic import ValidationError

from ..errors import ApiError
from ..models import TOOL_EXEC_ORDER, ActionResult, PlannedAction
from ..policy.tools import (
    TOOL_ARGS,
    CancelOrderArgs,
    CreateTicketArgs,
    IssueRefundArgs,
    ReshipOrderArgs,
    UpdateAddressArgs,
)

log = logging.getLogger(__name__)


class WriteTarget(Protocol):
    """Writes needed here (BusinessApiClient satisfies this)."""

    async def create_ticket(self, body: dict, *, key: str) -> dict: ...
    async def issue_refund(self, body: dict, *, key: str) -> dict: ...
    async def reship_order(self, body: dict, *, key: str) -> dict: ...
    async def cancel_order(self, order_id: int, body: dict, *, key: str) -> dict: ...
    async def update_address(self, order_id: int, body: dict, *, key: str) -> dict: ...


Sleep = Callable[[float], Awaitable[None]]
OnResult = Callable[[ActionResult], Awaitable[None]]

MAX_ATTEMPTS = 3
BACKOFF_S = (0.5, 1.0)                 # waits before attempt 2 and 3
RETRYABLE_STATUS = frozenset({429, 502, 503})
SKIPPED_ERROR = "not run: earlier action failed"
CENT = Decimal("0.01")


class _NotFound(Exception):
    """business-api answered 404 (client returned None)."""


def canonical_json(args: dict) -> str:
    return json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)


def idempotency_key(case_id: str, tool: str, args: dict) -> str:
    return hashlib.sha256(f"{case_id}|{tool}|{canonical_json(args)}".encode()).hexdigest()


def _call(api: WriteTarget, tool: str, args: Any, case_id: str, customer_id: str,
          key: str) -> Callable[[], Awaitable[dict | None]]:
    """Map validated tool args to the business-api request (docs/API.md §2.3)."""
    if isinstance(args, CreateTicketArgs):
        body = {"customer_id": customer_id, "order_id": args.order_id, "category": args.category,
                "summary": args.summary, "priority": args.priority, "case_id": case_id}
        return lambda: api.create_ticket(body, key=key)
    if isinstance(args, IssueRefundArgs):
        body = {"order_id": args.order_id, "amount": str(args.amount.quantize(CENT)),
                "skus": list(args.skus), "reason": args.reason, "case_id": case_id}
        return lambda: api.issue_refund(body, key=key)
    if isinstance(args, ReshipOrderArgs):
        body = {"order_id": args.order_id, "skus": list(args.skus), "reason": args.reason,
                "case_id": case_id}
        return lambda: api.reship_order(body, key=key)
    if isinstance(args, CancelOrderArgs):
        body = {"reason": args.reason, "case_id": case_id}
        return lambda: api.cancel_order(args.order_id, body, key=key)
    if isinstance(args, UpdateAddressArgs):
        body = {"address": args.new_address.model_dump(exclude_none=True), "case_id": case_id}
        return lambda: api.update_address(args.order_id, body, key=key)
    raise ValueError(f"unknown tool {tool!r}")  # pragma: no cover - TOOL_ARGS is exhaustive


async def _with_retries(send: Callable[[], Awaitable[dict | None]], sleep: Sleep, label: str) -> dict:
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            result = await send()
        except ApiError as e:
            if e.status not in RETRYABLE_STATUS or attempt == MAX_ATTEMPTS:
                raise
            delay = BACKOFF_S[attempt - 1]
            log.warning("%s: transient %s (%s), retry %d in %.1fs", label, e.status, e.code, attempt, delay)
            await sleep(delay)
            continue
        if result is None:
            raise _NotFound
        return result
    raise AssertionError("unreachable")  # pragma: no cover


async def execute(
    case_id: str,
    customer_id: str,
    actions: list[tuple[int, PlannedAction]],
    *,
    api: WriteTarget,
    sleep: Sleep | None = None,
    on_result: OnResult | None = None,
) -> list[ActionResult]:
    """actions = (seq, action) the CALLER already decided to run. Returns one ActionResult per input
    action (succeeded | failed | skipped), ordered by execution order.

    `on_result` is awaited after EACH action, before the next one runs, so the caller can persist
    progress (a crash mid-way never leaves an executed action recorded as not_run)."""
    sleep = sleep or asyncio.sleep
    ordered = sorted(actions, key=lambda sa: (TOOL_EXEC_ORDER.get(sa[1].tool, 99), sa[0]))
    results: list[ActionResult] = []
    failed = False
    for seq, action in ordered:
        if failed:
            results.append(ActionResult(seq=seq, tool=action.tool, status="skipped", error=SKIPPED_ERROR))
            if on_result:
                await on_result(results[-1])
            continue
        error: str | None = None
        result: dict | None = None
        try:
            args = TOOL_ARGS[action.tool].model_validate(action.args)
            # Key from the frozen args as approved, so retries and re-runs replay instead of repeating.
            key = idempotency_key(case_id, action.tool, action.args)
            send = _call(api, action.tool, args, case_id, customer_id, key)
            result = await _with_retries(send, sleep, f"case {case_id} #{seq} {action.tool}")
        except ValidationError as e:
            error = "invalid_args: " + "; ".join(
                f"{'.'.join(str(x) for x in err['loc']) or 'args'}: {err['msg']}" for err in e.errors())
        except ApiError as e:
            error = f"{e.code}: {e.message}"
        except _NotFound:
            error = "not_found"
        except Exception as e:  # never propagate: the case is marked failed and surfaced for review
            log.exception("case %s #%d %s: unexpected error", case_id, seq, action.tool)
            error = f"{type(e).__name__}: {e}"
        if error is None:
            results.append(ActionResult(seq=seq, tool=action.tool, status="succeeded", result=result))
        else:
            failed = True
            results.append(ActionResult(seq=seq, tool=action.tool, status="failed", error=error))
        if on_result:
            await on_result(results[-1])
    return results
