"""Skeleton contract tests for agent-service (docs/API.md §4)."""

from agent.main import app
from fastapi.testclient import TestClient

client = TestClient(app)

EXPECTED_ROUTES = {
    ("GET", "/healthz"),
    ("GET", "/v1/meta"),
    ("GET", "/v1/tenants"),
    ("GET", "/v1/tenants/{tenant_id}/customers"),
    ("GET", "/v1/tenants/{tenant_id}/customers/{customer_id}/orders"),
    ("POST", "/v1/chat"),
    ("GET", "/v1/cases"),
    ("GET", "/v1/cases/{case_id}"),
    ("POST", "/v1/cases/{case_id}/review"),
    ("GET", "/v1/evals/latest"),
    ("POST", "/v1/admin/reset"),
}


def test_routes_match_contract():
    spec = client.get("/openapi.json").json()
    assert {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops} == EXPECTED_ROUTES


def test_tenants_listed_from_tenants_dir():
    r = client.get("/v1/tenants")
    assert r.status_code == 200
    assert r.json() == [
        {"tenant_id": "acme-outdoor", "display_name": "Acme Outdoor"},
        {"tenant_id": "luxe-home", "display_name": "Luxe Home"},
    ]


def test_unknown_tenant_404():
    r = client.get("/v1/tenants/nope/customers")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_shared_folder_is_not_a_tenant():
    assert client.get("/v1/tenants/_shared/customers").status_code == 404


def test_chat_validates_and_runs_pipeline():
    from contextlib import asynccontextmanager

    from agent import pipeline
    from agent.llm.base import ScriptedLLM
    from agent.llm.schemas import PlanOut, ReplyOut, UnderstandOut
    from agent.store.memory import MemoryCaseStore
    from fakes import FakeBusinessApi, FakeRetriever

    assert client.post("/v1/chat", json={"tenant_id": "acme-outdoor"}).status_code == 422

    api = FakeBusinessApi.demo("acme-outdoor")

    @asynccontextmanager
    async def factory(_tenant_id: str):
        yield api

    llm = ScriptedLLM(
        understand=UnderstandOut(intents=["where_is_my_order"], order_ids=[1104],
                                 search_queries=["tracking"], confidence=0.9),
        plan=PlanOut(), reply=ReplyOut(subject="Order 1104", body="It is on its way."))
    deps = pipeline.PipelineDeps(store=MemoryCaseStore(), llm=llm, retriever=FakeRetriever(),
                                 api_factory=factory)
    app.dependency_overrides[pipeline.get_deps] = lambda: deps
    try:
        body = {"tenant_id": "acme-outdoor", "customer_id": "C-104", "message": "Where is 1104?"}
        r = client.post("/v1/chat", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "resolved" and r.json()["case_id"].startswith("case_")

        r = client.post("/v1/chat", json={**body, "customer_id": "C-999"})
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    finally:
        app.dependency_overrides.clear()


def test_review_rejects_unknown_decision():
    r = client.post("/v1/cases/case_x/review", json={"decision": "yolo", "reviewer": "m"})
    assert r.status_code == 422


def test_cors_allows_local_dev_origins_only():
    def preflight(origin: str) -> int:
        return client.options("/v1/tenants", headers={
            "Origin": origin, "Access-Control-Request-Method": "GET"}).status_code
    assert preflight("http://localhost:5173") == 200
    assert preflight("http://localhost:5174") == 200      # Vite fallback port
    assert preflight("http://127.0.0.1:5173") == 200
    assert preflight("https://evil.example") == 400
