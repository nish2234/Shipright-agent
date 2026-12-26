import { Link } from "react-router-dom";
import type { ChatResponse } from "../api/types";
import { ActionCard } from "./ActionCard";
import { Icon } from "./Icon";
import { StatusBadge } from "./StatusBadge";

const REVIEWABLE = new Set(["pending_approval", "human_review"]);

/** "Agent decision" summary shown under each agent reply in the chat. */
export function DecisionCard({ response }: { response: ChatResponse }) {
  const { case_id, status, actions, needs_more_info } = response;
  return (
    <section className="decision-card" aria-label="Agent decision">
      <header className="decision-card__head">
        <StatusBadge status={status} />
        <span className="spacer" />
        {REVIEWABLE.has(status) ? (
          <Link className="btn btn--sm btn--primary" to={`/review/${encodeURIComponent(case_id)}`}>
            Open in review <Icon name="arrow" size={14} />
          </Link>
        ) : (
          <Link className="link small" to={`/review/${encodeURIComponent(case_id)}`}>View case</Link>
        )}
      </header>

      {actions.length > 0 ? (
        <div className="stack-sm">
          {actions.map((a) => <ActionCard key={a.seq} action={a} compact />)}
        </div>
      ) : (
        <p className="small muted">No write actions proposed.</p>
      )}

      {needs_more_info.length > 0 && (
        <div className="needs-info">
          <div className="label">Agent needs more info</div>
          <ul>{needs_more_info.map((n, i) => <li key={i}>{n}</li>)}</ul>
        </div>
      )}
    </section>
  );
}
