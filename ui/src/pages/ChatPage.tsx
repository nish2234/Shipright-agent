import { useEffect, useId, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import type { CustomerView, OrderSummaryView, TenantInfo } from "../api/types";
import { Composer } from "../components/Composer";
import { Conversation, type Turn } from "../components/Conversation";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { OrdersList } from "../components/OrdersList";
import { PersonaPicker } from "../components/PersonaPicker";
import { LoadingBlock } from "../components/Spinner";
import type { Persona } from "../lib/personas";

const HISTORY_LIMIT = 50;

export function ChatPage() {
  const [tenants, setTenants] = useState<TenantInfo[]>([]);
  const [tenantsError, setTenantsError] = useState<unknown>(null);
  const [tenantsKey, setTenantsKey] = useState(0);
  const [tenantId, setTenantId] = useState("");

  const [customers, setCustomers] = useState<CustomerView[]>([]);
  const [customersLoading, setCustomersLoading] = useState(false);
  const [customersError, setCustomersError] = useState<unknown>(null);
  const [customerId, setCustomerId] = useState("");

  const [ordersData, setOrdersData] = useState<{ key: string; orders: OrderSummaryView[] }>({ key: "", orders: [] });
  const [ordersLoading, setOrdersLoading] = useState(false);
  const [ordersError, setOrdersError] = useState<unknown>(null);
  const [ordersKey, setOrdersKey] = useState(0);

  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [photo, setPhoto] = useState(false);
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<unknown>(null);
  const [parentCaseId, setParentCaseId] = useState<string | null>(null);
  const [showPersonas, setShowPersonas] = useState(true);

  const generation = useRef(0);   // bumps on reset so late responses are dropped
  const nextId = useRef(1);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const tenantSel = useId();
  const customerSel = useId();

  // Tenants
  useEffect(() => {
    let cancelled = false;
    setTenantsError(null);
    api.tenants()
      .then((ts) => {
        if (cancelled) return;
        setTenants(ts);
        setTenantId((cur) => cur || ts[0]?.tenant_id || "");
      })
      .catch((e) => !cancelled && setTenantsError(e));
    return () => { cancelled = true; };
  }, [tenantsKey]);

  // Customers for tenant
  useEffect(() => {
    if (!tenantId) return;
    let cancelled = false;
    setCustomersLoading(true);
    setCustomersError(null);
    api.customers(tenantId)
      .then((cs) => {
        if (cancelled) return;
        setCustomers(cs);
        setCustomerId((cur) => (cs.some((c) => c.id === cur) ? cur : ""));
      })
      .catch((e) => { if (!cancelled) { setCustomers([]); setCustomersError(e); } })
      .finally(() => !cancelled && setCustomersLoading(false));
    return () => { cancelled = true; };
  }, [tenantId]);

  // Orders for customer
  const ordersFor = `${tenantId}/${customerId}`;
  useEffect(() => {
    if (!tenantId || !customerId) return;
    let cancelled = false;
    const key = `${tenantId}/${customerId}`;
    setOrdersLoading(true);
    setOrdersError(null);
    api.orders(tenantId, customerId)
      .then((os) => !cancelled && setOrdersData({ key, orders: os }))
      .catch((e) => !cancelled && setOrdersError(e))
      .finally(() => !cancelled && setOrdersLoading(false));
    return () => { cancelled = true; };
  }, [tenantId, customerId, ordersKey]);

  const orders = ordersData.key === ordersFor ? ordersData.orders : [];
  const customer = customers.find((c) => c.id === customerId);
  const tenantNames = useMemo(
    () => Object.fromEntries(tenants.map((t) => [t.tenant_id, t.display_name])), [tenants]);

  function resetConversation() {
    generation.current += 1;
    setTurns([]);
    setParentCaseId(null);
    setSendError(null);
    setSending(false);
    setPhoto(false);
  }

  function pickPersona(p: Persona) {
    resetConversation();
    setTenantId(p.tenantId);
    setCustomerId(p.customerId);
    setDraft(p.message);
    setPhoto(Boolean(p.photo));
    setShowPersonas(false);
    window.setTimeout(() => composerRef.current?.focus(), 0);
  }

  function pickOrder(o: OrderSummaryView) {
    setDraft((d) => (d.includes(String(o.id)) ? d : `${d}${d && !d.endsWith(" ") ? " " : ""}order ${o.id} `));
    composerRef.current?.focus();
  }

  async function send() {
    const text = draft.trim();
    if (!text || !tenantId || !customerId || sending) return;
    const gen = generation.current;
    const history = turns.map((t) => ({ role: t.role, content: t.content })).slice(-HISTORY_LIMIT);
    const mine: Turn = { id: nextId.current++, role: "customer", content: text, photo, parentCaseId };
    setTurns((ts) => [...ts, mine]);
    setDraft("");
    setSending(true);
    setSendError(null);
    setShowPersonas(false);
    try {
      const res = await api.chat({
        tenant_id: tenantId, customer_id: customerId, message: text, history,
        evidence: { photo }, parent_case_id: parentCaseId,
      });
      if (gen !== generation.current) return;
      setTurns((ts) => [...ts, { id: nextId.current++, role: "agent", content: res.reply, response: res }]);
      setParentCaseId(res.status === "waiting_customer" ? res.case_id : null);
      setPhoto(false);
      setOrdersKey((k) => k + 1);   // actions may have changed order / shipment state
    } catch (e) {
      if (gen !== generation.current) return;
      setTurns((ts) => ts.filter((t) => t.id !== mine.id));
      setDraft(text);
      setSendError(e);
    } finally {
      if (gen === generation.current) setSending(false);
    }
  }

  return (
    <div className="chat-layout">
      <aside className="chat-sidebar" aria-label="Customer and orders">
        <section className="side-section">
          <h2 className="side-title">Customer</h2>
          {tenantsError ? (
            <ErrorBanner error={tenantsError} title="Agent API unavailable" onRetry={() => setTenantsKey((k) => k + 1)} />
          ) : null}
          <div className="field">
            <label htmlFor={tenantSel}>Merchant</label>
            <select id={tenantSel} className="input" value={tenantId}
                    onChange={(e) => { resetConversation(); setTenantId(e.target.value); setCustomerId(""); }}>
              {!tenantId && <option value="">Select merchant…</option>}
              {tenants.map((t) => <option key={t.tenant_id} value={t.tenant_id}>{t.display_name}</option>)}
              {tenantId && !tenants.some((t) => t.tenant_id === tenantId) && <option value={tenantId}>{tenantId}</option>}
            </select>
          </div>
          <div className="field">
            <label htmlFor={customerSel}>Customer</label>
            <select id={customerSel} className="input" value={customerId} disabled={!tenantId || customersLoading}
                    onChange={(e) => { resetConversation(); setCustomerId(e.target.value); }}>
              <option value="">{customersLoading ? "Loading…" : "Select customer…"}</option>
              {customers.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.id})</option>)}
              {customerId && !customers.some((c) => c.id === customerId) && <option value={customerId}>{customerId}</option>}
            </select>
          </div>
          {customersError ? <ErrorBanner error={customersError} title="Could not load customers" /> : null}
          {customer && <div className="small muted">{customer.email}</div>}
        </section>

        <section className="side-section">
          <h2 className="side-title">Orders {orders.length > 0 && <span className="count">{orders.length}</span>}</h2>
          {!customerId ? (
            <p className="small muted">Select a customer to see their orders.</p>
          ) : ordersLoading && !orders.length ? (
            <LoadingBlock label="Loading orders…" />
          ) : ordersError ? (
            <ErrorBanner error={ordersError} title="Could not load orders" onRetry={() => setOrdersKey((k) => k + 1)} />
          ) : orders.length ? (
            <OrdersList orders={orders} onPick={pickOrder} />
          ) : (
            <p className="small muted">No orders.</p>
          )}
        </section>
      </aside>

      <section className="chat-main" aria-label="Chat">
        <header className="chat-main__head">
          <div>
            <h1 className="chat-main__title">{customer ? customer.name : customerId || "New conversation"}</h1>
            <div className="small muted">
              {customerId ? `${tenantNames[tenantId] ?? tenantId} · ${customerId}` : "Pick a customer or a demo scenario"}
            </div>
          </div>
          <span className="spacer" />
          <button type="button" className={`btn btn--sm${showPersonas ? " btn--active" : ""}`}
                  aria-pressed={showPersonas} onClick={() => setShowPersonas((s) => !s)}>
            Try these
          </button>
          <button type="button" className="btn btn--sm" onClick={() => { resetConversation(); setDraft(""); }}
                  disabled={!turns.length && !draft && !sendError}>
            Reset conversation
          </button>
        </header>

        <div className="chat-main__body">
          {showPersonas && (
            <PersonaPicker onPick={pickPersona} onClose={() => setShowPersonas(false)} tenantNames={tenantNames} />
          )}
          {turns.length === 0 && !sending && !showPersonas && (
            <EmptyState title={customerId ? "Start the conversation" : "No customer selected"} icon="chat">
              {customerId
                ? "Write as the customer. The agent will understand, plan, run the policy guard and reply."
                : "Choose a merchant and customer on the left, or open “Try these” for seeded scenarios."}
            </EmptyState>
          )}
          <Conversation turns={turns} sending={sending} customerName={customer?.name} />
          {sendError ? (
            <div className="chat-error">
              <ErrorBanner error={sendError} title="Message not processed" onDismiss={() => setSendError(null)}
                           onRetry={send} />
            </div>
          ) : null}
        </div>

        <Composer ref={composerRef} value={draft} onChange={setDraft} photo={photo} onPhotoChange={setPhoto}
                  onSend={send} sending={sending} disabled={!customerId}
                  parentCaseId={parentCaseId} onClearParent={() => setParentCaseId(null)} />
      </section>
    </div>
  );
}
