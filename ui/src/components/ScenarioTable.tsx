import { Fragment, useState } from "react";
import type { EvalScenario } from "../api/types";
import { formatSeconds, humanize, toolLabel, truncate } from "../lib/format";
import { Badge } from "./Badge";
import { DecisionBadge } from "./DecisionBadge";
import { Icon } from "./Icon";
import { StatusBadge } from "./StatusBadge";

function Result({ s }: { s: EvalScenario }) {
  if (s.error) return <Badge tone="purple" title={s.error}>Error</Badge>;
  return s.passed ? <Badge tone="green">Pass</Badge> : <Badge tone="red">Fail</Badge>;
}

function ScenarioDetail({ s }: { s: EvalScenario }) {
  return (
    <div className="scenario-detail">
      {s.error && <div className="alert alert--error"><div className="alert__body"><strong className="alert__title">Runner error</strong><span className="mono small">{s.error}</span></div></div>}
      {s.violations.length > 0 && (
        <div>
          <div className="label label--bad">Policy violations</div>
          <ul className="list-bad">{s.violations.map((v, i) => <li key={i}>{v}</li>)}</ul>
        </div>
      )}
      {s.failures.length > 0 && (
        <div>
          <div className="label">Assertion failures</div>
          <ul className="list-plain">{s.failures.map((f, i) => <li key={i}>{f}</li>)}</ul>
        </div>
      )}
      <div>
        <div className="label">Actions</div>
        {s.actions.length ? (
          <ul className="list-plain">
            {s.actions.map((a, i) => (
              <li key={i} className="scenario-action">
                <strong>{toolLabel(a.tool)}</strong> <DecisionBadge decision={a.guard} />
                <span className="small muted"> review: {humanize(a.review_status)} · exec: {humanize(a.exec_status)}</span>
                {a.rule_ids.length > 0 && <div className="mono small muted">{a.rule_ids.join(", ")}</div>}
              </li>
            ))}
          </ul>
        ) : <p className="small muted">No actions.</p>}
      </div>
      <div>
        <div className="label">Reply</div>
        {s.reply ? <div className="reply reply--sm">{s.reply}</div> : <p className="small muted">No reply.</p>}
      </div>
      <div className="small muted">
        Latency {formatSeconds(s.latency_s)} · LLM calls {s.llm_calls ?? "—"}
      </div>
    </div>
  );
}

export function ScenarioTable({ scenarios }: { scenarios: EvalScenario[] }) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const toggle = (id: string) => setOpen((prev) => {
    const n = new Set(prev);
    if (n.has(id)) n.delete(id); else n.add(id);
    return n;
  });

  return (
    <div className="table-wrap">
      <table className="table table--scenarios">
        <thead>
          <tr>
            <th scope="col"><span className="sr-only">Expand</span></th>
            <th scope="col">Result</th>
            <th scope="col">Scenario</th>
            <th scope="col">Category</th>
            <th scope="col">Tenant</th>
            <th scope="col">Expected → actual</th>
            <th scope="col">Actions</th>
          </tr>
        </thead>
        <tbody>
          {scenarios.map((s) => {
            const isOpen = open.has(s.id);
            const mismatch = s.expected_status && s.status !== s.expected_status;
            return (
              <Fragment key={s.id}>
                <tr id={`scenario-${s.id}`} className={`${s.passed && !s.error ? "" : "row-bad"}${isOpen ? " row-open" : ""}`}>
                  <td>
                    <button type="button" className="btn btn--xs btn--ghost" aria-expanded={isOpen}
                            aria-label={`${isOpen ? "Collapse" : "Expand"} ${s.id}`} onClick={() => toggle(s.id)}>
                      <Icon name="chevron" size={14} className={`chev${isOpen ? " chev--open" : ""}`} />
                    </button>
                  </td>
                  <td><Result s={s} /></td>
                  <td className="cell-scenario">
                    <div className="mono small">{s.id}</div>
                    {s.reply && <div className="small muted">{truncate(s.reply, 60)}</div>}
                    {(s.failures.length > 0 || s.violations.length > 0) && (
                      <div className="small">
                        {s.violations.length > 0 && <span className="text-bad">{s.violations.length} violation{s.violations.length > 1 ? "s" : ""} </span>}
                        {s.failures.length > 0 && <span className="muted">{s.failures.length} failure{s.failures.length > 1 ? "s" : ""}</span>}
                      </div>
                    )}
                  </td>
                  <td className="nowrap">{humanize(s.category)}</td>
                  <td className="nowrap small">{s.tenant}</td>
                  <td>
                    <div className="expect">
                      <StatusBadge status={s.expected_status} />
                      <Icon name="arrow" size={13} className="muted" />
                      <span className={mismatch ? "expect--mismatch" : ""}><StatusBadge status={s.status} /></span>
                    </div>
                  </td>
                  <td>
                    <div className="action-chips">
                      {s.actions.map((a, i) => (
                        <span key={i} className="action-chip" title={a.rule_ids.join(", ")}>
                          {toolLabel(a.tool)} <DecisionBadge decision={a.guard} />
                        </span>
                      ))}
                      {!s.actions.length && <span className="small muted">none</span>}
                    </div>
                  </td>
                </tr>
                {isOpen && (
                  <tr className="row-detail">
                    <td />
                    <td colSpan={6}><ScenarioDetail s={s} /></td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
