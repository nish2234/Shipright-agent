import type { CaseStatus, ExecStatus, ReviewStatus } from "../api/types";
import { humanize } from "../lib/format";
import { Badge, type Tone } from "./Badge";

const CASE_TONES: Record<CaseStatus, Tone> = {
  processing: "slate",
  human_review: "purple",
  waiting_customer: "blue",
  pending_approval: "amber",
  resolved: "green",
  blocked: "red",
  rejected: "gray",
  failed: "red",
};

export const CASE_STATUS_HELP: Record<CaseStatus, string> = {
  processing: "Pipeline running",
  human_review: "Parked for a human (low confidence, no passages, other intent, failure)",
  waiting_customer: "Agent asked the customer for more information",
  pending_approval: "At least one action needs reviewer approval",
  resolved: "All non-blocked actions executed",
  blocked: "Every proposed action was blocked by policy",
  rejected: "A reviewer rejected the plan",
  failed: "Execution failed and was not recovered",
};

export function StatusBadge({ status }: { status: CaseStatus | string | null | undefined }) {
  if (!status) return <span className="muted">—</span>;
  const tone = CASE_TONES[status as CaseStatus] ?? "gray";
  return (
    <Badge tone={tone} title={CASE_STATUS_HELP[status as CaseStatus]}>
      <span className={`dot dot--${tone}`} aria-hidden="true" />
      {humanize(status)}
    </Badge>
  );
}

const EXEC_TONES: Record<ExecStatus, Tone> = {
  not_run: "gray", succeeded: "green", failed: "red", skipped: "slate",
};

export function ExecStatusBadge({ status }: { status: ExecStatus | string }) {
  const label = status === "not_run" ? "Not run" : humanize(status);
  return <Badge tone={EXEC_TONES[status as ExecStatus] ?? "gray"} title="Execution status">{label}</Badge>;
}

const REVIEW_TONES: Record<ReviewStatus, Tone> = {
  none: "gray", pending: "amber", approved: "green", rejected: "red",
};

export function ReviewStatusBadge({ status }: { status: ReviewStatus | string }) {
  if (status === "none") return null;
  return (
    <Badge tone={REVIEW_TONES[status as ReviewStatus] ?? "gray"} title="Review status">
      Review: {humanize(status)}
    </Badge>
  );
}
