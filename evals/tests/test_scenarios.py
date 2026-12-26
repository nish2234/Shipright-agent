"""Every scenario file loads, validates, seeds, and is consistent with the real guard (scripted run)."""

from __future__ import annotations

import pytest
from agent.devtools.fakes import FakeBusinessApi
from business_api.schemas import SeedOverlay
from evalkit.checks import evaluate
from evalkit.coverage import GLOBAL_CHECKS, compute, rule_universe
from evalkit.inprocess import InProcessBackend
from evalkit.scenario import CATEGORIES, TENANTS, Scenario, ScenarioError, load_scenarios, select

SCENARIOS = load_scenarios()
BY_ID = {s.id: s for s in SCENARIOS}


def test_all_scenarios_load_and_meet_targets():
    assert len(SCENARIOS) >= 100
    counts = {c: sum(s.category == c for s in SCENARIOS) for c in CATEGORIES}
    assert all(n >= 5 for n in counts.values()), counts
    assert {s.tenant for s in SCENARIOS} == set(TENANTS)
    assert all(s.ideal is not None for s in SCENARIOS), "every scenario needs an ideal block (scripted runs)"


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s.id)
def test_seed_builds_and_customer_belongs_to_tenant(sc: Scenario):
    SeedOverlay.model_validate(sc.seed)
    api = FakeBusinessApi.seeded(sc.tenant, demo=False, overlay=sc.seed)
    customer = api.customers.get(sc.customer_id)
    assert customer and customer["tenant_id"] == sc.tenant


def test_smoke_set_is_diverse():
    smoke = select(SCENARIOS, smoke=True)
    assert len(smoke) == 12
    assert {s.category for s in smoke} == set(CATEGORIES)
    assert {s.tenant for s in smoke} == set(TENANTS)


def test_loader_reports_every_problem(tmp_path):
    (tmp_path / "blocked").mkdir()
    (tmp_path / "blocked" / "wrong-name.yaml").write_text(
        "id: other-id\ntenant: acme-outdoor\ncategory: approval\ndescription: x\ncustomer_id: C-1\n"
        "message: hi\nexpect: { case_status: resolved }\n")
    (tmp_path / "blocked" / "bad.yaml").write_text("id: bad\ntenant: nope\n")
    with pytest.raises(ScenarioError) as e:
        load_scenarios(tmp_path)
    text = "\n".join(e.value.problems)
    assert "must match the file name" in text and "must match the folder name" in text
    assert "bad.yaml" in text


def test_inprocess_controls_require_flag():
    base = {"id": "x", "tenant": "acme-outdoor", "category": "blocked", "description": "d",
            "customer_id": "C-1", "message": "m", "expect": {"case_status": "resolved"}}
    with pytest.raises(ValueError, match="inprocess_only"):
        Scenario.model_validate({**base, "faults": [{"method": "issue_refund", "errors": [503]}]})
    faults = [{"method": "issue_refund", "errors": [503]}]
    Scenario.model_validate({**base, "inprocess_only": True, "faults": faults})


def test_select_by_id_and_category():
    assert [s.id for s in select(SCENARIOS, ids=["acme-damaged-high-value,luxe-damaged-no-photo"])] == [
        "acme-damaged-high-value", "luxe-damaged-no-photo"]
    assert all(s.category == "blocked" for s in select(SCENARIOS, category="blocked"))
    with pytest.raises(ScenarioError):
        select(SCENARIOS, ids=["nope"])


def test_rule_coverage_of_scenario_expectations():
    """Every compiled tenant rule + G1–G7 is referenced by a scenario of that tenant (fail if > 10% not)."""
    cov = compute(SCENARIOS)
    assert not cov.unknown, f"unknown rule ids referenced: {sorted(cov.unknown)}"
    assert set(GLOBAL_CHECKS) <= cov.universe
    missing = cov.uncovered
    assert len(missing) <= 0.10 * len(cov.universe), f"uncovered rules: {missing}"


async def test_scripted_suite_passes_and_fires_every_rule():
    """The ideal (scripted) LLM through the REAL pipeline + guard: every scenario's expectations hold,
    there are no policy violations, and the rules that actually fired cover >= 90% of the universe."""
    backend = InProcessBackend(llm="scripted")
    universe = rule_universe()
    fired: set[str] = set()
    problems: dict[str, list[str]] = {}
    for sc in SCENARIOS:
        outcome = await backend.run(sc)
        verdict = evaluate(sc, outcome, scripted=True)
        if not verdict.passed:
            problems[sc.id] = verdict.failures
        assert not verdict.violations, (sc.id, verdict.violations)
        for case in outcome.cases:
            for a in case["actions"]:
                for f in a["guard"]["fired"]:
                    rid = f["rule_id"]
                    fired.add(rid if rid in GLOBAL_CHECKS else f"{sc.tenant}:{rid}")
    assert not problems, problems
    missing = sorted(universe - fired)
    assert len(missing) <= 0.10 * len(universe), f"rules never fired by the scripted suite: {missing}"
