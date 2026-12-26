import { useCallback, useEffect, useState } from "react";
import { NavLink, useParams } from "react-router-dom";
import { ApiError, api } from "../api/client";
import type { CaseDetail, CaseStatus, CaseSummary, ReviewDecision } from "../api/types";
import { CaseDetailView } from "../components/CaseDetailView";
import { DecisionBadge } from "../components/DecisionBadge";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { Icon } from "../components/Icon";
import { ReviewPanel } from "../components/ReviewPanel";
import { LoadingBlock, Spinner } from "../components/Spinner";
import { StatusBadge } from "../components/StatusBadge";
import { formatRelative, humanize, truncate } from "../lib/format";

const QUEUE_STATUSES: CaseStatus[] = ["pending_approval", "human_review"];
const POLL_MS = 10_000;

const DONE: Record<ReviewDecision, string> = {
  approve: "Approved", reject: "Rejected", plan_anyway: "Re-planned",
};

function useQueue() {
  const [cases, setCases] = useState<CaseSummary[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const cs = await api.cases({ status: QUEUE_STATUSES, limit: 100 });
      setCases(cs);
      setError(null);
      setUpdatedAt(Date.now());
    } catch (e) {
      setError(e);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    const t = window.setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, POLL_MS);
    return () => window.clearInterval(t);
  }, [load]);

  return { cases, error, loading, updatedAt, reload: load };
}

export function ReviewPage() {
  const { caseId } = useParams<{ caseId: string }>();
  const queue = useQueue();
  const [detail, setDetail] = useState<CaseDetail | null>(null);
  const [detailError, setDetailError] = useState<unknown>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailKey, setDetailKey] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const [, setTick] = useState(0);

  // re-render "updated Xs ago"
  useEffect(() => {
    const t = window.setInterval(() => setTick((n) => n + 1), 5000);
    return () => window.clearInterval(t);
  }, []);

  useEffect(() => { setNotice(null); }, [caseId]);

  useEffect(() => {
    if (!caseId) { setDetail(null); return; }
    let cancelled = false;
    setDetailLoading(true);
    setDetailError(null);
    api.getCase(caseId)
      .then((d) => !cancelled && setDetail(d))
      .catch((e) => { if (!cancelled) { setDetail(null); setDetailError(e); } })
      .finally(() => !cancelled && setDetailLoading(false));
    return () => { cancelled = true; };
  }, [caseId, detailKey]);

  function onReviewed(updated: CaseDetail, decision: ReviewDecision, reviewer: string) {
    setDetail(updated);
    setNotice(`${DONE[decision]} by ${reviewer}. Case is now ${humanize(updated.status).toLowerCase()}.`);
    void queue.reload();
  }

  const refreshDetail = () => { setNotice(null); setDetailKey((k) => k + 1); void queue.reload(); };
  const notFound = detailError instanceof ApiError && detailError.status === 404;

  return (
    <div className="split-layout">
      <aside className="queue" aria-label="Review queue">
        <header className="queue__head">
          <div>
            <h1 className="queue__title">
              Review queue {queue.cases && <span className="count">{queue.cases.length}</span>}
            </h1>
            <div className="small muted">
              {queue.updatedAt ? `Updated ${formatRelative(new Date(queue.updatedAt).toISOString())}` : "Loading"}
            </div>
          </div>
          <button type="button" className="btn btn--icon btn--ghost" onClick={() => void queue.reload()} disabled={queue.loading}
                  aria-label="Refresh queue">
            {queue.loading ? <Spinner size="sm" label="Refreshing" /> : <Icon name="refresh" size={14} />}
          </button>
        </header>
        {queue.error ? (
          <div className="pad"><ErrorBanner error={queue.error} title="Could not load queue" onRetry={() => void queue.reload()} /></div>
        ) : null}
        {queue.cases === null && !queue.error ? (
          <LoadingBlock label="Loading queue…" />
        ) : queue.cases?.length === 0 ? (
          <EmptyState title="Queue is empty" icon="check">Nothing waiting for a reviewer. Auto-refreshes every 10 s.</EmptyState>
        ) : (
          <ul className="queue__list">
            {queue.cases?.map((c) => (
              <li key={c.id}>
                <NavLink to={`/review/${encodeURIComponent(c.id)}`}
                         className={({ isActive }) => `queue-item${isActive ? " queue-item--active" : ""}`}>
                  <div className="queue-item__row">
                    <StatusBadge status={c.status} />
                    <span className="small muted">{formatRelative(c.created_at)}</span>
                  </div>
                  <div className="queue-item__msg">{truncate(c.message, 90)}</div>
                  <div className="queue-item__row small">
                    <span className="muted nowrap">{c.tenant_id} · <span className="mono">{c.customer_id}</span></span>
                    {c.decision && <DecisionBadge decision={c.decision} />}
                  </div>
                </NavLink>
              </li>
            ))}
          </ul>
        )}
      </aside>

      <section className="detail-pane" aria-label="Case detail">
        {!caseId ? (
          <div>
            <EmptyState title="Select a case" icon="review">
              Pick a case from the queue to see the customer message, the extracted request, every guard rule that
              fired, cited policy passages and the reply. Then approve, reject or plan anyway.
            </EmptyState>
          </div>
        ) : detailLoading && !detail ? (
          <div><LoadingBlock label="Loading case…" /></div>
        ) : detailError ? (
          <ErrorBanner error={detailError} title={notFound ? "Case not found" : "Could not load case"}
                       onRetry={notFound ? undefined : refreshDetail} />
        ) : detail ? (
          <CaseDetailView
            detail={detail}
            notice={notice ? (
              <div className="alert alert--success" role="status">
                <div className="alert__body"><strong className="alert__title">{notice}</strong>
                  <span>Execution results and the new reply are shown below.</span></div>
                <div className="alert__actions">
                  <button type="button" className="btn btn--sm btn--ghost" onClick={() => setNotice(null)} aria-label="Dismiss"><Icon name="close" size={14} /></button>
                </div>
              </div>
            ) : null}
            reviewSlot={<ReviewPanel key={detail.id + detail.status} detail={detail} onReviewed={onReviewed} onRefresh={refreshDetail} />}
          />
        ) : null}
      </section>
    </div>
  );
}
