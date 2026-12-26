import type { ReactNode } from "react";
import { ApiError } from "../api/client";
import { Icon } from "./Icon";

const HINTS: Record<string, string> = {
  network_error: "The UI will keep working once the API is reachable.",
  not_found: "The resource does not exist (or belongs to another tenant).",
  invalid_state: "The case changed since you loaded it.",
  validation_error: "The request was rejected by schema validation.",
  upstream_unavailable: "A dependency (business-api, Gemini, DB) timed out or is unreachable.",
  upstream_error: "A dependency returned an error.",
};

interface Props {
  error: unknown;
  title?: string;
  onRetry?: () => void;
  retryLabel?: string;
  onDismiss?: () => void;
  children?: ReactNode;
}

/** Renders the API error envelope (docs/API.md §1.1) or any thrown error. */
export function ErrorBanner({ error, title, onRetry, retryLabel = "Retry", onDismiss, children }: Props) {
  if (!error) return null;
  const api = error instanceof ApiError ? error : null;
  const message = error instanceof Error ? error.message : String(error);
  const hint = api ? HINTS[api.code] : undefined;
  return (
    <div className="alert alert--error" role="alert">
      <div className="alert__body">
        <strong className="alert__title">{title ?? "Something went wrong"}</strong>
        <span>{message}</span>
        {hint && <span className="alert__hint">{hint}</span>}
        {api && (
          <span className="mono small muted">
            {api.status ? `HTTP ${api.status} · ` : ""}{api.code}
          </span>
        )}
        {children}
      </div>
      <div className="alert__actions">
        {onRetry && <button type="button" className="btn btn--sm" onClick={onRetry}>{retryLabel}</button>}
        {onDismiss && (
          <button type="button" className="btn btn--sm btn--ghost" onClick={onDismiss} aria-label="Dismiss error">
            <Icon name="close" size={14} />
          </button>
        )}
      </div>
    </div>
  );
}
