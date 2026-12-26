"""Loader + condition-param validation: bad tenant config must fail loudly."""

from __future__ import annotations

import shutil
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from agent.policy.conditions import CONDITIONS
from agent.policy.loader import PolicyError, compile_tenant, validate_all

REPO_TENANTS = Path(__file__).resolve().parents[3] / "tenants"


@pytest.fixture
def tenants(tmp_path: Path) -> Path:
    dst = tmp_path / "tenants"
    shutil.copytree(REPO_TENANTS, dst)
    return dst


def _edit(tenants: Path, tenant: str, mutate) -> None:
    path = tenants / tenant / "tenant.yaml"
    cfg = yaml.safe_load(path.read_text())
    mutate(cfg)
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))


def _first_refund_rule(cfg: dict) -> dict:
    return cfg["tool_defaults"]["issue_refund"]["block"][0]


def test_repo_tenants_are_valid():
    assert validate_all(REPO_TENANTS) == []


def test_every_condition_in_rules_md_is_registered():
    assert set(CONDITIONS) == {
        "always", "amount_gt", "amount_gt_items_value", "items_value_gt", "shipment_status_in",
        "shipment_status_not_in", "order_status_in", "days_since_delivery_gt",
        "hours_since_delivery_lt", "within_carrier_lost_threshold", "existing_refund_on_order",
        "existing_reship_on_order", "refunds_in_days", "customer_age_days_lt", "final_sale_item",
        "in_stock", "out_of_stock", "evidence_missing",
    }


def test_unknown_condition_fails(tenants):
    _edit(tenants, "acme-outdoor", lambda c: _first_refund_rule(c).update({"if": {"amout_gt": 5}}))
    with pytest.raises(PolicyError, match="unknown condition 'amout_gt'"):
        compile_tenant(tenants, "acme-outdoor")


def test_bad_source_section_fails(tenants):
    _edit(tenants, "acme-outdoor",
          lambda c: _first_refund_rule(c).update({"source": "policy/returns-and-refunds#nope"}))
    with pytest.raises(PolicyError, match="section '#nope' not found"):
        compile_tenant(tenants, "acme-outdoor")


def test_missing_source_doc_fails(tenants):
    _edit(tenants, "acme-outdoor",
          lambda c: _first_refund_rule(c).update({"source": "policy/missing-doc#damaged-items"}))
    with pytest.raises(PolicyError, match="source document not found"):
        compile_tenant(tenants, "acme-outdoor")


@pytest.mark.parametrize("cond, param", [
    ("existing_refund_on_order", False),         # flags must be `true`
    ("amount_gt", "fifty"),
    ("amount_gt", -1),
    ("amount_gt", True),                         # bool is not a number
    ("days_since_delivery_gt", 1.5),
    ("shipment_status_in", ["teleported"]),
    ("shipment_status_in", []),
    ("refunds_in_days", {"days": 90}),
    ("refunds_in_days", {"days": 0, "gt": 1}),
    ("evidence_missing", ["video"]),
])
def test_bad_condition_params_fail(tenants, cond, param):
    _edit(tenants, "acme-outdoor", lambda c: _first_refund_rule(c).update({"if": {cond: param}}))
    with pytest.raises(PolicyError, match=f"condition '{cond}'"):
        compile_tenant(tenants, "acme-outdoor")


def test_rules_for_non_allowed_tool_fail(tenants):
    _edit(tenants, "acme-outdoor",
          lambda c: c["intents"]["exchange"].update({"rules": {"issue_refund": {"block": []}}}))
    with pytest.raises(PolicyError, match="not in allowed_tools"):
        compile_tenant(tenants, "acme-outdoor")


def test_other_intent_not_configurable(tenants):
    _edit(tenants, "acme-outdoor", lambda c: c["intents"].update({"other": {"allowed_tools": []}}))
    with pytest.raises(PolicyError, match="'other'"):
        compile_tenant(tenants, "acme-outdoor")


def test_duplicate_rule_ids_fail(tenants):
    def dup(c):
        rules = c["tool_defaults"]["issue_refund"]
        rules["require_approval"][0]["id"] = rules["block"][0]["id"]
    _edit(tenants, "acme-outdoor", dup)
    with pytest.raises(PolicyError, match="duplicate rule id"):
        compile_tenant(tenants, "acme-outdoor")


def test_tenant_id_must_match_folder(tenants):
    _edit(tenants, "acme-outdoor", lambda c: c.update({"tenant_id": "acme-indoor"}))
    with pytest.raises(PolicyError, match="does not match folder"):
        compile_tenant(tenants, "acme-outdoor")


def test_shared_folder_is_not_a_tenant(tenants):
    with pytest.raises(KeyError):
        compile_tenant(tenants, "_shared")


def test_params_are_normalized():
    p = compile_tenant(REPO_TENANTS, "acme-outdoor")
    rule = next(r for r in p.rules_for("damaged_item", "issue_refund")
                if r.rule_id == "defaults.issue_refund.auto_refund_limit")
    assert rule.conditions == (("amount_gt", Decimal("50.0")),)
    assert p.refund_lookback_days == 90


def test_app_refuses_to_start_with_bad_policy(tenants, monkeypatch):
    from agent.config import get_settings
    from agent.main import app
    from fastapi.testclient import TestClient

    _edit(tenants, "acme-outdoor", lambda c: _first_refund_rule(c).update({"if": {"nope": True}}))
    monkeypatch.setenv("TENANTS_DIR", str(tenants))
    get_settings.cache_clear()
    try:
        with pytest.raises(PolicyError, match="unknown condition 'nope'"), TestClient(app):
            pass
    finally:
        get_settings.cache_clear()
