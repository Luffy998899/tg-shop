"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

type Customer = {
  id: string; telegram_id: number; username: string | null; name: string;
  balance: string; lifetime_spend: string; tier: string; created_at: string;
  is_blocked: boolean; order_count: number; transaction_count: number; last_activity_at?: string;
};
type ActivityKind = "orders" | "wallet" | "deposits" | "audit";
type Activity = {
  id: string; created_at: string; code?: string; status?: string; total?: string;
  items?: { name: string; quantity: number }[]; kind?: string; amount?: string;
  balance_after?: string; reference?: string; source?: string; action?: string;
  admin_telegram_id?: number | null; entity_type?: string; entity_id?: string; details?: Record<string, unknown>;
};
type Props = { customerId: string | null; onCustomerChange: (id: string | null) => void; onOrderOpen: (id: string) => void };
const pageSize = 20;
const money = (value: string) => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(Number(value));
const date = (value: string) => new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kolkata" }).format(new Date(value));
const kinds: { value: ActivityKind; label: string }[] = [
  { value: "orders", label: "Orders" }, { value: "wallet", label: "Wallet transactions" },
  { value: "deposits", label: "Deposits" }, { value: "audit", label: "Admin activity" },
];

// Wallets retain token precision. Keep preview arithmetic in fixed-point integers.
function units(value: string): bigint | null {
  if (!/^-?\d+(\.\d{1,18})?$/.test(value)) return null;
  const [whole, fraction = ""] = value.replace("-", "").split(".");
  const result = BigInt(whole) * BigInt("1000000000000000000") + BigInt(fraction.padEnd(18, "0"));
  return value.startsWith("-") ? -result : result;
}
function exactMoney(value: bigint) {
  const digits = (value < BigInt(0) ? -value : value).toString().padStart(19, "0");
  const fraction = digits.slice(-18).replace(/0+$/, "").padEnd(2, "0");
  return `${value < BigInt(0) ? "-" : ""}$${digits.slice(0, -18)}.${fraction}`;
}
async function readResponse(response: Response) {
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : data.error ?? "Could not complete this request.");
  return data;
}

export default function CustomerWorkspace({ customerId, onCustomerChange, onOrderOpen }: Props) {
  const [filters, setFilters] = useState({ search: "", sort: "newest", activity: "all", status: "all", page: 0 });
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const [customer, setCustomer] = useState<Customer | null>(null);
  const [profileLoading, setProfileLoading] = useState(false);
  const [history, setHistory] = useState({ kind: "orders" as ActivityKind, search: "", page: 0 });
  const [activity, setActivity] = useState<Activity[]>([]);
  const [activityTotal, setActivityTotal] = useState(0);
  const [activityLoading, setActivityLoading] = useState(false);
  const [adjusting, setAdjusting] = useState(false);
  const [mode, setMode] = useState("add");
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [adjustError, setAdjustError] = useState("");
  const pendingRequest = useRef<{ signature: string; id: string } | null>(null);
  const dialog = useRef<HTMLElement>(null);

  useEffect(() => {
    if (customerId) return;
    const controller = new AbortController();
    setLoading(true); setError("");
    const timer = window.setTimeout(async () => {
      try {
        const params = new URLSearchParams({ resource: "customers", search: filters.search, sort: filters.sort, activity: filters.activity, status: filters.status, limit: String(pageSize), offset: String(filters.page * pageSize) });
        const data = await readResponse(await fetch(`/api/admin?${params}`, { cache: "no-store", signal: controller.signal }));
        if (!controller.signal.aborted) { setCustomers(data.items); setTotal(data.total); }
      } catch (caught) { if (!controller.signal.aborted) { setCustomers([]); setError((caught as Error).message); } }
      finally { if (!controller.signal.aborted) setLoading(false); }
    }, 250);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [filters, customerId, revision]);

  useEffect(() => {
    setCustomer(null); setHistory({ kind: "orders", search: "", page: 0 }); setAdjusting(false);
  }, [customerId]);

  useEffect(() => {
    if (!customerId) return;
    const controller = new AbortController();
    setProfileLoading(true); setError("");
    fetch(`/api/admin?resource=customers&id=${encodeURIComponent(customerId)}&include_history=false`, { cache: "no-store", signal: controller.signal })
      .then(readResponse).then((data) => { if (!controller.signal.aborted) setCustomer(data); })
      .catch((caught) => { if (!controller.signal.aborted) setError(caught.message); })
      .finally(() => { if (!controller.signal.aborted) setProfileLoading(false); });
    return () => controller.abort();
  }, [customerId, revision]);

  useEffect(() => {
    if (!customerId) return;
    const controller = new AbortController();
    setActivityLoading(true); setActivity([]); setActivityTotal(0);
    const timer = window.setTimeout(async () => {
      try {
        const params = new URLSearchParams({ resource: "customers", id: customerId, action: "activity", kind: history.kind, search: history.search, limit: String(pageSize), offset: String(history.page * pageSize) });
        const data = await readResponse(await fetch(`/api/admin?${params}`, { cache: "no-store", signal: controller.signal }));
        if (!controller.signal.aborted) { setActivity(data.items); setActivityTotal(data.total); }
      } catch (caught) { if (!controller.signal.aborted) setError((caught as Error).message); }
      finally { if (!controller.signal.aborted) setActivityLoading(false); }
    }, 250);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [customerId, history, revision]);

  useEffect(() => {
    if (!adjusting) return;
    const focused = document.activeElement as HTMLElement | null;
    dialog.current?.querySelector<HTMLElement>("select")?.focus();
    function keydown(event: KeyboardEvent) {
      if (event.key === "Escape" && !saving) setAdjusting(false);
      if (event.key !== "Tab") return;
      const elements = dialog.current?.querySelectorAll<HTMLElement>("button:not(:disabled), input:not(:disabled), select:not(:disabled)");
      if (!elements?.length) return;
      const first = elements[0], last = elements[elements.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
    document.addEventListener("keydown", keydown);
    return () => { document.removeEventListener("keydown", keydown); focused?.focus(); };
  }, [adjusting, saving]);

  const current = units(customer?.balance ?? "0") ?? BigInt(0);
  const entered = units(amount);
  const after = mode === "reset" ? BigInt(0) : entered === null ? null : mode === "set" ? entered : mode === "deduct" ? current - entered : current + entered;
  const valid = after !== null && after >= BigInt(0) && after !== current && (mode === "reset" || (entered !== null && entered >= BigInt(0) && /^(\d+)(\.\d{1,2})?$/.test(amount)));

  function startAdjustment() {
    setMode("add"); setAmount(""); setReason(""); setAdjustError(""); pendingRequest.current = null; setAdjusting(true);
  }
  async function adjust(event: FormEvent) {
    event.preventDefault();
    if (!customer || !valid || saving) return;
    setSaving(true); setAdjustError(""); setNotice("");
    const body = { mode: mode === "set" || mode === "reset" ? "set" : "adjust", amount: mode === "reset" ? "0" : mode === "deduct" ? `-${amount}` : amount, reason: reason.trim(), expected_balance: customer.balance };
    const signature = JSON.stringify({ customer: customer.id, ...body });
    if (pendingRequest.current?.signature !== signature) pendingRequest.current = { signature, id: crypto.randomUUID() };
    try {
      const data = await readResponse(await fetch(`/api/admin?resource=customers&id=${customer.id}`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...body, request_id: pendingRequest.current.id }),
      }));
      setAdjusting(false); setRevision((value) => value + 1);
      setNotice(`Balance updated for ${customer.username ? `@${customer.username}` : customer.name}. Balance after adjustment: ${exactMoney(units(data.balance_after) ?? BigInt(0))}.`);
    } catch (caught) { setAdjustError((caught as Error).message); }
    finally { setSaving(false); }
  }
  const updateFilter = (key: string, value: string) => setFilters((previous) => ({ ...previous, [key]: value, page: 0 }));
  const pagination = (count: number, page: number, busy: boolean, change: (page: number) => void) => (
    <div className="customer-pagination"><span>{count ? `${page * pageSize + 1}–${Math.min((page + 1) * pageSize, count)} of ${count}` : "0 records"}</span>
      <div><button className="edit-button" disabled={busy || page === 0} onClick={() => change(page - 1)}>Previous</button>
        <button className="edit-button" disabled={busy || (page + 1) * pageSize >= count} onClick={() => change(page + 1)}>Next</button></div></div>
  );

  return <section className="panel deposits-panel customer-workspace">
    <div className="panel-heading deposits-heading"><div><p className="eyebrow">CUSTOMER ACCOUNTS</p><h2>{customerId ? "Customer profile" : "Customers"}</h2>
      <p className="panel-subtitle">Find customers, review purchases and logs, and manage balances. Times shown in IST.</p></div>
      <div className="customer-heading-actions">{customerId && <button className="edit-button" onClick={() => onCustomerChange(null)}>← All customers</button>}
        <button className="refresh-button" disabled={saving} onClick={() => setRevision((value) => value + 1)}>Refresh</button></div></div>
    {error && <p className="customer-error" role="alert">{error}</p>}
    {notice && <p className="customer-notice" role="status">{notice}</p>}
    {!customerId ? <>
      <div className="customer-filters">
        <label className="customer-search">Search customers<input aria-label="Search customers" maxLength={120} value={filters.search} onChange={(event) => updateFilter("search", event.target.value)} placeholder="@username, name, Telegram ID or order ID" /></label>
        <label>Sort by<select value={filters.sort} onChange={(event) => updateFilter("sort", event.target.value)}>
          <option value="newest">Newest customers</option><option value="most_transactions">Most wallet transactions</option><option value="most_orders">Most orders</option>
          <option value="highest_spend">Highest lifetime spend</option><option value="highest_balance">Highest balance</option><option value="recent_activity">Latest purchase / wallet activity</option></select></label>
        <label>Activity<select value={filters.activity} onChange={(event) => updateFilter("activity", event.target.value)}><option value="all">All customers</option><option value="buyers">Has orders</option><option value="no_orders">No orders</option><option value="with_transactions">Has wallet transactions</option><option value="funded">Has wallet funds</option></select></label>
        <label>Bot status<select value={filters.status} onChange={(event) => updateFilter("status", event.target.value)}><option value="all">All statuses</option><option value="active">Active</option><option value="blocked">Blocked</option></select></label>
      </div>
      <div className="payment-list" aria-busy={loading}>
        {loading ? <p className="empty-state large" role="status">Searching customers…</p> : customers.map((row) => <article className="payment-card" key={row.id}>
          <div className="payment-main-row"><div className="invoice-symbol">◎</div><div className="invoice-identity"><div className="invoice-title">
            <button className="plain-link" onClick={() => onCustomerChange(row.id)}><strong>{row.name}</strong></button><span className="status">{row.tier}</span>{row.is_blocked && <span className="status status-expired">Blocked</span>}</div>
            <span>{row.username ? `@${row.username} · ` : ""}Telegram {row.telegram_id}</span>
            <span>{row.order_count} orders · {row.transaction_count} wallet transactions</span></div>
            <div className="payment-amount"><strong title={row.balance}>{money(row.balance)}</strong><span>Wallet balance</span></div>
            <div className="payment-time"><span>LIFETIME SPEND</span><strong>{money(row.lifetime_spend)}</strong><span>{row.last_activity_at ? date(row.last_activity_at) : date(row.created_at)}</span></div>
            <button className="edit-button" onClick={() => onCustomerChange(row.id)}>View account</button></div></article>)}
        {!loading && !error && !customers.length && <p className="empty-state large">No customers match these filters.</p>}
      </div>{pagination(total, filters.page, loading, (page) => setFilters({ ...filters, page }))}
    </> : profileLoading ? <p className="empty-state large" role="status">Loading customer…</p> : customer && <>
      <div className="customer-profile-heading"><div><h3>{customer.name}</h3><p>{customer.username ? `@${customer.username} · ` : ""}Telegram {customer.telegram_id} · {customer.tier} · {customer.is_blocked ? "Blocked" : "Active"}</p><small>Joined {date(customer.created_at)}</small></div>
        <button className="primary-button compact" onClick={startAdjustment}>Update balance</button></div>
      <div className="customer-summary">{[["Wallet balance", exactMoney(current)], ["Lifetime spend", money(customer.lifetime_spend)], ["Orders", customer.order_count], ["Wallet transactions", customer.transaction_count]].map(([label, value]) => <div key={String(label)}><span>{label}</span><strong>{value}</strong></div>)}</div>
      <div className="customer-tabs" role="tablist" aria-label="Customer history">{kinds.map((kind) => <button key={kind.value} role="tab" id={`customer-tab-${kind.value}`} aria-controls="customer-history" aria-selected={history.kind === kind.value} onClick={() => { setError(""); setHistory({ kind: kind.value, search: "", page: 0 }); }}>{kind.label}</button>)}</div>
      <div role="tabpanel" id="customer-history" aria-labelledby={`customer-tab-${history.kind}`}>
        <div className="customer-history-search"><label>Search {kinds.find((kind) => kind.value === history.kind)?.label.toLowerCase()}<input maxLength={120} value={history.search} onChange={(event) => setHistory({ ...history, search: event.target.value, page: 0 })} placeholder={history.kind === "orders" ? "Order ID, product or status" : history.kind === "wallet" ? "Transaction ID, type or reason" : history.kind === "deposits" ? "Invoice ID, transaction hash or status" : "Action or reason"} /></label></div>
        <div className="customer-activity" aria-busy={activityLoading}>
          {activityLoading ? <p className="empty-state" role="status">Loading history…</p> : activity.map((row) => <article key={row.id} className="customer-activity-row">
            <div className="customer-activity-heading"><strong>{history.kind === "orders" ? row.code : history.kind === "wallet" ? row.kind?.replaceAll("_", " ") : history.kind === "deposits" ? row.reference : row.action}</strong><small>{date(row.created_at)} IST</small></div>
            {history.kind === "orders" && <><p>{row.items?.map((item) => `${item.name} × ${item.quantity}`).join(" · ") || "No product details"}</p><div className="customer-activity-heading"><span>{row.status?.replaceAll("_", " ")} · {money(row.total ?? "0")}</span><button className="edit-button" onClick={() => onOrderOpen(row.id)}>Order details →</button></div><small>Order ID: {row.id}</small></>}
            {history.kind === "wallet" && <><p>{exactMoney(units(row.amount ?? "0") ?? BigInt(0))} · Balance after: {exactMoney(units(row.balance_after ?? "0") ?? BigInt(0))}</p><p>{row.reference}</p><small>Transaction ID: {row.id}</small></>}
            {history.kind === "deposits" && <p>{row.source === "transfer" ? "On-chain transfer" : "Deposit invoice"} · {row.status} · {exactMoney(units(row.amount ?? "0") ?? BigInt(0))}</p>}
            {history.kind === "audit" && <><small>{row.admin_telegram_id ? `Admin Telegram ${row.admin_telegram_id}` : "Admin identity no longer available"} · {row.entity_type} {row.entity_id}</small><dl>{Object.entries(row.details ?? {}).map(([key, value]) => <div key={key}><dt>{key.replaceAll("_", " ")}</dt><dd>{typeof value === "object" ? JSON.stringify(value) : String(value ?? "—")}</dd></div>)}</dl></>}
          </article>)}
          {!activityLoading && !activity.length && <p className="empty-state">No {kinds.find((kind) => kind.value === history.kind)?.label.toLowerCase()} match this search.</p>}
        </div>{pagination(activityTotal, history.page, activityLoading, (page) => setHistory({ ...history, page }))}
      </div>
    </>}
    {adjusting && customer && <div className="modal-backdrop" role="presentation"><section ref={dialog} className="product-modal" role="dialog" aria-modal="true" aria-labelledby="balance-title">
      <div className="modal-heading"><div><p className="eyebrow">CUSTOMER WALLET</p><h2 id="balance-title">Update balance</h2><p className="panel-subtitle">{customer.username ? `@${customer.username}` : customer.name} · Telegram {customer.telegram_id}</p></div><button className="modal-close" aria-label="Close balance editor" disabled={saving} onClick={() => setAdjusting(false)}>×</button></div>
      <form className="product-form" onSubmit={adjust}><label>Action<select value={mode} disabled={saving} onChange={(event) => { setMode(event.target.value); setAmount(""); setAdjustError(""); }}><option value="add">Add funds</option><option value="deduct">Deduct funds</option><option value="set">Set exact balance</option><option value="reset">Reset balance to zero</option></select></label>
        {mode !== "reset" && <label>{mode === "set" ? "New balance (USD)" : "Amount (USD)"}<input required type="number" min={mode === "set" ? "0" : "0.01"} step="0.01" max="999999999999.99" value={amount} disabled={saving} onChange={(event) => setAmount(event.target.value)} /></label>}
        <label>Reason<input required minLength={3} maxLength={120} value={reason} disabled={saving} onChange={(event) => setReason(event.target.value)} placeholder="Explain why this balance is changing" /></label>
        <div className="balance-preview"><span>Current balance<strong>{exactMoney(current)}</strong></span><span>Balance after change<strong>{after === null ? "Enter an amount" : exactMoney(after)}</strong></span></div>
        {after !== null && after < BigInt(0) && <p className="customer-error">The deduction exceeds the current balance.</p>}
        <p className="field-hint">Saves a wallet transaction and an admin audit record. The balance cannot go below zero.</p>
        {adjustError && <p role="alert" className="customer-error">{adjustError}</p>}
        <div className="modal-actions"><button type="button" className="cancel-button" disabled={saving} onClick={() => setAdjusting(false)}>Cancel</button><button className="primary-button compact" disabled={saving || !valid || reason.trim().length < 3}>{saving ? "Saving…" : "Confirm balance change"}</button></div>
      </form></section></div>}
  </section>;
}
