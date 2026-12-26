import { useId, useState } from "react";
import { ApiError, api } from "../api/client";
import type { CaseDetail, ReviewDecision } from "../api/types";
import { useLocalStorage } from "../lib/useLocalStorage";
import { ErrorBanner } from "./ErrorBanner";
import { Spinner } from "./Spinner";

interface Props {
  detail: CaseDetail;
  onReviewed: (updated: CaseDetail, decision: ReviewDecision, reviewer: string) => void;
  onRefresh: () => void;
}

const LABELS: Record<ReviewDecision, string> = {
  approve: "Approve", reject: "Reject", plan_anyway: "Plan anyway",
};

/** Reviewer controls. Allowed decisions follow docs/API.md §4.5. */
export function ReviewPanel({ detail, onReviewed, onRefresh }: Props) {
  const [reviewer, setReviewer] = useLocalStorage("shipright.reviewer", "");
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<ReviewDecision | null>(null);
  const [error, setError] = useState<unknown>(null);
  const reviewerId = useId();
  const reasonId = useId();

  const { status, human_review_reason: hr } = detail;
  const canApprove = status === "pending_approval";
  const canReject = status === "pending_approval" || status === "human_review";
  const canPlanAnyway = status === "human_review" && hr !== "execution_failed";

  if (!canApprove && !canReject && !canPlanAnyway) return null; // already closed: nothing to decide

  const reviewerOk = reviewer.trim().length > 0;

  async function submit(decision: ReviewDecision) {
    if (!reviewerOk) return;
    if (decision === "reject" && !reason.trim()) return;
    setBusy(decision);
    setError(null);
    try {
      const updated = await api.review(detail.id, {
        decision,
        reviewer: reviewer.trim(),
        reason: decision === "reject" ? reason.trim() : null,
      });
      setRejecting(false);
      setReason("");
      onReviewed(updated, decision, reviewer.trim());
    } catch (e) {
      setError(e);
    } finally {
      setBusy(null);
    }
  }

  const stale = error instanceof ApiError && error.code === "invalid_state";

  return (
    <section className="review-panel" aria-label="Review decision">
      <h2 className="side-title">Your decision</h2>
      <div className="field">
        <label htmlFor={reviewerId}>Reviewer</label>
        <input id={reviewerId} className="input" placeholder="e.g. maria.ops" value={reviewer}
               maxLength={100} onChange={(e) => setReviewer(e.target.value)} autoComplete="username" />
        {!reviewerOk && <span className="small muted">Enter your name to enable review actions.</span>}
      </div>

      {rejecting && (
        <div className="field">
          <label htmlFor={reasonId}>Rejection reason <span className="req">(required)</span></label>
          <textarea id={reasonId} className="input" rows={3} maxLength={2000} value={reason} autoFocus
                    placeholder="Why is this plan being rejected?" onChange={(e) => setReason(e.target.value)} />
        </div>
      )}

      <div className="review-panel__buttons">
        {canApprove && !rejecting && (
          <button type="button" className="btn btn--success" disabled={!reviewerOk || busy !== null}
                  onClick={() => submit("approve")}>
            {busy === "approve" && <Spinner size="sm" label="Approving" />} {LABELS.approve}
          </button>
        )}
        {canPlanAnyway && !rejecting && (
          <button type="button" className="btn" disabled={!reviewerOk || busy !== null}
                  onClick={() => submit("plan_anyway")}
                  title="Run plan + guard ignoring the confidence / passage thresholds">
            {busy === "plan_anyway" && <Spinner size="sm" label="Planning" />} {LABELS.plan_anyway}
          </button>
        )}
        {canReject && !rejecting && (
          <button type="button" className="btn btn--danger-outline" disabled={!reviewerOk || busy !== null}
                  onClick={() => setRejecting(true)}>
            Reject…
          </button>
        )}
        {rejecting && (
          <>
            <button type="button" className="btn btn--danger"
                    disabled={!reviewerOk || !reason.trim() || busy !== null} onClick={() => submit("reject")}>
              {busy === "reject" && <Spinner size="sm" label="Rejecting" />} Confirm reject
            </button>
            <button type="button" className="btn btn--ghost" disabled={busy !== null}
                    onClick={() => { setRejecting(false); setReason(""); }}>
              Cancel
            </button>
          </>
        )}
      </div>
      {busy && (
        <p className="small muted">
          {busy === "approve" ? "Re-checking guard with fresh facts, executing, writing reply…" : "Working…"}
        </p>
      )}

      {stale ? (
        <ErrorBanner error={error} title="Already reviewed — refresh" retryLabel="Refresh" onRetry={() => { setError(null); onRefresh(); }} />
      ) : (
        <ErrorBanner error={error} title="Review failed" onDismiss={() => setError(null)} />
      )}
    </section>
  );
}
