"""carrier-mock against the live database. Run with `make test-db`. Clears carrier.tracking."""

from __future__ import annotations

import pytest
from carrier_mock.main import app
from fastapi.testclient import TestClient

pytestmark = pytest.mark.db

TO = {"line1": "12 Pine St", "city": "Boulder", "state": "CO", "postal_code": "80302"}


@pytest.fixture
def client(live_db):
    c = TestClient(app)
    assert c.post("/v1/admin/reset").json() == {"ok": True}
    return c


def test_unknown_tracking_is_404(client):
    r = client.get("/v1/tracking/SW000000000")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_label_is_idempotent_per_reference(client):
    first = client.post("/v1/labels", json={"carrier": "parcelgo", "reference": "RS-1", "to": TO})
    assert first.status_code == 201
    tn = first.json()["tracking_number"]
    assert tn.startswith("PG9") and len(tn) == 11
    again = client.post("/v1/labels", json={"carrier": "parcelgo", "reference": "RS-1", "to": TO})
    assert again.json()["tracking_number"] == tn
    tracking = client.get(f"/v1/tracking/{tn}").json()
    assert tracking["status"] == "label_created" and tracking["events"][0]["status"] == "label_created"


def test_force_tracking_and_bulk(client):
    forced = client.put("/v1/admin/tracking/SW123", json={
        "carrier": "swiftship", "status": "delivered", "delivered_at": "2026-12-03T14:20:00Z",
        "last_scan_at": "2026-12-03T14:20:00Z",
        "events": [{"status": "delivered", "at": "2026-12-03T14:20:00Z", "location": "Boulder, CO"}]})
    assert forced.status_code == 200 and forced.json()["status"] == "delivered"
    assert client.get("/v1/tracking/SW123").json()["delivered_at"].startswith("2026-12-03T14:20:00")

    bulk = client.post("/v1/admin/tracking/bulk", json={"items": [
        {"tracking_number": "SW123", "carrier": "swiftship", "status": "lost", "reference": "S-1"},
        {"tracking_number": "PG456", "carrier": "parcelgo", "status": "in_transit", "reference": "S-2"},
    ]})
    assert bulk.json() == {"count": 2}
    assert client.get("/v1/tracking/SW123").json()["status"] == "lost"
    assert client.get("/v1/tracking/PG456").json()["status"] == "in_transit"


def test_reset_clears_tracking(client):
    client.put("/v1/admin/tracking/SW9", json={"carrier": "swiftship", "status": "in_transit"})
    client.post("/v1/admin/reset")
    assert client.get("/v1/tracking/SW9").status_code == 404
