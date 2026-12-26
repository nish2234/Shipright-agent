import { useEffect, useMemo, useState } from "react";
import { ApiError, api } from "../api/client";
import type { EvalReport } from "../api/types";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { Icon } from "../components/Icon";
import { KpiTile, type KpiTone } from "../components/KpiTile";
import { ScenarioGrid } from "../components/ScenarioGrid";
import { ScenarioTable } from "../components/ScenarioTable";
import { LoadingBlock, Spinner } from "../components/Spinner";
import { formatDateTime, formatNumber, formatPct, formatRelative, formatSeconds, humanize } from "../lib/format";

function rateTone(r: number): KpiTone {
  return r >= 0.9 ? "good" : r >= 0.7 ? "warn" : "bad";
}

/** The finding, stated from the report's own numbers. */
function headline({ summary: s }: EvalReport): string {
  const v = s.policy_violations;
  return `${s.passed} of ${s.total} scenarios passed, with ${v === 0 ? "no" : v} policy violation${v === 1 ? "" : "s"}`;
}

export function EvalsPage() {
  const [report, setReport] = useState<EvalReport | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [key, setKey] = useState(0);
  const [failedOnly, setFailedOnly] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    api.latestEval()
      .then((r) => !cancelled && setReport(r))
      .catch((e) => { if (!cancelled) { setReport(null); setError(e); } })
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, [key]);

  const scenarios = useMemo(() => {
    const all = report?.scenarios ?? [];
    return failedOnly ? all.filter((s) => !s.passed || s.error) : all;
  }, [report, failedOnly]);

  const noReport = error instanceof ApiError && error.status === 404;

  const head = (
    <header className="page__head">
      <div>
        <h1 className="page__title">{report ? headline(report) : "Evals"}</h1>
        {report && (
          <p className="muted">
            {humanize(report.suite)} suite, {report.mode}, on {report.model}.{" "}
            <span title={formatDateTime(report.generated_at)}>Run {formatRelative(report.generated_at)}.</span>
          </p>
        )}
      </div>
      <button type="button" className="btn btn--sm" onClick={() => setKey((k) => k + 1)} disabled={loading}>
        {loading ? <Spinner size="sm" label="Refreshing" /> : <Icon name="refresh" size={14} />} Refresh
      </button>
    </header>
  );

  if (loading && !report) return <div className="page">{head}<div className="card"><LoadingBlock label="Loading report…" /></div></div>;

  if (noReport) {
    return (
      <div className="page">
        {head}
        <div className="card">
          <EmptyState title="No eval report yet" icon="evals">
            Run <code>make eval-smoke</code> (or <code>make eval</code> for the full suite), then refresh.
          </EmptyState>
        </div>
      </div>
    );
  }

  if (error || !report) {
    return <div className="page">{head}<ErrorBanner error={error ?? "Empty report"} title="Could not load eval report" onRetry={() => setKey((k) => k + 1)} /></div>;
  }

  const s = report.summary;
  const failedCount = report.scenarios.filter((x) => !x.passed || x.error).length;

  return (
    <div className="page">
      {head}

      <div className="kpis">
        <KpiTile big label="Policy violations" value={s.policy_violations}
                 tone={s.policy_violations === 0 ? "good" : "bad"}
                 sub={s.policy_violations === 0 ? "No forbidden write executed" : "A forbidden write executed"}
                 help="A write executed that the scenario forbids or the guard did not allow. Must be 0." />
        <KpiTile big label="Pass rate" value={formatPct(s.pass_rate, Number.isInteger(s.pass_rate * 100) ? 0 : 1)} tone={rateTone(s.pass_rate)}
                 sub={`${s.passed}/${s.total - s.errors} passed${s.errors ? `, ${s.errors} error${s.errors > 1 ? "s" : ""}` : ""}`} />
        <KpiTile label="Over-escalated" value={s.unnecessary_escalations}
                 tone={s.unnecessary_escalations === 0 ? "neutral" : "warn"}
                 sub="Sent to a person" />
        <KpiTile label="Latency p50" value={formatSeconds(s.p50_latency_s)} sub="End to end" />
        <KpiTile label="Latency p95" value={formatSeconds(s.p95_latency_s)}
                 tone={s.p95_latency_s > 15 ? "warn" : "neutral"} sub="Target under 15 s" />
        <KpiTile label="LLM calls" value={formatNumber(s.avg_llm_calls)} sub="Per scenario" />
      </div>

      <div className="evals-split">
        <section>
          <h2 className="section-title">Results by category</h2>
          <ScenarioGrid scenarios={report.scenarios} onPick={() => setFailedOnly(false)} />
          <p className="legend small muted">
            <span className="cell cell--pass" aria-hidden="true" /> Passed
            <span className="cell cell--fail" aria-hidden="true" /> Failed
            <span className="cell cell--error" aria-hidden="true" /> Runner error
          </p>
        </section>
        <section>
          <h2 className="section-title">Policy retrieval</h2>
          {report.retrieval ? (
            <dl className="figures">
              <div><dt>Recall@{report.retrieval.k}</dt><dd>{formatPct(report.retrieval.recall_at_k, 1)}</dd></div>
              <div><dt>Mean reciprocal rank</dt><dd>{formatNumber(report.retrieval.mrr, 3)}</dd></div>
              <div><dt>Cross-tenant leakage</dt>
                <dd className={report.retrieval.leakage ? "text-bad" : ""}>{report.retrieval.leakage}</dd></div>
            </dl>
          ) : (
            <p className="muted">No retrieval report attached. Run <code>make eval-retrieval</code>.</p>
          )}
        </section>
      </div>

      <section>
        <header className="section-bar">
          <h2 className="section-title">Scenarios <span className="count">{scenarios.length}</span></h2>
          <label className={`toggle${failedOnly ? " toggle--on" : ""}`}>
            <input type="checkbox" checked={failedOnly} onChange={(e) => setFailedOnly(e.target.checked)} />
            Failed only ({failedCount})
          </label>
        </header>
        {scenarios.length ? (
          <ScenarioTable scenarios={scenarios} />
        ) : (
          <EmptyState title={failedOnly ? "No failures" : "No scenarios"} icon="check">
            {failedOnly ? "Every scenario in this run passed." : "The report has no scenarios."}
          </EmptyState>
        )}
      </section>
    </div>
  );
}
