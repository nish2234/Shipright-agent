"""Orchestrates stages A→F (docs/ARCHITECTURE.md §2).

    UNDERSTAND → FETCH + CHECK → [human review?] → PLAN → [needs info?] → GUARD
      → execute ALLOW actions now, park NEEDS_APPROVAL ones, drop BLOCK ones → REPLY (actual outcome)

Outcome rules (docs/API.md §4.3, RULES.md §9):
- ALLOW actions run immediately, even when other actions in the same case need approval
  (e.g. the damage ticket is opened while the $180 refund waits for a reviewer).
- Any execution failure → human_review / execution_failed (nothing after the failure runs).
- Else any NEEDS_APPROVAL → pending_approval. Else something ran → resolved. Else → blocked.
- A Gemini failure never takes an action: understand falls back to `other` (→ human review),
  plan raises → human_review / llm_error, reply falls back to a template.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .api.schemas import ActionView, CaseDetail, CaseStatus, ChatRequest, ChatResponse, ReviewRequest
from .config import get_settings
from .errors import ApiError
from .llm.base import LLMError, StructuredLLM
from .models import (
    ActionDecision,
    ActionResult,
    CaseContext,
    ExtractedRequest,
    GuardDecision,
    HumanReviewReason,
    Passage,
    Plan,
    PlanDecision,
    PlannedAction,
)
from .policy.loader import load_policy
from .stages.context import PassageSearch, build_context
from .stages.execute import Sleep, execute
from .stages.guard import guard, worst
from .stages.plan import plan as make_plan
from .stages.reply import build_view, compose_reply, send_reply, template_reply
from .stages.understand import understand
from .store.base import CaseStore

log = logging.getLogger(__name__)

ApiFactory = Callable[[str], AbstractAsyncContextManager[Any]]


@dataclass
class PipelineDeps:
    store: CaseStore
    llm: StructuredLLM
    retriever: PassageSearch
    api_factory: ApiFactory          # tenant_id -> async context manager yielding a business-api client
    sleep: Sleep | None = None       # execute() retry backoff (tests pass a no-op)


def get_api_factory() -> ApiFactory:
    """tenant_id -> business-api client context manager (FastAPI dependency).
    HTTP `BusinessApiClient`; in demo mode the in-memory demo fakes (agent.devtools.demo)."""
    if get_settings().demo_mode:
        from .devtools.demo import demo_api_factory

        return demo_api_factory
    from .clients.business_api import BusinessApiClient

    return BusinessApiClient


@lru_cache
def get_deps() -> PipelineDeps:
    """Real wiring: Postgres case store, ADK/Gemini, hybrid retriever, HTTP business-api.
    Demo mode: in-memory demo world + real Gemini (agent.devtools.demo)."""
    if get_settings().demo_mode:
        from .devtools.demo import demo_deps

        return demo_deps()
    from .db import new_session
    from .llm.agents import get_llm
    from .rag.embed import get_embedder, get_reranker
    from .rag.retriever import Retriever, SqlCandidateSource
    from .store import get_store

    return PipelineDeps(
        store=get_store(),
        llm=get_llm(),
        retriever=_LazyRetriever(lambda: Retriever(SqlCandidateSource(new_session), get_embedder(),
                                                   get_reranker())),
        api_factory=get_api_factory(),
    )


class _LazyRetriever:
    """Build the retriever on first search, so a missing embedding key / reranker model degrades
    to "no passages" (→ human review, via context.py) instead of failing every request."""

    def __init__(self, build: Callable[[], PassageSearch]):
        self._build, self._inner = build, None

    def search(self, tenant_id: str, queries: list[str], *, corpora: tuple[str, ...] | None = None,
               top_k: int | None = None) -> list:
        if self._inner is None:
            self._inner = self._build()
        return self._inner.search(tenant_id, queries, corpora=corpora, top_k=top_k)


async def _db[T](fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Case-store calls are sync (SQLAlchemy); keep them off the event loop."""
    return await asyncio.to_thread(fn, *args, **kwargs)


def _tenant_intents(tenant_id: str) -> list[str]:
    try:
        policy = load_policy(tenant_id)
    except KeyError as e:
        raise ApiError(404, "not_found", f"Unknown tenant '{tenant_id}'") from e
    return list(policy.config.intents)


# ---------- public ----------

async def run_chat(req: ChatRequest, deps: PipelineDeps | None = None) -> ChatResponse:
    deps = deps or get_deps()
    store = deps.store
    intents = _tenant_intents(req.tenant_id)
    history = [m.model_dump() for m in req.history]

    if req.parent_case_id:
        # A follow-up may only answer an open question. Anything else would let a client hide an
        # in-flight case from the duplicate check (G5) by naming it as the parent.
        parent = await _db(store.get_case, req.parent_case_id)
        if parent is None or (parent.tenant_id, parent.customer_id) != (req.tenant_id, req.customer_id):
            raise ApiError(404, "not_found", "Parent case not found")
        if parent.status != "waiting_customer":
            raise ApiError(409, "invalid_state",
                           f"Parent case is '{parent.status}'; only a waiting_customer case can be answered")

    async with deps.api_factory(req.tenant_id) as api:
        # Validate the session customer before creating a case, so bad requests leave no rows.
        if await api.get_customer(req.customer_id) is None:
            raise ApiError(404, "not_found", "Customer not found")

        case_id = await _db(store.create_case, tenant_id=req.tenant_id, customer_id=req.customer_id,
                            message=req.message, evidence=req.evidence,
                            parent_case_id=req.parent_case_id)
        progress = _Progress()
        ctx: CaseContext | None = None
        try:
            await _db(store.add_message, case_id, "customer", req.message)
            if req.parent_case_id:  # the question is answered; the child case carries on
                await _db(store.update_case, req.parent_case_id, status="resolved")
            extracted = await understand(req.message, history, intents, llm=deps.llm)
            await _db(store.update_case, case_id, extracted=extracted)

            ctx = await build_context(req.tenant_id, req.customer_id, req.message, req.evidence,
                                      extracted, api=api, retriever=deps.retriever, history=history)
            await _db(store.update_case, case_id, passages=ctx.passages)
            return await _plan_and_act(case_id, ctx, deps, api, progress)
        except BaseException as exc:  # incl. CancelledError: never leave a case stuck in processing
            log.exception("pipeline failed for %s", case_id)
            if progress.writes_started and ctx is not None and isinstance(exc, Exception):
                # Money may have moved: park for a human with an honest reply instead of a 500.
                recovered = await _recover_after_writes(case_id, ctx, deps, api)
                if recovered is not None:
                    return recovered
            status: CaseStatus = "human_review" if progress.writes_started else "failed"
            await _safe(store.update_case, case_id, status=status,
                        human_review_reason="execution_failed" if progress.writes_started else None)
            raise


async def run_review(case_id: str, req: ReviewRequest, deps: PipelineDeps | None = None) -> CaseDetail:
    """Human decision on a parked case (docs/API.md §4.5). Approval is case-level: all pending
    actions together. Approved actions run with their FROZEN args after a guard re-check on fresh
    facts; anything that now BLOCKs is skipped and reported — approval overrides require_approval,
    never block."""
    deps = deps or get_deps()
    store = deps.store
    case = await _db(store.get_case, case_id)
    if case is None:
        raise ApiError(404, "not_found", "Case not found")
    if req.decision == "reject" and not (req.reason and req.reason.strip()):
        raise ApiError(422, "validation_error", "A reason is required to reject")

    async with deps.api_factory(case.tenant_id) as api:
        async with _customer_lock(case.tenant_id, case.customer_id):
            case = await _db(store.get_case, case_id)  # re-read under the lock: no double review
            assert case is not None
            _check_review_state(case, req.decision)
            if req.decision == "plan_anyway":
                # Claim the case so a second click can't plan it twice; plan outside the lock
                # (_plan_and_act takes the same non-reentrant lock around guard + execute).
                await _db(store.update_case, case_id, status="processing", human_review_reason=None)
            else:
                ctx = await _review_context(case, api)
                if req.decision == "reject":
                    return await _reject(case, ctx, req, deps, api)
                return await _approve(case, ctx, req, deps, api)
        return await _plan_anyway(case, deps, api)


_REVIEW_STATES: dict[str, set[str]] = {
    "approve": {"pending_approval"},
    "reject": {"pending_approval", "human_review"},
    "plan_anyway": {"human_review"},
}


def _check_review_state(case: CaseDetail, decision: str) -> None:
    allowed = _REVIEW_STATES[decision]
    if case.status not in allowed or (decision == "plan_anyway"
                                      and case.human_review_reason == "execution_failed"):
        raise ApiError(409, "invalid_state", f"Cannot {decision} a case in status '{case.status}'"
                       + (" (execution failed)" if case.human_review_reason == "execution_failed" else ""))


# ---------- internals ----------

@dataclass
class _Progress:
    writes_started: bool = False


# One lock per (tenant, customer): duplicate check (G5) → save actions → execute is atomic per
# customer, so two concurrent chats about the same order can't both pass the guard.
# In-process only: run agent-service with a single worker (see docs/ARCHITECTURE.md §3.E).
_customer_locks: weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock] = weakref.WeakValueDictionary()


def _customer_lock(tenant_id: str, customer_id: str) -> asyncio.Lock:
    key = (tenant_id, customer_id)
    lock = _customer_locks.get(key)
    if lock is None:
        lock = _customer_locks[key] = asyncio.Lock()
    return lock


async def _plan_and_act(case_id: str, ctx: CaseContext, deps: PipelineDeps, api: Any,
                        progress: _Progress) -> ChatResponse:
    if ctx.human_review_reason:
        return await _finish(case_id, ctx, deps, api, "human_review", reason=ctx.human_review_reason)

    try:
        plan = await make_plan(ctx, llm=deps.llm)
    except LLMError as e:
        log.warning("plan failed for %s: %s", case_id, e)
        return await _finish(case_id, ctx, deps, api, "human_review", reason="llm_error")

    if plan.needs_more_info:
        # Ask first; act on the follow-up (a child case with parent_case_id).
        return await _finish(case_id, ctx, deps, api, "waiting_customer",
                             needs_more_info=plan.needs_more_info)
    if not plan.actions:
        return await _finish(case_id, ctx, deps, api, "resolved")  # e.g. where_is_my_order

    async with _customer_lock(ctx.tenant_id, ctx.customer_id):
        # Read in-flight cases INSIDE the lock, right before the guard (planning takes seconds).
        open_cases = await _db(deps.store.open_cases, tenant_id=ctx.tenant_id,
                               customer_id=ctx.customer_id, exclude={case_id})
        ctx = ctx.model_copy(update={"open_cases": [oc.model_dump() for oc in open_cases]})
        decision, _facts = await guard(plan, ctx, api, open_cases=open_cases)
        await _db(deps.store.save_actions, case_id, decision.actions)

        to_run = [(seq, ad.action) for seq, ad in enumerate(decision.actions, start=1)
                  if ad.guard.decision == "ALLOW"]

        async def persist(r: ActionResult) -> None:
            await _db(deps.store.update_action, case_id, r.seq, exec_status=r.status, result=r.result,
                      error=r.error)

        results: list[ActionResult] = []
        if to_run:
            progress.writes_started = True
            results = await execute(case_id, ctx.customer_id, to_run, api=api, sleep=deps.sleep,
                                    on_result=persist)

    if any(r.status == "failed" for r in results):
        status: CaseStatus = "human_review"
        reason: HumanReviewReason | None = "execution_failed"
    else:
        reason = None
        if any(ad.guard.decision == "NEEDS_APPROVAL" for ad in decision.actions):
            status = "pending_approval"
        elif to_run:
            status = "resolved"
        else:
            status = "blocked"
    return await _finish(case_id, ctx, deps, api, status, reason=reason, decision=decision,
                         results=results)


async def _safe(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    """Best-effort store write on an error path; never masks the original exception."""
    try:
        await _db(fn, *args, **kwargs)
    except Exception:
        log.exception("could not record failure state")


async def _recover_after_writes(case_id: str, ctx: CaseContext, deps: PipelineDeps,
                                api: Any) -> ChatResponse | None:
    """An error AFTER writes started: park the case for a human and tell the customer only that a
    team member will follow up (deterministic template — nothing is claimed)."""
    try:
        await _db(deps.store.update_case, case_id, status="human_review",
                  human_review_reason="execution_failed")
        draft = template_reply(build_view(ctx, None, [], "human_review", []))
        await send_reply(api, case_id=case_id, customer_id=ctx.customer_id, draft=draft,
                         turn="chat:recovered")
        await _db(deps.store.update_case, case_id, reply=draft.body)
        detail = await _db(deps.store.get_case, case_id)
        return ChatResponse(case_id=case_id, status="human_review", reply=draft.body,
                            actions=detail.actions if detail else [])
    except Exception:
        log.exception("recovery failed for %s", case_id)
        return None


async def _finish(case_id: str, ctx: CaseContext, deps: PipelineDeps, api: Any, status: CaseStatus, *,
                  reason: HumanReviewReason | None = None, decision: PlanDecision | None = None,
                  results: list[ActionResult] | None = None,
                  needs_more_info: list[str] | None = None) -> ChatResponse:
    results = results or []
    needs_more_info = needs_more_info or []
    store = deps.store
    await _db(store.update_case, case_id, status=status, human_review_reason=reason,
              decision=decision.decision if decision else None, needs_more_info=needs_more_info)

    draft = await compose_reply(ctx, decision, results, status, needs_more_info, llm=deps.llm)
    await send_reply(api, case_id=case_id, customer_id=ctx.customer_id, draft=draft, turn=f"chat:{status}")
    await _db(store.update_case, case_id, reply=draft.body)
    await _db(store.add_message, case_id, "agent", draft.body)

    detail = await _db(store.get_case, case_id)
    return ChatResponse(case_id=case_id, status=status, reply=draft.body, needs_more_info=needs_more_info,
                        actions=detail.actions if detail else [])


# ---------- review internals ----------

async def _review_context(case: CaseDetail, api: Any) -> CaseContext:
    """Rebuild the context from the stored case + FRESH customer/order facts. Passages are the ones
    stored at planning time (citations must match what the planner saw); no new retrieval."""
    customer = await api.get_customer(case.customer_id)
    if customer is None:
        raise ApiError(404, "not_found", "Customer not found")
    order_ids = list(dict.fromkeys(oid for a in case.actions
                                   if isinstance(oid := a.args.get("order_id"), int)))
    orders = [o for o in await asyncio.gather(*(api.get_order(oid) for oid in order_ids))
              if o and o.get("customer_id") == case.customer_id]
    extracted = case.extracted or ExtractedRequest(intents=["other"], confidence=0.0)
    return CaseContext(tenant_id=case.tenant_id, customer_id=case.customer_id, message=case.message,
                       evidence=case.evidence, extracted=extracted, customer=customer, orders=orders,
                       passages=case.passages)


def _as_decision(views: list[ActionView]) -> PlanDecision:
    ads = [ActionDecision(action=PlannedAction(tool=v.tool, intent=v.intent, args=v.args,
                                               citation_ids=v.citation_ids, reason=v.reason),
                          guard=v.guard) for v in views]
    return PlanDecision(decision=worst(ad.guard.decision for ad in ads), actions=ads)


async def _reply_and_detail(case_id: str, ctx: CaseContext, deps: PipelineDeps, api: Any,
                            status: CaseStatus, decision: PlanDecision | None,
                            results: list[ActionResult], turn: str) -> CaseDetail:
    draft = await compose_reply(ctx, decision, results, status, [], llm=deps.llm)
    await send_reply(api, case_id=case_id, customer_id=ctx.customer_id, draft=draft, turn=turn)
    await _db(deps.store.update_case, case_id, reply=draft.body)
    await _db(deps.store.add_message, case_id, "agent", draft.body)
    detail = await _db(deps.store.get_case, case_id)
    assert detail is not None
    return detail


async def _reject(case: CaseDetail, ctx: CaseContext, req: ReviewRequest, deps: PipelineDeps,
                  api: Any) -> CaseDetail:
    pending = [a for a in case.actions if a.review_status == "pending"]
    for a in pending:
        await _db(deps.store.update_action, case.id, a.seq, review_status="rejected",
                  reviewer=req.reviewer, review_reason=req.reason)
    await _db(deps.store.update_case, case.id, status="rejected")
    # Only the declined actions go into the reply view (as not_approved); nothing new executed.
    return await _reply_and_detail(case.id, ctx, deps, api, "rejected",
                                   _as_decision(pending) if pending else None, [], "review:reject")


async def _approve(case: CaseDetail, ctx: CaseContext, req: ReviewRequest, deps: PipelineDeps,
                   api: Any) -> CaseDetail:
    pending = [a for a in case.actions if a.review_status == "pending"]
    if not pending:
        raise ApiError(409, "invalid_state", "Case has no actions awaiting approval")
    plan = Plan(actions=[PlannedAction(tool=a.tool, intent=a.intent, args=a.args,
                                       citation_ids=a.citation_ids, reason=a.reason) for a in pending])
    open_cases = await _db(deps.store.open_cases, tenant_id=case.tenant_id,
                           customer_id=case.customer_id, exclude={case.id})
    fresh, _facts = await guard(plan, ctx, api, open_cases=open_cases)

    to_run: list[tuple[int, PlannedAction]] = []
    for view, ad in zip(pending, fresh.actions, strict=True):
        await _db(deps.store.update_action, case.id, view.seq, review_status="approved",
                  reviewer=req.reviewer, review_reason=req.reason, guard=ad.guard)
        if ad.guard.decision == "BLOCK":   # facts changed since planning: approval can't override
            await _db(deps.store.update_action, case.id, view.seq, exec_status="skipped",
                      error="blocked on re-check")
        else:
            to_run.append((view.seq, view_action(view)))

    async def persist(r: ActionResult) -> None:
        await _db(deps.store.update_action, case.id, r.seq, exec_status=r.status, result=r.result,
                  error=r.error)

    results: list[ActionResult] = []
    if to_run:
        try:
            results = await execute(case.id, case.customer_id, to_run, api=api, sleep=deps.sleep,
                                    on_result=persist)
        except Exception:
            log.exception("approved execution crashed for %s", case.id)
            await _safe(deps.store.update_case, case.id, status="human_review",
                        human_review_reason="execution_failed")
            raise

    if any(r.status == "failed" for r in results):
        status: CaseStatus = "human_review"
        reason: HumanReviewReason | None = "execution_failed"
    else:
        reason = None
        status = "resolved" if to_run else "blocked"
    await _db(deps.store.update_case, case.id, status=status, human_review_reason=reason)
    # Reply view: what ran now + what re-check blocked (no pending items remain).
    reply_decision = PlanDecision(decision=fresh.decision, actions=[
        ActionDecision(action=ad.action, guard=ad.guard if ad.guard.decision == "BLOCK"
                       else GuardDecision(decision="ALLOW")) for ad in fresh.actions])
    seq_map = {view.seq: i for i, view in enumerate(pending, start=1)}
    reply_results = [r.model_copy(update={"seq": seq_map[r.seq]}) for r in results]
    return await _reply_and_detail(case.id, ctx, deps, api, status, reply_decision, reply_results,
                                   "review:approve")


def view_action(v: ActionView) -> PlannedAction:
    return PlannedAction(tool=v.tool, intent=v.intent, args=v.args, citation_ids=v.citation_ids,
                         reason=v.reason)


class _StoredPassages:
    """Retriever stand-in that returns the passages stored at planning time (no new embedding call)."""

    def __init__(self, passages: list[Passage]):
        self._passages = passages

    def search(self, tenant_id: str, queries: list[str], *, corpora: tuple[str, ...] | None = None,
               top_k: int | None = None) -> list[Passage]:
        return list(self._passages)


async def _plan_anyway(case: CaseDetail, deps: PipelineDeps, api: Any) -> CaseDetail:
    """Re-run context → plan → guard → execute for a human_review case, ignoring the confidence /
    passage thresholds (a reviewer vouched for it). Guard rules still apply in full."""
    extracted = case.extracted or ExtractedRequest(intents=["other"], confidence=0.0)
    retriever = _StoredPassages(case.passages) if case.passages else deps.retriever
    progress = _Progress()
    ctx: CaseContext | None = None
    try:
        ctx = await build_context(case.tenant_id, case.customer_id, case.message, case.evidence,
                                  extracted, api=api, retriever=retriever, ignore_thresholds=True)
        await _db(deps.store.update_case, case.id, passages=ctx.passages)
        await _plan_and_act(case.id, ctx, deps, api, progress)
    except BaseException as exc:
        log.exception("plan_anyway failed for %s", case.id)
        recoverable = progress.writes_started and ctx is not None and isinstance(exc, Exception)
        if recoverable and await _recover_after_writes(case.id, ctx, deps, api) is not None:
            return await _db(deps.store.get_case, case.id)  # type: ignore[return-value]
        # Nothing executed: hand it back to the reviewer as it was, rather than failing the case.
        await _safe(deps.store.update_case, case.id, status="human_review",
                    human_review_reason="execution_failed" if progress.writes_started
                    else case.human_review_reason)
        raise
    detail = await _db(deps.store.get_case, case.id)
    assert detail is not None
    return detail
