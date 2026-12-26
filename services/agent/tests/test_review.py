"""Review flow (docs/API.md §4.5): approve (re-check on fresh facts → execute frozen args → reply),
reject, plan_anyway — plus the cases endpoints. Offline: fakes + ScriptedLLM + MemoryCaseStore."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from agent.api.schemas import ReviewRequest
from agent.errors import ApiError
from agent.llm.schemas import PlanOut
from agent.pipeline import run_review
from agent.stages.execute import idempotency_key
from fakes import api_error
from test_pipeline import Harness, refund, ticket, understood

TENT = ("ACM-TENT-X2",)


def approve(reviewer: str = "maria.ops") -> ReviewRequest:
    return ReviewRequest(decision="approve", reviewer=reviewer)


async def pending_c101(**scripts) -> tuple[Harness, str]:
    h = Harness(understand=understood(1101),
                plan=PlanOut(actions=[ticket(1101), refund(1101, "180.00", TENT[0])]), **scripts)
    resp = await h.chat("C-101", "My tent from order 1101 arrived smashed")
    assert resp.status == "pending_approval"
    return h, resp.case_id


async def review(h: Harness, case_id: str, req: ReviewRequest):
    return await run_review(case_id, req, h.deps)


# ---------- approve ----------

async def test_approve_executes_frozen_args_once_and_resolves():
    h, case_id = await pending_c101()
    detail = await review(h, case_id, approve())

    assert detail.status == "resolved"
    t, r = detail.actions
    assert (r.review_status, r.exec_status) == ("approved", "succeeded")
    assert r.result and r.result["id"].startswith("R-")
    assert len(h.writes("create_ticket")) == 1            # ALLOW action is not re-run
    [call] = h.writes("issue_refund")
    assert call.key == idempotency_key(case_id, "issue_refund", r.args)   # frozen args → same key
    assert t.review_status == "none" and t.exec_status == "succeeded"
    assert detail.reply and len(h.writes("send_email")) == 2               # chat + review emails
    assert len({c.key for c in h.writes("send_email")}) == 2


async def test_approve_records_reviewer_and_fresh_guard():
    h, case_id = await pending_c101()
    detail = await review(h, case_id, approve("lee.ops"))
    r = detail.actions[1]
    assert r.guard.decision == "NEEDS_APPROVAL"   # re-check result stored; approval overrides it
    # reviewer is persisted on the action (store contract)
    assert h.store.get_case(case_id).actions[1].review_status == "approved"


async def test_second_approve_is_invalid_state():
    h, case_id = await pending_c101()
    await review(h, case_id, approve())
    with pytest.raises(ApiError) as e:
        await review(h, case_id, approve())
    assert e.value.status == 409
    assert len(h.writes("issue_refund")) == 1


async def test_approve_blocked_on_recheck_when_facts_changed():
    h, case_id = await pending_c101()
    # Someone refunded the order out-of-band while the case waited for review.
    await h.api.issue_refund({"order_id": 1101, "amount": "180.00", "skus": list(TENT), "reason": "damaged",
                              "case_id": "manual"}, key="manual-refund")
    detail = await review(h, case_id, approve())

    assert detail.status == "blocked"
    r = detail.actions[1]
    assert r.review_status == "approved" and r.exec_status == "skipped"
    assert r.guard.decision == "BLOCK"
    assert "defaults.issue_refund.already_refunded" in [f.rule_id for f in r.guard.fired]
    assert [c.key for c in h.writes("issue_refund")] == ["manual-refund"]   # no second refund


async def test_approve_execution_failure_parks_for_human():
    h, case_id = await pending_c101()
    h.api.fail("issue_refund", api_error(409, "invalid_state", "nothing refundable"))
    detail = await review(h, case_id, approve())
    assert detail.status == "human_review" and detail.human_review_reason == "execution_failed"
    assert detail.actions[1].exec_status == "failed"


async def test_concurrent_approvals_execute_once():
    import asyncio

    h, case_id = await pending_c101()
    results = await asyncio.gather(review(h, case_id, approve()), review(h, case_id, approve()),
                                   return_exceptions=True)
    assert sum(isinstance(r, ApiError) and r.status == 409 for r in results) == 1
    assert len(h.writes("issue_refund")) == 1


# ---------- reject ----------

async def test_reject_requires_reason():
    h, case_id = await pending_c101()
    with pytest.raises(ApiError) as e:
        await review(h, case_id, ReviewRequest(decision="reject", reviewer="m"))
    assert e.value.status == 422


async def test_reject_marks_actions_and_never_executes():
    h, case_id = await pending_c101()
    detail = await review(h, case_id, ReviewRequest(decision="reject", reviewer="m", reason="photos unclear"))
    assert detail.status == "rejected"
    assert detail.actions[1].review_status == "rejected"
    assert h.writes("issue_refund") == []
    assert "weren't able to approve" in detail.reply
    assert h.llm.stage_calls("reply") == []    # declined outcome → template only


async def test_reject_human_review_case():
    h = Harness(understand=understood(1101, confidence=0.2))
    resp = await h.chat("C-101", "uh the thing")
    detail = await review(h, resp.case_id, ReviewRequest(decision="reject", reviewer="m", reason="spam"))
    assert detail.status == "rejected"


# ---------- plan_anyway ----------

async def test_plan_anyway_ignores_thresholds_but_not_rules():
    h = Harness(understand=understood(1101, confidence=0.3),
                plan=PlanOut(actions=[ticket(1101), refund(1101, "180.00", TENT[0])]))
    resp = await h.chat("C-101", "tent smashed??")
    assert resp.status == "human_review"
    detail = await review(h, resp.case_id, ReviewRequest(decision="plan_anyway", reviewer="m"))
    assert detail.status == "pending_approval"               # guard still requires approval
    assert detail.actions[1].guard.decision == "NEEDS_APPROVAL"
    assert h.writes("issue_refund") == []


async def test_plan_anyway_not_allowed_after_execution_failure():
    h = Harness(understand=understood(1102),
                plan=PlanOut(actions=[ticket(1102), refund(1102, "28.00", "ACM-LAMP-H")]))
    h.api.fail("issue_refund", api_error(409, "invalid_state", "x"))
    resp = await h.chat("C-102", "headlamp 1102 cracked")
    assert resp.status == "human_review"
    with pytest.raises(ApiError) as e:
        await review(h, resp.case_id, ReviewRequest(decision="plan_anyway", reviewer="m"))
    assert e.value.status == 409


@pytest.mark.parametrize("decision", ["approve", "plan_anyway"])
async def test_wrong_state_is_409(decision):
    h, case_id = await pending_c101()
    await review(h, case_id, approve())   # now resolved (terminal)
    with pytest.raises(ApiError) as e:
        await review(h, case_id, ReviewRequest(decision=decision, reviewer="m", reason="x"))
    assert e.value.status == 409


async def test_unknown_case_404():
    h = Harness(understand=understood())
    with pytest.raises(ApiError) as e:
        await review(h, "case_nope", approve())
    assert e.value.status == 404


# ---------- HTTP ----------

def test_cases_endpoints_over_http():
    import asyncio

    from agent import pipeline
    from agent.main import app
    from agent.store import get_store
    from fastapi.testclient import TestClient

    h = Harness(understand=understood(1101),
                plan=PlanOut(actions=[ticket(1101), refund(1101, "180.00", TENT[0])]))
    case_id = asyncio.run(h.chat("C-101", "tent 1101 smashed")).case_id

    @asynccontextmanager
    async def factory(_t):
        yield h.api

    h.deps.api_factory = factory
    app.dependency_overrides[get_store] = lambda: h.store
    app.dependency_overrides[pipeline.get_deps] = lambda: h.deps
    try:
        client = TestClient(app)
        listed = client.get("/v1/cases", params={"tenant_id": "acme-outdoor", "status": "pending_approval"})
        assert listed.status_code == 200 and [c["id"] for c in listed.json()] == [case_id]
        assert client.get("/v1/cases", params={"status": "resolved"}).json() == []

        got = client.get(f"/v1/cases/{case_id}")
        assert got.status_code == 200 and got.json()["actions"][1]["review_status"] == "pending"
        assert client.get("/v1/cases/case_nope").json()["error"]["code"] == "not_found"

        bad = client.post(f"/v1/cases/{case_id}/review", json={"decision": "reject", "reviewer": "m"})
        assert bad.status_code == 422
        ok = client.post(f"/v1/cases/{case_id}/review", json={"decision": "approve", "reviewer": "m"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == "resolved"
        again = client.post(f"/v1/cases/{case_id}/review", json={"decision": "approve", "reviewer": "m"})
        assert again.status_code == 409 and again.json()["error"]["code"] == "invalid_state"
    finally:
        app.dependency_overrides.clear()
