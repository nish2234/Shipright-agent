"""Rule coverage: which guard rules the scenarios exercise (expect.actions[].rule_ids).

Universe = every compiled rule id per tenant (tenants/*/tenant.yaml via agent.policy.loader) plus
the global checks G1–G7 (tenant-independent). A tenant rule counts as covered only by a scenario
of that tenant.

    python -m evalkit.coverage        (from evals/)  → prints coverage, uncovered ids
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .scenario import Scenario, load_scenarios

GLOBAL_CHECKS: tuple[str, ...] = (
    "G1.schema", "G2.intent_tool", "G3.ownership", "G4.skus_in_order", "G5.duplicate",
    "G6.case_limits", "G7.citations",
)


@dataclass
class Coverage:
    universe: set[str] = field(default_factory=set)     # "tenant:rule_id" and "G…" ids
    covered: set[str] = field(default_factory=set)
    unknown: set[str] = field(default_factory=set)      # referenced in scenarios but not a real rule

    @property
    def uncovered(self) -> list[str]:
        return sorted(self.universe - self.covered)

    @property
    def ratio(self) -> float:
        return len(self.covered & self.universe) / len(self.universe) if self.universe else 1.0


def rule_universe() -> set[str]:
    from agent.policy.loader import load_policy, tenant_ids

    out = set(GLOBAL_CHECKS)
    for tenant in tenant_ids():
        policy = load_policy(tenant)
        out |= {f"{tenant}:{r.rule_id}" for rules in policy.rules.values() for r in rules}
    return out


def compute(scenarios: list[Scenario], universe: set[str] | None = None) -> Coverage:
    cov = Coverage(universe=universe if universe is not None else rule_universe())
    extra = {"G.whole_plan", "default.no_rules"}  # emitted by the guard, not configurable rules
    for sc in scenarios:
        for exp in sc.expect.actions:
            for rid in exp.rule_ids:
                key = rid if rid.startswith("G") and "." in rid and rid.split(".")[0][1:].isdigit() \
                    else f"{sc.tenant}:{rid}"
                if key in cov.universe:
                    cov.covered.add(key)
                elif rid not in extra:
                    cov.unknown.add(f"{sc.id}: {rid}")
    return cov


def main() -> int:
    cov = compute(load_scenarios())
    print(f"rule coverage: {len(cov.covered)}/{len(cov.universe)} = {cov.ratio:.1%}")
    for rid in cov.uncovered:
        print(f"  uncovered: {rid}")
    for rid in sorted(cov.unknown):
        print(f"  unknown rule id: {rid}")
    return 0 if not cov.unknown else 1


if __name__ == "__main__":
    raise SystemExit(main())
