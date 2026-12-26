"""Contract tests (no DB): routes match docs/API.md §3; fault injection short-circuits before the DB."""

from carrier_mock.faults import set_config
from carrier_mock.main import app
from carrier_mock.schemas import FaultConfig
from fastapi.testclient import TestClient

client = TestClient(app)

EXPECTED_ROUTES = {
    ("GET", "/healthz"),
    ("GET", "/v1/tracking/{tracking_number}"),
    ("POST", "/v1/labels"),
    ("GET", "/v1/admin/faults"),
    ("POST", "/v1/admin/faults"),
    ("PUT", "/v1/admin/tracking/{tracking_number}"),
    ("POST", "/v1/admin/tracking/bulk"),
    ("POST", "/v1/admin/reset"),
}


def test_routes_match_contract():
    spec = client.get("/openapi.json").json()
    assert {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops} == EXPECTED_ROUTES


def test_fault_injection_error_5xx():
    client.post("/v1/admin/faults", json={"mode": "error_5xx", "rate": 1.0})
    try:
        r = client.get("/v1/tracking/SW1")
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "upstream_unavailable"
        assert client.get("/healthz").status_code == 200  # health never faulted
    finally:
        set_config(FaultConfig())


def test_fault_config_roundtrip():
    try:
        client.post("/v1/admin/faults", json={"mode": "flaky", "rate": 0.3})
        assert client.get("/v1/admin/faults").json() == {"mode": "flaky", "rate": 0.3, "latency_ms": 0}
    finally:
        set_config(FaultConfig())
