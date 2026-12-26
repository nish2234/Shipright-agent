import type { ActionView, Passage } from "../api/types";
import { argsSummary, resultRef, toolLabel } from "../lib/format";
import { Citations } from "./Citations";
import { DecisionBadge } from "./DecisionBadge";
import { FiredRules } from "./FiredRules";
import { ExecStatusBadge, ReviewStatusBadge } from "./StatusBadge";

interface Props {
  action: ActionView;
  /** Case passages; enables expanding citations into the cited text. */
  passages?: Passage[];
  compact?: boolean;
}

/** One planned write action: what the LLM proposed, what the guard decided, what actually ran. */
export function ActionCard({ action, passages, compact = false }: Props) {
  const { id, error } = resultRef(action.result);
  const decision = action.guard.decision;
  return (
    <article className={`action action--${decision.toLowerCase()}`} aria-label={`${toolLabel(action.tool)} action`}>
      <header className="action__head">
        <span className="action__seq" aria-label={`Action ${action.seq}`}>{action.seq}</span>
        <div className="action__title">
          <strong>{toolLabel(action.tool)}</strong>
          <span className="action__args">{argsSummary(action)}</span>
        </div>
        <DecisionBadge decision={decision} />
      </header>

      <div className="action__status">
        <ExecStatusBadge status={action.exec_status} />
        <ReviewStatusBadge status={action.review_status} />
        {id && <span className="result-id" title="Created in business-api">{id}</span>}
      </div>

      {error && <p className="action__error small">Execution error: {error}</p>}

      {action.reason && <p className="action__reason">{action.reason}</p>}

      {action.guard.fired.length > 0 && (
        <div className="action__rules">
          <div className="label">Why the guard decided this</div>
          <FiredRules rules={action.guard.fired} showId={!compact} />
        </div>
      )}

      {!compact && <Citations ids={action.citation_ids} passages={passages} />}
    </article>
  );
}
