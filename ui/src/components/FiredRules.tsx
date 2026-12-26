import type { FiredRule } from "../api/types";

/** Every guard rule that fired for an action: plain reason first, rule id in small mono (source on hover). */
export function FiredRules({ rules, showId = true }: { rules: FiredRule[]; showId?: boolean }) {
  if (!rules.length) {
    return <p className="small muted">No rules fired.</p>;
  }
  return (
    <ul className="rules" aria-label="Fired guard rules">
      {rules.map((r, i) => (
        <li key={`${r.rule_id}-${i}`} className={`rule rule--${r.kind}`}>
          <span className="rule__kind" aria-label={r.kind === "block" ? "Blocking rule" : "Approval rule"}>
            {r.kind === "block" ? "Block" : "Approval"}
          </span>
          <div className="rule__text">
            <span>{r.reason}</span>
            {showId && <span className="rule__meta" title={r.source ?? undefined}><code>{r.rule_id}</code></span>}
          </div>
        </li>
      ))}
    </ul>
  );
}
