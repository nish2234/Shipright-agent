"""Demo mode (DEMO_MODE=1): the agent-service runs end to end with no DB and no business-api.

Real wiring under test (get_settings → get_deps / get_store / get_api_factory / admin reset);
only the LLM is scripted (get_llm is monkeypatched: no Gemini calls).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from agent import pipeline
from agent.config import get_settings
from agent.devtools import demo
from agent.devtools.fakes import cite
from agent.llm.base import ScriptedLLM
from agent.llm.schemas import PlanActionOut, PlanOut, ReplyOut, UnderstandOut
from agent.main import app
from agent.store import get_store
from fastapi.testclient import TestClient

DAMAGED = cite("acme-outdoor", "damaged-items")


def _clear_caches() -> None:
    get_settings.cache_clear()
    pipeline.get_deps.cache_clear()
    get_store.cache_clear()
    demo.get_world.cache_clear()


def _action(tool: str, **args: Any) -> PlanActionOut:
    return PlanActionOut(tool=tool, intent="damaged_item", args_json=json.dumps(args),  # type: ignore[arg-type]
                         citation_ids=[DAMAGED], reason="per policy")


@pytest.fixture
def llm() -> ScriptedLLM:
    return ScriptedLLM(
        understand=UnderstandOut(intents=["damaged_item"], order_ids=[1101], product_hints=[],
                                 search_queries=["damaged item refund"], confidence=0.93),
        plan=PlanOut(actions=[
            _action("create_ticket", order_id=1101, category="damaged_item",
                    summary="Tent arrived damaged", priority="normal"),
            _action("issue_refund", order_id=1101, amount="180.00", skus=["ACM-TENT-X2"],
                    reason="damaged"),
        ]),
        reply=ReplyOut(subject="Your order 1101", body="Thanks, our team is on it."),
    )


@pytest.fixture
def demo_client(monkeypatch, llm):
    import agent.llm.agents as agents

    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.delenv("DATABASE_URL", raising=False)  # demo mode must not need it
    monkeypatch.setattr(agents, "get_llm", lambda: llm)
    _clear_caches()
    try:
        with TestClient(app) as client:  # runs the lifespan (tenant validation + world build)
            yield client
    finally:
        monkeypatch.undo()
        _clear_caches()


def test_meta_reports_demo_mode(demo_client):
    r = demo_client.get("/v1/meta")
    assert r.status_code == 200
    body = r.json()
    assert body["demo_mode"] is True
    assert set(body["models"]) == {"understand", "plan", "reply"}
    assert all(isinstance(m, str) and m for m in body["models"].values())


@pytest.mark.parametrize(("tenant", "first", "order_id"), [
    ("acme-outdoor", "C-101", 1101),
    ("luxe-home", "C-201", 2101),
])
def test_tenant_proxies_served_from_demo_data(demo_client, tenant, first, order_id):
    r = demo_client.get(f"/v1/tenants/{tenant}/customers")
    assert r.status_code == 200, r.text
    customers = r.json()
    assert customers[0]["id"] == first  # demo personas, in id order
    assert [c["id"] for c in customers] == sorted(c["id"] for c in customers)

    r = demo_client.get(f"/v1/tenants/{tenant}/customers/{first}/orders")
    assert r.status_code == 200, r.text
    assert [o["id"] for o in r.json()] == [order_id]
    assert demo_client.get("/v1/tenants/nope/customers").status_code == 404


def test_chat_review_and_reset_in_demo_mode(demo_client, llm):
    world = demo.get_world()
    assert pipeline.get_deps().llm is llm and get_store() is world.store

    r = demo_client.post("/v1/chat", json={"tenant_id": "acme-outdoor", "customer_id": "C-101",
                                           "message": "My tent from order 1101 arrived smashed"})
    assert r.status_code == 200, r.text
    chat = r.json()
    assert chat["status"] == "pending_approval"
    acme = world.apis["acme-outdoor"]
    assert [t["order_id"] for t in acme.snapshot()["tickets"]] == [1101]  # ALLOW ran right away
    assert acme.snapshot()["refunds"] == []                               # $180 waits for review

    listed = demo_client.get("/v1/cases").json()
    assert [(c["id"], c["status"]) for c in listed] == [(chat["case_id"], "pending_approval")]

    r = demo_client.post(f"/v1/cases/{chat['case_id']}/review",
                         json={"decision": "approve", "reviewer": "demo"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "resolved"
    refunds = acme.snapshot()["refunds"]
    assert [(rf["order_id"], rf["amount"]) for rf in refunds] == [(1101, "180.00")]

    r = demo_client.post("/v1/admin/reset")
    assert r.status_code == 200 and r.json() == {"reset": True}
    assert demo_client.get("/v1/cases").json() == []
    fresh = world.apis["acme-outdoor"]
    assert fresh is not acme
    assert fresh.snapshot()["refunds"] == [] and fresh.orders[1101]["refunds"] == []
    # The cached pipeline deps keep working on the fresh data.
    assert pipeline.get_deps().store is world.store


def test_non_demo_tenant_proxy_uses_business_api_client(monkeypatch):
    """No regression: outside demo mode the proxies go through BusinessApiClient (HTTP)."""
    import agent.clients.business_api as business_api

    created: list[str] = []

    class RecordingClient:
        def __init__(self, tenant_id: str):
            created.append(tenant_id)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def list_customers(self) -> list[dict]:
            return [{"id": "C-1", "name": "Ann", "email": "ann@example.com"}]

    _clear_caches()
    assert get_settings().demo_mode is False
    assert pipeline.get_api_factory() is business_api.BusinessApiClient
    monkeypatch.setattr(business_api, "BusinessApiClient", RecordingClient)
    r = TestClient(app).get("/v1/tenants/acme-outdoor/customers")
    assert r.status_code == 200, r.text
    assert r.json() == [{"id": "C-1", "name": "Ann", "email": "ann@example.com"}]
    assert created == ["acme-outdoor"]
    assert TestClient(app).get("/v1/meta").json()["demo_mode"] is False


def test_database_url_required_outside_demo_mode(monkeypatch):
    from agent.config import Settings

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DEMO_MODE", raising=False)
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings(_env_file=None)
    assert Settings(_env_file=None, demo_mode=True).database_url == ""
