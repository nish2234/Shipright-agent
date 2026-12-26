import type { CaseDetail } from "../api/types";
import { formatPct } from "../lib/format";
import { Icon, type IconName } from "./Icon";

type StopState = "done" | "hold" | "stop" | "idle";
interface Stop { name: string; fact: string; state: StopState }

const ICONS: Partial<Record<StopState, IconName>> = { done: "check", hold: "hold", stop: "block" };
const STATE_TEXT: Record<StopState, string> = {
  done: "completed", hold: "on hold", stop: "stopped", idle: "not reached",
};

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Where a case got to, read only from what is stored on it (nothing is inferred as "done"). */
export function routeStops(d: CaseDetail): Stop[] {
  const { extracted: ex, actions, human_review_reason: why } = d;
  const count = (f: (a: CaseDetail["actions"][number]) => boolean) => actions.filter(f).length;

  const understand: Stop = ex
    ? { name: "Understand", fact: `${formatPct(ex.confidence)} confident`, state: why === "low_confidence" || why === "other_intent" ? "hold" : "done" }
    : { name: "Understand", fact: "Not completed", state: d.status === "failed" ? "stop" : "idle" };

  const lookup: Stop = d.passages.length
    ? { name: "Look up", fact: plural(d.passages.length, "passage"), state: "done" }
    : { name: "Look up", fact: "No policy found", state: why === "no_passages" ? "hold" : "idle" };

  let plan: Stop = { name: "Plan", fact: "Not planned", state: "idle" };
  if (actions.length) plan = { name: "Plan", fact: plural(actions.length, "action"), state: "done" };
  else if (d.needs_more_info.length) plan = { name: "Plan", fact: "Asked customer", state: "hold" };
  else if (why === "llm_error") plan = { name: "Plan", fact: "Model failed", state: "stop" };
  else if (d.status === "resolved") plan = { name: "Plan", fact: "No action needed", state: "done" };

  const allowed = count((a) => a.guard.decision === "ALLOW");
  const blocked = count((a) => a.guard.decision === "BLOCK");
  const pending = count((a) => a.review_status === "pending");
  const approved = count((a) => a.review_status === "approved");
  const rejected = count((a) => a.review_status === "rejected");
  const facts = [
    allowed && `${allowed} allowed`, approved && `${approved} approved`, pending && `${pending} held`,
    rejected && `${rejected} rejected`, blocked && `${blocked} blocked`,
  ].filter(Boolean);
  const guard: Stop = !actions.length
    ? { name: "Guard", fact: "Not reached", state: "idle" }
    : { name: "Guard", fact: facts.join(", ") || "Checked",
        state: pending ? "hold" : allowed || approved ? "done" : "stop" };

  const ran = count((a) => a.exec_status === "succeeded");
  const failed = count((a) => a.exec_status === "failed");
  const execute: Stop = failed
    ? { name: "Execute", fact: `${failed} failed`, state: "stop" }
    : ran ? { name: "Execute", fact: `${ran} of ${actions.length} done`, state: "done" }
    : { name: "Execute", fact: pending ? "Waiting" : "Nothing ran", state: "idle" };

  return [understand, lookup, plan, guard, execute,
    { name: "Reply", fact: d.reply ? "Sent" : "Not sent", state: d.reply ? "done" : "idle" }];
}

/** Parcel-tracking view of the A→F pipeline for one case. */
export function CaseRoute({ detail }: { detail: CaseDetail }) {
  return (
    <ol className="route" aria-label="How far this case got">
      {routeStops(detail).map((s) => (
        <li key={s.name} className={`stop stop--${s.state}${s.name === "Guard" ? " stop--gate" : ""}`}>
          <span className="stop__node">{ICONS[s.state] && <Icon name={ICONS[s.state]!} size={14} />}</span>
          <span className="stop__text">
            <span className="stop__name">{s.name}<span className="sr-only"> {STATE_TEXT[s.state]}</span></span>
            <span className="stop__fact">{s.fact}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}
