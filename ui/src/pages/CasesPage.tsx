import { useEffect, useId, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { ALL_CASE_STATUSES, type CaseStatus, type CaseSummary, type TenantInfo } from "../api/types";
import { DecisionBadge } from "../components/DecisionBadge";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { Icon } from "../components/Icon";
import { LoadingBlock, Spinner } from "../components/Spinner";
import { StatusBadge } from "../components/StatusBadge";
import { formatDateTime, formatRelative, humanize, truncate } from "../lib/format";

const LIMIT = 100;

export function CasesPage() {
  const [params, setParams] = useSearchParams();
  const tenantId = params.get("tenant") ?? "";
  const statuses = (params.get("status") ?? "").split(",").filter(
    (s): s is CaseStatus => (ALL_CASE_STATUSES as string[]).includes(s));
  const statusKey = statuses.join(",");

  const [tenants, setTenants] = useState<TenantInfo[]>([]);
  const [cases, setCases] = useState<CaseSummary[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const navigate = useNavigate();
  const tenantSel = useId();

  useEffect(() => {
    api.tenants().then(setTenants).catch(() => { /* filter falls back to "All" */ });
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    const status = statusKey ? (statusKey.split(",") as CaseStatus[]) : undefined;
    api.cases({ tenantId: tenantId || undefined, status, limit: LIMIT })
      .then((cs) => !cancelled && setCases(cs))
      .catch((e) => !cancelled && setError(e))
      .finally(() => !cancelled && setLoading(false));
    return () => { cancelled = true; };
  }, [tenantId, statusKey, reloadKey]);

  function update(next: { tenant?: string; status?: CaseStatus[] }) {
    const p = new URLSearchParams(params);
    const t = next.tenant ?? tenantId;
    const s = next.status ?? statuses;
    if (t) p.set("tenant", t); else p.delete("tenant");
    if (s.length) p.set("status", s.join(",")); else p.delete("status");
    setParams(p, { replace: true });
  }

  function toggleStatus(s: CaseStatus) {
    update({ status: statuses.includes(s) ? statuses.filter((x) => x !== s) : [...statuses, s] });
  }

  const open = (id: string) => navigate(`/review/${encodeURIComponent(id)}`);

  return (
    <div className="page">
      <header className="page__head">
        <div>
          <h1 className="page__title">Cases</h1>
          <p className="muted small">Every customer message becomes a case. Open one to see the full trace.</p>
        </div>
        <button type="button" className="btn btn--sm" onClick={() => setReloadKey((k) => k + 1)} disabled={loading}>
          {loading ? <Spinner size="sm" label="Refreshing" /> : <Icon name="refresh" size={14} />} Refresh
        </button>
      </header>

      <div className="filters">
        <div className="field field--inline">
          <label htmlFor={tenantSel}>Merchant</label>
          <select id={tenantSel} className="input" value={tenantId} onChange={(e) => update({ tenant: e.target.value })}>
            <option value="">All merchants</option>
            {tenants.map((t) => <option key={t.tenant_id} value={t.tenant_id}>{t.display_name}</option>)}
            {tenantId && !tenants.some((t) => t.tenant_id === tenantId) && <option value={tenantId}>{tenantId}</option>}
          </select>
        </div>
        <div className="filters__chips" role="group" aria-label="Filter by status">
          <span className="label">Status</span>
          {ALL_CASE_STATUSES.map((s) => (
            <button key={s} type="button" className={`chip chip--toggle${statuses.includes(s) ? " chip--on" : ""}`}
                    aria-pressed={statuses.includes(s)} onClick={() => toggleStatus(s)}>
              {humanize(s)}
            </button>
          ))}
          {statuses.length > 0 && (
            <button type="button" className="btn btn--xs btn--ghost" onClick={() => update({ status: [] })}>Clear</button>
          )}
        </div>
      </div>

      {error ? <ErrorBanner error={error} title="Could not load cases" onRetry={() => setReloadKey((k) => k + 1)} /> : null}

      <div className="ledger">
        {cases === null && !error ? (
          <LoadingBlock label="Loading cases…" />
        ) : !cases?.length ? (
          !error && <EmptyState title="No cases match">Send a message from the Chat page, or clear the filters.</EmptyState>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <caption className="sr-only">Cases (newest first, up to {LIMIT})</caption>
              <thead>
                <tr>
                  <th scope="col">Message</th>
                  <th scope="col">Customer</th>
                  <th scope="col">Merchant</th>
                  <th scope="col">Guard decision</th>
                  <th scope="col">Status</th>
                  <th scope="col">Created</th>
                </tr>
              </thead>
              <tbody>
                {cases.map((c) => (
                  <tr key={c.id} className="row-link" tabIndex={0} aria-label={`Open case ${c.id}`}
                      onClick={() => open(c.id)}
                      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(c.id); } }}>
                    <td className="cell-msg" title={c.message}>{truncate(c.message, 80)}</td>
                    <td className="mono nowrap">{c.customer_id}</td>
                    <td className="nowrap">{tenants.find((t) => t.tenant_id === c.tenant_id)?.display_name ?? c.tenant_id}</td>
                    <td><DecisionBadge decision={c.decision} /></td>
                    <td><StatusBadge status={c.status} /></td>
                    <td title={formatDateTime(c.created_at)} className="nowrap muted">{formatRelative(c.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="table-foot small muted">
              {cases.length} case{cases.length === 1 ? "" : "s"}{cases.length >= LIMIT ? ` (showing first ${LIMIT})` : ""}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
