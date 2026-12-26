"""CaseStore contract suite (store/base.py), run against MemoryCaseStore always and against
SqlCaseStore with the live DB (`make test-db`; RESETS agent.* data). Plus ids, tables vs migration,
an offline compile check of the SQL store's statements, and POST /v1/admin/reset."""

from __future__ import annotations

import importlib.util
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from agent.api.schemas import CaseDetail
from agent.main import app
from agent.models import (
    ActionDecision,
    Evidence,
    ExtractedRequest,
    FiredRule,
    GuardDecision,
    Passage,
    PlannedAction,
)
from agent.policy.facts import OpenCase
from agent.store import (
    OPEN_STATUSES,
    CaseNotFound,
    CaseStore,
    MemoryCaseStore,
    SqlCaseStore,
    get_store,
    new_case_id,
)
from agent.store import tables as T
from fastapi.testclient import TestClient
from sqlalchemy import DefaultClause, select
from sqlalchemy.dialects import postgresql

ROOT = Path(__file__).resolve().parents[3]
TENANT, OTHER_TENANT = "zz-store-test", "zz-store-other"
CUST, OTHER_CUST = "C-1", "C-2"
CITE = "acme-outdoor/policy/returns-and-refunds#damaged-items@v1"


# ---------- builders ----------

def guard(decision: str = "ALLOW", *rule_ids: str) -> GuardDecision:
    kind = "block" if decision == "BLOCK" else "require_approval"
    return GuardDecision(decision=decision,  # type: ignore[arg-type]
                         fired=[FiredRule(rule_id=r, kind=kind, reason=f"why {r}", source="policy/x#y")
                                for r in rule_ids])


def decision(tool: str = "create_ticket", verdict: str = "ALLOW", order_id: Any = 4412,
             **args: Any) -> ActionDecision:
    fired = ("defaults.issue_refund.auto_refund_limit",) if verdict != "ALLOW" else ()
    base = {} if order_id is None else {"order_id": order_id}
    return ActionDecision(
        action=PlannedAction(tool=tool, intent="damaged_item", args={**base, **args},  # type: ignore[arg-type]
                             citation_ids=[CITE], reason=f"{tool} because"),
        guard=guard(verdict, *fired),
    )


EXTRACTED = ExtractedRequest(intents=["damaged_item"], order_ids=[4412], product_hints=["tent"],
                             search_queries=["damaged item refund"], confidence=0.93)
PASSAGES = [Passage(citation_id=CITE, corpus="policy", section_path="Returns > Damaged Items",
                    content="Report damage within 7 days.", score=0.82)]


# ---------- fixtures ----------

@pytest.fixture(params=["memory", pytest.param("sql", marks=pytest.mark.db)])
def store(request) -> CaseStore:
    if request.param == "memory":
        s: CaseStore = MemoryCaseStore()
    else:
        request.getfixturevalue("live_db")
        s = SqlCaseStore()
    s.reset()
    yield s
    s.reset()


def new_case(store: CaseStore, tenant: str = TENANT, customer: str = CUST, **kw: Any) -> str:
    return store.create_case(tenant_id=tenant, customer_id=customer, message="Order 4412 arrived smashed",
                             evidence=kw.pop("evidence", Evidence()), **kw)


def get(store: CaseStore, case_id: str) -> CaseDetail:
    detail = store.get_case(case_id)
    assert detail is not None
    return detail


def executed_at(store: CaseStore, case_id: str, seq: int) -> datetime | None:
    if isinstance(store, MemoryCaseStore):
        return next(a for a in store._actions[case_id] if a["seq"] == seq)["executed_at"]
    from agent.db import new_session

    with new_session() as s:
        return s.scalar(select(T.case_actions.c.executed_at)
                        .where(T.case_actions.c.case_id == case_id, T.case_actions.c.seq == seq))


# ---------- create / get ----------

def test_create_and_get_round_trip(store):
    case_id = new_case(store, evidence=Evidence(photo=True))
    d = get(store, case_id)
    assert d.id == case_id and d.tenant_id == TENANT and d.customer_id == CUST
    assert d.status == "processing" and d.message == "Order 4412 arrived smashed"
    assert d.evidence == Evidence(photo=True)
    assert (d.parent_case_id, d.extracted, d.human_review_reason, d.decision, d.reply) == (None,) * 5
    assert d.passages == [] and d.actions == [] and d.needs_more_info == []
    assert d.created_at.tzinfo is not None and d.updated_at >= d.created_at


def test_get_missing_case_is_none(store):
    assert store.get_case("case_DOESNOTEXIST0000000000000") is None


def test_parent_case_link(store):
    parent = new_case(store)
    child = new_case(store, parent_case_id=parent)
    assert get(store, child).parent_case_id == parent
    with pytest.raises(CaseNotFound):
        new_case(store, parent_case_id="case_MISSING")


# ---------- update_case ----------

def test_update_case_all_fields_round_trip(store):
    case_id = new_case(store)
    before = get(store, case_id).updated_at
    store.update_case(case_id, status="pending_approval", extracted=EXTRACTED,
                      human_review_reason="low_confidence", passages=PASSAGES,
                      needs_more_info=["photo of the damage"], decision="NEEDS_APPROVAL",
                      reply="We are on it.")
    d = get(store, case_id)
    assert d.status == "pending_approval" and d.extracted == EXTRACTED and d.passages == PASSAGES
    assert d.human_review_reason == "low_confidence" and d.needs_more_info == ["photo of the damage"]
    assert d.decision == "NEEDS_APPROVAL" and d.reply == "We are on it."
    assert d.updated_at > before

    store.update_case(case_id, extracted=None, passages=None, decision=None)
    d2 = get(store, case_id)
    assert d2.extracted is None and d2.passages == [] and d2.decision is None
    assert d2.updated_at > d.updated_at and d2.created_at == d.created_at


def test_update_case_accepts_plain_dicts(store):
    case_id = new_case(store)
    store.update_case(case_id, extracted=EXTRACTED.model_dump(), passages=[p.model_dump() for p in PASSAGES])
    d = get(store, case_id)
    assert d.extracted == EXTRACTED and d.passages == PASSAGES


def test_update_case_errors(store):
    case_id = new_case(store)
    with pytest.raises(ValueError, match="nope"):
        store.update_case(case_id, nope=1)
    with pytest.raises(ValueError):
        store.update_case(case_id, status="exploded")
    with pytest.raises(ValueError):
        store.update_case(case_id, decision="MAYBE")
    with pytest.raises(CaseNotFound):
        store.update_case("case_MISSING", status="resolved")
    assert get(store, case_id).status == "processing"


# ---------- actions ----------

def test_save_actions_maps_seq_and_review_status(store):
    case_id = new_case(store)
    views = store.save_actions(case_id, [
        decision("create_ticket", "ALLOW", category="damaged_item"),
        decision("issue_refund", "NEEDS_APPROVAL", amount=Decimal("180.00"), skus=["ACM-TENT-X2"]),
        decision("reship_order", "BLOCK", skus=["ACM-TENT-X2"]),
    ])
    assert [(v.seq, v.tool, v.review_status, v.exec_status, v.result) for v in views] == [
        (1, "create_ticket", "none", "not_run", None),
        (2, "issue_refund", "pending", "not_run", None),
        (3, "reship_order", "none", "not_run", None),
    ]
    stored = get(store, case_id).actions
    assert stored == views
    refund = stored[1]
    assert refund.args == {"order_id": 4412, "amount": "180.00", "skus": ["ACM-TENT-X2"]}
    assert (refund.citation_ids, refund.reason) == ([CITE], "issue_refund because")
    assert refund.intent == "damaged_item"
    assert refund.guard == guard("NEEDS_APPROVAL", "defaults.issue_refund.auto_refund_limit")


def test_save_actions_replaces(store):
    case_id = new_case(store)
    store.save_actions(case_id, [decision("create_ticket"), decision("issue_refund", "NEEDS_APPROVAL")])
    store.update_action(case_id, 1, exec_status="succeeded", result={"ticket_id": "T-1"})
    views = store.save_actions(case_id, [decision("reship_order", "NEEDS_APPROVAL")])
    assert [(v.seq, v.tool, v.exec_status, v.result) for v in views] == [(1, "reship_order", "not_run", None)]
    assert get(store, case_id).actions == views
    assert store.save_actions(case_id, []) == [] and get(store, case_id).actions == []
    with pytest.raises(CaseNotFound):
        store.save_actions("case_MISSING", [decision()])


def test_update_action_fields_and_executed_at(store):
    case_id = new_case(store)
    store.save_actions(case_id, [decision("create_ticket"), decision("issue_refund", "NEEDS_APPROVAL")])
    store.update_action(case_id, 2, review_status="approved", reviewer="maria.ops", review_reason="fine",
                        guard=guard("ALLOW"))
    assert executed_at(store, case_id, 2) is None
    store.update_action(case_id, 2, exec_status="succeeded",
                        result={"refund_id": "R-1", "amount": Decimal("1.50")})
    store.update_action(case_id, 1, exec_status="failed", error="business-api 502")
    a1, a2 = get(store, case_id).actions
    assert (a2.review_status, a2.exec_status, a2.result) == ("approved", "succeeded",
                                                             {"refund_id": "R-1", "amount": "1.50"})
    assert a2.guard == guard("ALLOW")
    assert a1.exec_status == "failed"
    assert executed_at(store, case_id, 1) is not None and executed_at(store, case_id, 2) is not None

    case2 = new_case(store)
    store.save_actions(case2, [decision()])
    store.update_action(case2, 1, exec_status="skipped")
    assert executed_at(store, case2, 1) is None


def test_update_action_errors(store):
    case_id = new_case(store)
    store.save_actions(case_id, [decision()])
    with pytest.raises(ValueError, match="tool"):
        store.update_action(case_id, 1, tool="issue_refund")
    with pytest.raises(ValueError):
        store.update_action(case_id, 1, exec_status="exploded")
    with pytest.raises(CaseNotFound):
        store.update_action(case_id, 2, review_status="approved")
    with pytest.raises(CaseNotFound):
        store.update_action("case_MISSING", 1, review_status="approved")


# ---------- messages ----------

def test_add_message(store):
    case_id = new_case(store)
    store.add_message(case_id, "customer", "hello")
    store.add_message(case_id, "agent", "hi there")
    assert [(m["role"], m["content"]) for m in store.messages(case_id)] == [  # type: ignore[attr-defined]
        ("customer", "hello"), ("agent", "hi there")]
    with pytest.raises(ValueError):
        store.add_message(case_id, "system", "x")
    with pytest.raises(CaseNotFound):
        store.add_message("case_MISSING", "customer", "x")


# ---------- list ----------

def test_list_cases_order_filters_limit(store):
    a = new_case(store)
    b = new_case(store, tenant=OTHER_TENANT)
    c = new_case(store)
    store.update_case(a, status="resolved", decision="ALLOW")
    assert [s.id for s in store.list_cases()] == [c, b, a]
    assert [s.id for s in store.list_cases(tenant_id=TENANT)] == [c, a]
    assert [s.id for s in store.list_cases(statuses=["resolved", "blocked"])] == [a]
    assert [s.id for s in store.list_cases(tenant_id=OTHER_TENANT, statuses=["resolved"])] == []
    assert [s.id for s in store.list_cases(limit=2)] == [c, b]
    summary = store.list_cases(statuses=["resolved"])[0]
    assert (summary.decision, summary.message) == ("ALLOW", "Order 4412 arrived smashed")


# ---------- open_cases ----------

def _pending_case(store: CaseStore, *decisions: ActionDecision, status: str = "pending_approval",
                  tenant: str = TENANT, customer: str = CUST) -> str:
    case_id = new_case(store, tenant=tenant, customer=customer)
    store.save_actions(case_id, list(decisions))
    store.update_case(case_id, status=status)
    return case_id


def test_open_cases(store):
    assert {"processing", "pending_approval", "human_review"} == OPEN_STATUSES
    first = _pending_case(
        store,
        decision("create_ticket", "ALLOW"),                                   # not pending: ignored
        decision("issue_refund", "NEEDS_APPROVAL", amount="180.00"),
        decision("reship_order", "NEEDS_APPROVAL", order_id=5000),
        decision("issue_refund", "NEEDS_APPROVAL", order_id=4412, amount="5.00"),  # same group, deduped
        decision("cancel_order", "NEEDS_APPROVAL", order_id=None),
    )
    second = _pending_case(store, decision("issue_refund", "NEEDS_APPROVAL", order_id="4413"))
    parked = _pending_case(store, decision("issue_refund", "NEEDS_APPROVAL", order_id=4414),
                           status="human_review")                           # execution_failed: still open
    _pending_case(store, decision("issue_refund", "NEEDS_APPROVAL"), status="resolved")   # terminal: not open
    _pending_case(store, decision("create_ticket", "ALLOW"))                        # nothing pending
    _pending_case(store, decision("issue_refund", "NEEDS_APPROVAL"), customer=OTHER_CUST)
    _pending_case(store, decision("issue_refund", "NEEDS_APPROVAL"), tenant=OTHER_TENANT)
    approved = _pending_case(store, decision("issue_refund", "NEEDS_APPROVAL"))
    store.update_action(approved, 1, review_status="approved")

    assert store.open_cases(tenant_id=TENANT, customer_id=CUST) == [
        OpenCase(case_id=first, order_id=4412, tools=["issue_refund"]),
        OpenCase(case_id=first, order_id=5000, tools=["reship_order"]),
        OpenCase(case_id=first, order_id=None, tools=["cancel_order"]),
        OpenCase(case_id=second, order_id=4413, tools=["issue_refund"]),
        OpenCase(case_id=parked, order_id=4414, tools=["issue_refund"]),
    ]
    rest = store.open_cases(tenant_id=TENANT, customer_id=CUST, exclude=[first])
    assert [o.case_id for o in rest] == [second, parked]
    assert store.open_cases(tenant_id=TENANT, customer_id=CUST, exclude={first, second, parked}) == []
    assert store.open_cases(tenant_id=TENANT, customer_id="C-nobody") == []


# ---------- reset / ids ----------

def test_reset_deletes_everything(store):
    parent = new_case(store)
    child = new_case(store, parent_case_id=parent)
    store.save_actions(child, [decision()])
    store.add_message(child, "customer", "x")
    store.reset()
    assert store.list_cases() == [] and store.get_case(child) is None


def test_case_ids_are_ulids_and_increase(store):
    ids = [new_case(store) for _ in range(5)]
    assert all(re.fullmatch(r"case_[0-9A-HJKMNP-TV-Z]{26}", i) for i in ids)
    assert ids == sorted(ids)


def test_new_case_id_format_and_monotonic():
    ids = [new_case_id() for _ in range(2000)]
    assert all(re.fullmatch(r"case_[0-7][0-9A-HJKMNP-TV-Z]{25}", i) for i in ids)
    assert ids == sorted(ids) and len(set(ids)) == len(ids)


# ---------- memory specifics ----------

def test_memory_store_isolates_callers():
    store = MemoryCaseStore()
    case_id = new_case(store)
    extracted = EXTRACTED.model_copy(deep=True)
    store.update_case(case_id, extracted=extracted, needs_more_info=(nmi := ["a"]))
    d = decision("issue_refund", "NEEDS_APPROVAL", skus=["X"])
    views = store.save_actions(case_id, [d])
    result = {"nested": {"k": 1}}
    store.update_action(case_id, 1, result=result)

    extracted.order_ids.append(9)
    nmi.append("b")
    d.action.args["skus"].append("Y")
    views[0].args["skus"].append("Z")
    result["nested"]["k"] = 2
    detail = get(store, case_id)
    detail.actions[0].args["skus"].clear()
    detail.actions[0].result["nested"]["k"] = 3
    detail.actions[0].guard.fired.clear()
    detail.extracted.order_ids.clear()
    detail.needs_more_info.append("c")

    again = get(store, case_id)
    assert again.extracted == EXTRACTED and again.needs_more_info == ["a"]
    assert again.actions[0].args == {"order_id": 4412, "skus": ["X"]}
    assert again.actions[0].result == {"nested": {"k": 1}}
    assert again.actions[0].guard == guard("NEEDS_APPROVAL", "defaults.issue_refund.auto_refund_limit")


# ---------- tables vs migration ----------

class _Recorder:
    def __init__(self) -> None:
        self.tables: dict[str, tuple] = {}

    def create_table(self, name, *items, schema=None, **kw):
        self.tables[name] = items

    def create_index(self, *a, **kw):
        pass


def test_tables_match_migration_checks_and_defaults():
    path = ROOT / "migrations" / "versions" / "0005_agent_tables.py"
    spec = importlib.util.spec_from_file_location("m0005", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.op = rec = _Recorder()
    module.upgrade()
    assert set(rec.tables) == {t.name for t in T.metadata.sorted_tables}
    for name, items in rec.tables.items():
        table = T.metadata.tables[f"agent.{name}"]
        checks = {i.name: str(i.sqltext) for i in items if i.__class__.__name__ == "CheckConstraint"}
        assert checks == {c.name: str(c.sqltext) for c in table.constraints
                          if c.__class__.__name__ == "CheckConstraint"}, name
        defaults = {i.name: str(i.server_default.arg) for i in items
                    if isinstance(getattr(i, "server_default", None), DefaultClause)}
        assert defaults == {c.name: str(c.server_default.arg) for c in table.columns
                            if isinstance(c.server_default, DefaultClause)}, name


# ---------- SqlCaseStore offline: every statement compiles for Postgres ----------

class _Result:
    rowcount = 1

    def first(self):
        return object()

    def scalar(self):
        return None

    def __iter__(self):
        return iter(())


class _FakeSession:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def begin(self):
        return self

    def execute(self, stmt, params=None):
        self.log.append(str(stmt.compile(dialect=postgresql.dialect())))
        return _Result()


def test_sql_store_statements_compile_offline():
    log: list[str] = []
    store = SqlCaseStore(lambda: _FakeSession(log))
    case_id = store.create_case(tenant_id=TENANT, customer_id=CUST, message="m", evidence=Evidence(),
                                parent_case_id="case_PARENT")
    store.update_case(case_id, status="resolved", extracted=EXTRACTED, passages=PASSAGES)
    store.save_actions(case_id, [decision(), decision("issue_refund", "NEEDS_APPROVAL")])
    store.update_action(case_id, 1, exec_status="succeeded", guard=guard("ALLOW"))
    store.add_message(case_id, "agent", "x")
    store.list_cases(tenant_id=TENANT, statuses=["resolved"], limit=5)
    store.open_cases(tenant_id=TENANT, customer_id=CUST, exclude=[case_id])
    store.reset()
    sql = "\n".join(log)
    assert "greatest(now(), agent.cases.updated_at +" in sql
    assert "FOR UPDATE" in sql and "DELETE FROM agent.case_actions" in sql
    assert "executed_at=now()" in sql and "DELETE FROM agent.cases" in sql
    assert "agent.cases.id NOT IN" in sql


# ---------- admin reset ----------

def test_admin_reset_clears_store():
    store = MemoryCaseStore()
    new_case(store)
    app.dependency_overrides[get_store] = lambda: store
    try:
        r = TestClient(app).post("/v1/admin/reset")
    finally:
        app.dependency_overrides.pop(get_store, None)
    assert r.status_code == 200 and r.json() == {"reset": True}
    assert store.list_cases() == []
