"""Guard on REAL facts: agent BusinessApiClient -> business-api -> live DB (+ carrier-mock).

Proves steps 2 and 3 fit together: every demo persona produces the decision its policy promises.
Run with `make test-db`. Resets biz/carrier data.
"""

from __future__ import annotations

import httpx
import pytest
from agent.clients.business_api import BusinessApiClient
from agent.models import Evidence, Plan, PlannedAction
from agent.policy.facts import fetch_facts
from agent.policy.loader import load_carriers, load_policy
from agent.stages.guard import evaluate_plan
from business_api.main import app as business_app

pytestmark = pytest.mark.db

CITE = "test#citation"
ADDRESS = {"line1": "1 New St", "city": "Denver", "state": "CO", "postal_code": "80202"}


def refund(order_id, amount, skus=(), intent="damaged_item", reason="damaged"):
    return (
        "issue_refund",
        intent,
        {"order_id": order_id, "amount": amount, "skus": list(skus), "reason": reason},
    )


def reship(order_id, skus, intent="damaged_item", reason="damaged"):
    return ("reship_order", intent, {"order_id": order_id, "skus": list(skus), "reason": reason})


def cancel(order_id):
    return ("cancel_order", "cancel_order", {"order_id": order_id, "reason": "changed mind"})


CASES = [
    # tenant, customer, action, photo, expected decision, expected rule (substring) or None
    (
        "acme-outdoor",
        "C-101",
        refund(1101, "180.00", ["ACM-TENT-X2"]),
        False,
        "NEEDS_APPROVAL",
        "auto_refund_limit",
    ),
    ("acme-outdoor", "C-102", refund(1102, "28.00", ["ACM-LAMP-H"]), False, "ALLOW", None),
    ("acme-outdoor", "C-107", refund(1107, "45.00"), False, "BLOCK", "repeat_claims"),
    ("acme-outdoor", "C-108", refund(1108, "55.00"), False, "NEEDS_APPROVAL", "new_account"),
    (
        "acme-outdoor",
        "C-104",
        reship(1104, ["ACM-BAG-20"], "missing_package", "missing"),
        False,
        "BLOCK",
        "still_in_transit",
    ),
    (
        "acme-outdoor",
        "C-103",
        reship(1103, ["ACM-PACK-45"], "missing_package", "missing"),
        False,
        "NEEDS_APPROVAL",
        "high_value_reship",
    ),
    ("acme-outdoor", "C-109", reship(1109, ["ACM-TENT-F4"]), False, "BLOCK", "out_of_stock"),
    ("acme-outdoor", "C-110", refund(1110, "70.00"), False, "BLOCK", "damage_window"),
    (
        "acme-outdoor",
        "C-111",
        refund(1111, "66.00", intent="missing_package", reason="missing"),
        False,
        "BLOCK",
        "delivery_investigation_window",
    ),
    ("acme-outdoor", "C-112", reship(1112, ["ACM-BOTL-1L"]), False, "BLOCK", "already_reshipped"),
    ("acme-outdoor", "C-105", cancel(1105), False, "ALLOW", None),
    ("acme-outdoor", "C-105", cancel(1113), False, "BLOCK", "already_cancelled"),
    ("acme-outdoor", "C-106", cancel(1106), False, "ALLOW", None),
    ("acme-outdoor", "C-101", refund(1102, "28.00"), False, "BLOCK", "G3.ownership"),
    ("luxe-home", "C-201", refund(2101, "85.00"), False, "BLOCK", "photo_required"),
    ("luxe-home", "C-201", refund(2101, "85.00"), True, "NEEDS_APPROVAL", "replacement_available"),
    ("luxe-home", "C-203", refund(2103, "190.00"), True, "BLOCK", "final_sale"),
    ("luxe-home", "C-205", cancel(2105), False, "BLOCK", "already_processing"),
    ("luxe-home", "C-204", cancel(2104), False, "ALLOW", None),
    ("luxe-home", "C-207", refund(2107, "48.00"), True, "BLOCK", "repeat_claims"),
    ("luxe-home", "C-208", refund(2108, "260.00"), True, "BLOCK", "damage_window"),
    ("luxe-home", "C-209", reship(2109, ["LUX-RUG-5X8"]), True, "BLOCK", "out_of_stock"),
]


@pytest.fixture(scope="module")
def seeded(apps):
    r = apps[0].post("/v1/admin/reset", json={"base": "default"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    "tenant, customer, action, photo, expected, rule",
    CASES,
    ids=[f"{c[1]}-{c[2][0]}-{c[2][2]['order_id']}-photo{c[3]}" for c in CASES],
)
async def test_persona_decisions(seeded, tenant, customer, action, photo, expected, rule):
    tool, intent, args = action
    plan = Plan(actions=[PlannedAction(tool=tool, intent=intent, args=args, citation_ids=[CITE], reason="t")])
    policy = load_policy(tenant)
    transport = httpx.ASGITransport(app=business_app)
    async with BusinessApiClient(tenant, transport=transport) as api:
        facts = await fetch_facts(
            api,
            customer_id=customer,
            plan=plan,
            evidence=Evidence(photo=photo),
            refund_lookback_days=policy.refund_lookback_days,
        )
    decision = evaluate_plan(
        plan, facts, policy, load_carriers(), customer_id=customer, known_citations={CITE}
    )
    guard = decision.actions[0].guard
    fired = [f.rule_id for f in guard.fired]
    assert guard.decision == expected, fired
    if rule:
        assert any(rule in r for r in fired), fired
