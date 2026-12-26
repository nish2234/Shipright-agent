import { forwardRef, useEffect, useState, type KeyboardEvent } from "react";
import { Icon } from "./Icon";
import { Spinner } from "./Spinner";

interface Props {
  value: string;
  onChange: (v: string) => void;
  photo: boolean;
  onPhotoChange: (v: boolean) => void;
  onSend: () => void;
  sending: boolean;
  disabled: boolean;
  parentCaseId: string | null;
  onClearParent: () => void;
}

/** Message composer: Enter sends, Shift+Enter adds a newline. */
export const Composer = forwardRef<HTMLTextAreaElement, Props>(function Composer(
  { value, onChange, photo, onPhotoChange, onSend, sending, disabled, parentCaseId, onClearParent }, ref,
) {
  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      onSend();
    }
  }
  const canSend = !disabled && !sending && value.trim().length > 0;
  return (
    <form className="composer" onSubmit={(e) => { e.preventDefault(); onSend(); }} aria-label="Send a message">
      {parentCaseId && (
        <div className="composer__parent">
          <span>Replying to case <code>{parentCaseId}</code></span>
          <button type="button" className="btn btn--xs btn--ghost" onClick={onClearParent}
                  aria-label="Start a new case instead">Start new case</button>
        </div>
      )}
      <label htmlFor="composer-input" className="sr-only">Message as the customer</label>
      <textarea id="composer-input" ref={ref} className="composer__input" rows={2} maxLength={4000}
                placeholder={disabled ? "Select a customer to start chatting" : "Write as the customer… (Enter to send)"}
                value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} onKeyDown={onKey} />
      <div className="composer__bar">
        <label className={`toggle${photo ? " toggle--on" : ""}`}>
          <input type="checkbox" checked={photo} disabled={disabled}
                 onChange={(e) => onPhotoChange(e.target.checked)} />
          <Icon name="camera" /> Attach photo
        </label>
        <span className="small muted">{value.length > 3500 ? `${value.length}/4000` : ""}</span>
        <button type="submit" className="btn btn--primary" disabled={!canSend}>
          {sending ? <><Spinner size="sm" label="Sending" /> Running</> : <>Send <Icon name="arrow" /></>}
        </button>
      </div>
    </form>
  );
});

const STAGES = ["Understand", "Fetch + check", "Plan", "Guard", "Execute", "Reply"];

/** Shown while POST /v1/chat runs (3–15 s). */
export function PipelineProgress() {
  const [start] = useState(() => Date.now());
  const [now, setNow] = useState(start);
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 200);
    return () => window.clearInterval(t);
  }, []);
  const secs = (now - start) / 1000;
  return (
    <div className="bubble-row bubble-row--agent">
      <div className="pipeline" role="status" aria-live="polite">
        <div className="pipeline__head">
          <Spinner size="sm" label="Agent is working" />
          <span>Agent is working…</span>
          <span className="mono small muted">{secs.toFixed(1)} s</span>
        </div>
        <ol className="pipeline__stages" aria-label="Pipeline stages">
          {STAGES.map((s) => <li key={s}>{s}</li>)}
        </ol>
        <div className="small muted">Usually 3–15 s. The guard decides; the reply is written from the real outcome.</div>
      </div>
    </div>
  );
}
