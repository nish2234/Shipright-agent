import type { EvalScenario } from "../api/types";
import { humanize } from "../lib/format";

/** One cell per scenario, grouped by category. A cell jumps to its row in the table below. */
export function ScenarioGrid({ scenarios, onPick }: { scenarios: EvalScenario[]; onPick: () => void }) {
  const groups = new Map<string, EvalScenario[]>();
  for (const s of scenarios) groups.set(s.category, [...(groups.get(s.category) ?? []), s]);
  const rows = [...groups].sort(([a], [b]) => a.localeCompare(b));
  if (!rows.length) return <p className="small muted">No scenarios in this report.</p>;
  return (
    <ul className="cells" aria-label="Scenario results by category">
      {rows.map(([name, list]) => {
        const passed = list.filter((s) => s.passed && !s.error).length;
        return (
          <li key={name} className="cells__row">
            <span className="cells__name">{humanize(name)}</span>
            <span className="cells__track">
              {list.map((s) => {
                const result = s.error ? "error" : s.passed ? "pass" : "fail";
                return (
                  <a key={s.id} href={`#scenario-${s.id}`} className={`cell cell--${result}`} onClick={onPick}
                     title={`${s.id}: ${result}`} aria-label={`${s.id}: ${result}`} />
                );
              })}
            </span>
            <span className={`cells__val${passed < list.length ? " text-bad" : ""}`}>{passed}/{list.length}</span>
          </li>
        );
      })}
    </ul>
  );
}
