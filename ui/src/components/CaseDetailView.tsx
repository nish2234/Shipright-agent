import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import type { CaseDetail } from "../api/types";
import { formatDateTime, formatPct, humanReviewReasonText, humanize } from "../lib/format";
import { ActionCard } from "./ActionCard";
import { CaseRoute } from "./CaseRoute";
import { PassageCard } from "./PassageCard";
import { StatusBadge } from "./StatusBadge";

interface Props {
  detail: CaseDetail;
  /** Review controls, rendered near the top so they are visible without scrolling. */
  reviewSlot?: ReactNode;
  notice?: ReactNode;
}

function Confidence({ value }: { value: number }) {
  const tone = value >= 0.8 ? "green" : value >= 0.6 ? "amber" : "red";
  return (
    <div className="confidence" aria-label={`Confidence ${formatPct(value)}`}>
      <div className="confidence__bar">
        <div className={`confidence__fill confidence__fill--${tone}`} style={{ width: `${Math.round(value * 100)}%` }} />
      </div>
      <span className="confidence__val">{formatPct(value)}</span>
    </div>
  );
}

/** Full case: what the customer said, what the LLM understood, what it proposed, what the guard decided. */
export function CaseDetailView({ detail, reviewSlot, notice }: Props) {
  const ex = detail.extracted;
  const cited = new Set(detail.actions.flatMap((a) => a.citation_ids));
  const reasonText = humanReviewReasonText(detail.human_review_reason);

  return (
    <div className="case-detail">
      <header className="case-head">
        <div className="case-head__top">
          <StatusBadge status={detail.status} />
          <span className="mono small muted case-head__id">{detail.id}</span>
        </div>
        <h1 className={`case-head__message${detail.message.length > 140 ? " case-head__message--long" : ""}`}>
          {detail.message}
        </h1>
        <CaseRoute detail={detail} />
      </header>

      {notice}

      {reasonText && (
        <div className="alert alert--purple" role="note">
          <div className="alert__body">
            <strong className="alert__title">Waiting for a person: {humanize(detail.human_review_reason).toLowerCase()}</strong>
            <span>{reasonText}</span>
          </div>
        </div>
      )}

      <div className="case-body">
        <aside className="case-side">
          {reviewSlot}

          <section className="side-block">
            <h2 className="side-title">What the model understood</h2>
            {ex ? (
              <dl className="kv">
                <dt>Intent</dt>
                <dd>{ex.intents.map(humanize).join(", ")}</dd>
                <dt>Orders</dt>
                <dd>{ex.order_ids.length ? ex.order_ids.map((o) => `#${o}`).join(", ") : <span className="muted">None named</span>}</dd>
                {ex.product_hints.length > 0 && (<><dt>Products</dt><dd>{ex.product_hints.join(", ")}</dd></>)}
                {ex.time_hint && (<><dt>Time</dt><dd>{ex.time_hint}</dd></>)}
                <dt>Confidence</dt>
                <dd><Confidence value={ex.confidence} /></dd>
                {ex.search_queries.length > 0 && (
                  <><dt>Searched for</dt><dd>{ex.search_queries.join("; ")}</dd></>
                )}
              </dl>
            ) : (
              <p className="small muted">Nothing stored. The understand stage did not complete.</p>
            )}
          </section>

          <section className="side-block">
            <h2 className="side-title">Case details</h2>
            <dl className="kv">
              <dt>Merchant</dt><dd>{detail.tenant_id}</dd>
              <dt>Customer</dt><dd className="mono">{detail.customer_id}</dd>
              <dt>Photo</dt><dd>{detail.evidence?.photo ? "Attached" : "None"}</dd>
              <dt>Created</dt><dd>{formatDateTime(detail.created_at)}</dd>
              {detail.parent_case_id && (
                <><dt>Follow-up to</dt>
                  <dd><Link className="link mono" to={`/review/${encodeURIComponent(detail.parent_case_id)}`}>{detail.parent_case_id}</Link></dd></>
              )}
            </dl>
          </section>
        </aside>

        <div className="case-main">
          <section>
            <h2 className="section-title">Proposed actions and guard decisions</h2>
            {detail.actions.length ? (
              <div className="stack">
                {detail.actions.map((a) => <ActionCard key={a.seq} action={a} passages={detail.passages} />)}
              </div>
            ) : (
              <p className="muted">No write actions were planned.</p>
            )}
            {detail.needs_more_info.length > 0 && (
              <div className="needs-info">
                <strong>Asked the customer for</strong>
                <ul>{detail.needs_more_info.map((n, i) => <li key={i}>{n}</li>)}</ul>
              </div>
            )}
          </section>

          <section>
            <h2 className="section-title">Reply sent to the customer</h2>
            {detail.reply ? <div className="reply">{detail.reply}</div> : <p className="muted">No reply yet.</p>}
          </section>

          <section>
            <h2 className="section-title">
              Policy passages <span className="count">{detail.passages.length}</span>
              {cited.size > 0 && <span className="section-title__note">Cited ones are highlighted</span>}
            </h2>
            {detail.passages.length ? (
              <div className="passages">
                {detail.passages.map((p) => (
                  <PassageCard key={p.citation_id} passage={p} highlight={cited.has(p.citation_id)} />
                ))}
              </div>
            ) : (
              <p className="muted">No passages were retrieved for this case.</p>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
