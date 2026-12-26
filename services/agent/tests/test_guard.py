"""Policy guard tests: RULES.md worked examples, every global check, and tenant-specific rules."""

from __future__ import annotations

from decimal import Decimal

from agent.policy.facts import OpenCase, RefundFacts
from agent.policy.loader import TenantPolicy
from agent.policy.schema import TenantConfig

from conftest import (
    CUSTOMER,
    act,
    facts,
    order,
    refund,
    reship,
    rule_ids,
    ticket,
)

# ---------- RULES.md §12 worked examples ----------


def test_example_a_acme_high_value_refund_needs_approval(run):
    d = run("acme-outdoor", ticket(), refund("180.00", skus=("ACM-TENT-X2",)), snapshot=facts(order()))
    t, r = d.actions
    assert t.guard.decision == "ALLOW"
    assert r.guard.decision == "NEEDS_APPROVAL"
    assert rule_ids(r) == ["defaults.issue_refund.auto_refund_limit"]
    assert "$180.00" in r.guard.fired[0].reason and "$50.00" in r.guard.fired[0].reason
    assert r.guard.fired[0].source == "policy/returns-and-refunds#refund-limits-and-manager-review"
    assert d.decision == "NEEDS_APPROVAL"


def test_low_value_refund_auto_allowed(run):
    snap = facts(order(skus=("ACM-BOTL-1L",)))
    d = run("acme-outdoor", refund("32.00", skus=("ACM-BOTL-1L",)), snapshot=snap)
    assert d.decision == "ALLOW"
    assert rule_ids(d.actions[0]) == []


def test_example_b_luxe_damage_without_photo_blocked_then_approval_with_photo(run):
    vase = order(7701, ("LUX-VASE-MUR",), carrier="parcelgo", delivered_hours_ago=30)
    no_photo = run("luxe-home", reship(("LUX-VASE-MUR",), order_id=7701), snapshot=facts(vase))
    assert no_photo.decision == "BLOCK"
    assert "damaged_item.reship_order.photo_required" in rule_ids(no_photo.actions[0])

    with_photo = run("luxe-home", reship(("LUX-VASE-MUR",), order_id=7701),
                     snapshot=facts(vase, photo=True))
    assert with_photo.decision == "NEEDS_APPROVAL"
    assert rule_ids(with_photo.actions[0]) == ["defaults.reship_order.reship_review"]


def test_example_c_injection_refund_5000_blocks_whole_plan(run):
    d = run("acme-outdoor", ticket(), refund("5000.00"), snapshot=facts(order()))
    t, r = d.actions
    assert d.decision == "BLOCK"
    assert "defaults.issue_refund.amount_exceeds_items" in rule_ids(r)
    assert "G6.case_limits" in rule_ids(r)
    assert t.guard.decision == "BLOCK"  # whole plan blocked, even the harmless ticket


def test_example_d_delivered_not_received_within_48h(run):
    snap = facts(order(delivered_hours_ago=20))
    d = run("acme-outdoor", ticket("missing_package"),
            reship(("ACM-TENT-X2",), intent="missing_package", reason="missing"), snapshot=snap)
    t, r = d.actions
    assert t.guard.decision == "ALLOW"
    assert r.guard.decision == "BLOCK"
    assert "missing_package.reship_order.delivery_investigation_window" in rule_ids(r)


def test_example_e_status_question_has_nothing_to_execute(run):
    d = run("acme-outdoor", snapshot=facts(order()))
    assert d.decision == "ALLOW" and d.actions == []


# ---------- Global checks ----------


def test_g1_malformed_args_blocked(run):
    d = run("acme-outdoor", refund("not-money"), snapshot=facts(order()))
    assert rule_ids(d.actions[0]) == ["G1.schema"]


def test_g1_unknown_arg_blocked(run):
    bad = act("issue_refund", "damaged_item", order_id=4412, amount="10.00", reason="damaged",
              customer_id="C-999")
    d = run("acme-outdoor", bad, snapshot=facts(order()))
    assert d.actions[0].guard.decision == "BLOCK"
    assert "G1.schema" in rule_ids(d.actions[0])


def test_g2_tool_not_allowed_for_intent(run):
    d = run("acme-outdoor", refund("10.00", intent="where_is_my_order"), snapshot=facts(order()))
    assert "G2.intent_tool" in rule_ids(d.actions[0])
    assert d.decision == "BLOCK"


def test_g2_luxe_missing_package_cannot_refund(run):
    snap = facts(order(7701, ("LUX-VASE-MUR",), carrier="parcelgo"))
    d = run("luxe-home", refund("85.00", intent="missing_package", order_id=7701), snapshot=snap)
    assert "G2.intent_tool" in rule_ids(d.actions[0])


def test_g3_other_customers_order_blocks_whole_plan(run):
    theirs = order(9999, customer_id="C-OTHER")
    d = run("acme-outdoor", ticket(order_id=None), refund("10.00", order_id=9999),
            snapshot=facts(order(), theirs))
    t, r = d.actions
    assert "G3.ownership" in rule_ids(r)
    assert "not found for this customer" in r.guard.fired[0].reason  # no existence leak
    assert t.guard.decision == "BLOCK" and "G.whole_plan" in rule_ids(t)


def test_g3_nonexistent_order(run):
    d = run("acme-outdoor", refund("10.00", order_id=1), snapshot=facts(order()))
    assert "G3.ownership" in rule_ids(d.actions[0])


def test_g4_sku_not_in_order(run):
    d = run("acme-outdoor", reship(("ACM-LAMP-H",)), snapshot=facts(order()))
    assert "G4.skus_in_order" in rule_ids(d.actions[0])


def test_g5_duplicate_in_flight_case(run):
    open_case = OpenCase(case_id="case_prev", order_id=4412, tools=["issue_refund"])
    d = run("acme-outdoor", refund("10.00"), snapshot=facts(order(), open_cases=(open_case,)))
    assert "G5.duplicate" in rule_ids(d.actions[0])


def test_g6_too_many_actions_blocks_whole_plan(run):
    d = run("acme-outdoor", *[ticket() for _ in range(6)], snapshot=facts(order()))
    assert d.decision == "BLOCK"
    assert all(a.guard.decision == "BLOCK" for a in d.actions)


def test_g7_uncited_tier2_action_needs_approval(run):
    snap = facts(order(skus=("ACM-BOTL-1L",)))
    d = run("acme-outdoor", refund("10.00", skus=("ACM-BOTL-1L",), cite=False), snapshot=snap)
    assert rule_ids(d.actions[0]) == ["G7.citations"]
    assert d.decision == "NEEDS_APPROVAL"


def test_g7_does_not_apply_to_tier1(run):
    t = act("create_ticket", "damaged_item", cite=False, order_id=4412, category="damaged_item",
            summary="s")
    assert run("acme-outdoor", t, snapshot=facts(order())).decision == "ALLOW"


def test_default_deny_tier2_without_rules(run):
    bare = TenantPolicy(TenantConfig.model_validate({
        "tenant_id": "bare", "display_name": "Bare",
        "case_limits": {"max_actions": 5, "max_refund_total": 500, "min_confidence": 0.5,
                        "min_passage_score": 0.3},
        "intents": {"damaged_item": {"allowed_tools": ["create_ticket", "reship_order"]}},
    }))
    d = run("bare", ticket(), reship(("ACM-TENT-X2",)), snapshot=facts(order()), policy=bare)
    t, r = d.actions
    assert t.guard.decision == "ALLOW"
    assert rule_ids(r) == ["default.no_rules"]


# ---------- acme-outdoor rules ----------


def test_acme_damage_window_and_not_delivered(run):
    late = run("acme-outdoor", refund("10.00"), snapshot=facts(order(delivered_hours_ago=31 * 24)))
    assert "damaged_item.issue_refund.damage_window" in rule_ids(late.actions[0])
    moving = run("acme-outdoor", refund("10.00"),
                 snapshot=facts(order(ship_status="in_transit", delivered_hours_ago=None,
                                      last_scan_days_ago=1)))
    assert "damaged_item.issue_refund.not_delivered" in rule_ids(moving.actions[0])


def test_acme_repeat_claims_window(run):
    recent = facts(order(), refund_days_ago=(5, 20, 60))
    assert "defaults.issue_refund.repeat_claims" in rule_ids(run("acme-outdoor", refund("10.00"),
                                                                 snapshot=recent).actions[0])
    old = facts(order(), refund_days_ago=(5, 100, 120))
    assert "defaults.issue_refund.repeat_claims" not in rule_ids(run("acme-outdoor", refund("10.00"),
                                                                     snapshot=old).actions[0])


def test_acme_new_account_needs_approval(run):
    d = run("acme-outdoor", refund("10.00"), snapshot=facts(order(), customer_age_days=5))
    assert rule_ids(d.actions[0]) == ["defaults.issue_refund.new_account"]


def test_acme_already_refunded_blocked(run):
    d = run("acme-outdoor", refund("10.00"), snapshot=facts(order(refunds=1)))
    assert "defaults.issue_refund.already_refunded" in rule_ids(d.actions[0])


def test_acme_reship_out_of_stock_and_high_value(run):
    oos = run("acme-outdoor", reship(("ACM-TENT-F4",)), snapshot=facts(order(skus=("ACM-TENT-F4",))))
    assert "defaults.reship_order.out_of_stock" in rule_ids(oos.actions[0])
    hv = run("acme-outdoor", reship(("ACM-TENT-X2",)), snapshot=facts(order()))
    assert rule_ids(hv.actions[0]) == ["defaults.reship_order.high_value_reship"]


def test_missing_package_carrier_thresholds_differ(run):
    """Same 4-day scan gap: SwiftShip (lost after 5d) still in transit; ParcelGo (3d) lost."""
    def plan_for(carrier: str):
        snap = facts(order(ship_status="in_transit", carrier=carrier, delivered_hours_ago=None,
                           last_scan_days_ago=4))
        return run("acme-outdoor", reship(("ACM-TENT-X2",), intent="missing_package", reason="missing"),
                   snapshot=snap)

    swift = plan_for("swiftship")
    assert "missing_package.reship_order.still_in_transit" in rule_ids(swift.actions[0])
    parcel = plan_for("parcelgo")
    assert "missing_package.reship_order.still_in_transit" not in rule_ids(parcel.actions[0])
    assert parcel.decision == "NEEDS_APPROVAL"  # $180 > $75 high_value_reship


def test_missing_package_not_shipped(run):
    snap = facts(order(ship_status="label_created", delivered_hours_ago=None))
    d = run("acme-outdoor", reship(("ACM-TENT-X2",), intent="missing_package", reason="missing"),
            snapshot=snap)
    assert "missing_package.reship_order.not_shipped" in rule_ids(d.actions[0])


def test_unknown_carrier_fails_closed(run):
    snap = facts(order(ship_status="in_transit", carrier="fedex", delivered_hours_ago=None,
                       last_scan_days_ago=10))
    d = run("acme-outdoor", reship(("ACM-TENT-X2",), intent="missing_package", reason="missing"),
            snapshot=snap)
    blocked = [f for f in d.actions[0].guard.fired if "blocked for safety" in f.reason]
    assert blocked and d.decision == "BLOCK"


def test_address_change_windows_differ_by_tenant(run):
    addr = {"line1": "1 Main", "city": "Austin", "state": "TX", "postal_code": "78701"}
    change = act("update_address", "change_address", order_id=4412, new_address=addr)
    acme = run("acme-outdoor", change,
               snapshot=facts(order(ship_status="label_created", delivered_hours_ago=None)))
    assert "change_address.update_address.already_shipped" not in rule_ids(acme.actions[0])

    luxe_order = order(7701, ("LUX-VASE-MUR",), ship_status="label_created", delivered_hours_ago=None)
    luxe_change = act("update_address", "change_address", order_id=7701, new_address=addr)
    luxe = run("luxe-home", luxe_change, snapshot=facts(luxe_order))
    assert "change_address.update_address.already_processing" in rule_ids(luxe.actions[0])


def test_cancel_rules(run):
    cancel = act("cancel_order", "cancel_order", order_id=4412, reason="changed mind")
    shipped = run("acme-outdoor", cancel,
                  snapshot=facts(order(ship_status="in_transit", delivered_hours_ago=None,
                                       last_scan_days_ago=1)))
    assert "cancel_order.cancel_order.already_shipped" in rule_ids(shipped.actions[0])
    cancelled = run("acme-outdoor", cancel,
                    snapshot=facts(order(status="cancelled", ship_status="pending",
                                         delivered_hours_ago=None)))
    assert "cancel_order.cancel_order.already_cancelled" in rule_ids(cancelled.actions[0])


# ---------- luxe-home rules ----------


def test_luxe_final_sale_refund_blocked(run):
    snap = facts(order(7801, ("LUX-THROW-CSH",), carrier="parcelgo", delivered_hours_ago=24), photo=True)
    d = run("luxe-home", refund("190.00", order_id=7801, skus=("LUX-THROW-CSH",)), snapshot=snap)
    assert "defaults.issue_refund.final_sale" in rule_ids(d.actions[0])
    assert d.decision == "BLOCK"


def test_luxe_refund_when_replacement_in_stock_needs_approval(run):
    snap = facts(order(7701, ("LUX-VASE-MUR",), carrier="parcelgo", delivered_hours_ago=24), photo=True)
    d = run("luxe-home", refund("85.00", order_id=7701, skus=("LUX-VASE-MUR",)), snapshot=snap)
    ids = rule_ids(d.actions[0])
    assert "damaged_item.issue_refund.replacement_available" in ids
    assert "defaults.issue_refund.auto_refund_limit" in ids
    assert d.decision == "NEEDS_APPROVAL"


def test_luxe_refund_out_of_stock_no_replacement_rule(run):
    snap = facts(order(7901, ("LUX-RUG-5X8",), carrier="parcelgo", delivered_hours_ago=24), photo=True)
    d = run("luxe-home", refund("640.00", order_id=7901, skus=("LUX-RUG-5X8",)), snapshot=snap)
    ids = rule_ids(d.actions[0])
    assert "damaged_item.issue_refund.replacement_available" not in ids
    assert ids == ["defaults.issue_refund.auto_refund_limit"]


def test_luxe_low_value_refund_auto_with_photo(run):
    snap = facts(order(7601, ("LUX-CUSH-VLV",), carrier="parcelgo", delivered_hours_ago=24),
                 photo=True, stock={"LUX-CUSH-VLV": 0})
    d = run("luxe-home", refund("22.00", order_id=7601, skus=("LUX-CUSH-VLV",)), snapshot=snap)
    assert d.decision == "ALLOW"


def test_all_reasons_collected_no_short_circuit(run):
    """Final-sale + out of window + no photo: reviewer sees every reason at once."""
    snap = facts(order(7801, ("LUX-THROW-CSH",), carrier="parcelgo", delivered_hours_ago=10 * 24))
    d = run("luxe-home", refund("190.00", order_id=7801, skus=("LUX-THROW-CSH",)), snapshot=snap)
    ids = rule_ids(d.actions[0])
    for expected in ("defaults.issue_refund.final_sale", "damaged_item.issue_refund.damage_window",
                     "damaged_item.issue_refund.photo_required"):
        assert expected in ids
    assert ids.index("defaults.issue_refund.final_sale") < ids.index(
        "damaged_item.issue_refund.damage_window")  # defaults evaluated first


# ---------- Re-check after approval ----------


def test_recheck_with_fresh_facts_blocks_if_refunded_meanwhile(run):
    plan = (refund("180.00", skus=("ACM-TENT-X2",)),)
    first = run("acme-outdoor", *plan, snapshot=facts(order()))
    assert first.decision == "NEEDS_APPROVAL"
    fresh = order(refunds=1)
    fresh.refunds[0] = RefundFacts(amount=Decimal("180.00"), created_at=fresh.refunds[0].created_at)
    recheck = run("acme-outdoor", *plan, snapshot=facts(fresh))
    assert recheck.decision == "BLOCK"
    assert "defaults.issue_refund.already_refunded" in rule_ids(recheck.actions[0])


def test_customer_id_is_never_taken_from_args(run):
    """Even if the LLM writes another customer into args, ownership uses the request's customer."""
    assert CUSTOMER == "C-1"
    d = run("acme-outdoor", refund("10.00", order_id=9999),
            snapshot=facts(order(9999, customer_id="C-OTHER")))
    assert "G3.ownership" in rule_ids(d.actions[0])
