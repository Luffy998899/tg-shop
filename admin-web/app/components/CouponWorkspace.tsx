"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { usePathname } from "next/navigation";

type Coupon = {
  id: string; code: string; product_id: string | null; product_name: string | null;
  product_price: string | null; discounted_price: string | null; discount_percent: string;
  uses_per_user: number; max_users: number | null; min_quantity: number; uses: number;
  max_uses: number | null; claimed_users: number; is_active: boolean; is_archived: boolean; expires_at: string | null;
};
type Product = { id: string; name: string; price: string; is_active: boolean };
type Claim = { id: string; user_id: string; telegram_id: number; username: string | null; name: string; uses: number; uses_limit: number | null; effective_limit: number; remaining: number; is_active: boolean; claimed_at: string };
type Redemption = { id: string; username: string | null; telegram_id: number; order_id: string; order_code: string; total: string; discount: string; created_at: string };
type Draft = { code: string; product_id: string; discounted_price: string; discount_percent: string; type: string; uses_per_user: string; max_users: string; condition: string; min_quantity: string; max_uses: string; expires_at: string; is_active: boolean; is_archived: boolean };
const blank = (): Draft => ({ code: "", product_id: "", discounted_price: "", discount_percent: "", type: "product", uses_per_user: "1", max_users: "1", condition: "single", min_quantity: "2", max_uses: "", expires_at: "", is_active: true, is_archived: false });
const money = (value: string | null) => value === null ? "—" : new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(Number(value));
const date = (value: string | null) => value ? new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kolkata" }).format(new Date(value)) + " IST" : "No expiry";
const localInput = (value: string | null) => { if (!value) return ""; const d = new Date(value); return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16); };
async function responseData(response: Response) {
  const body = await response.json();
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : body.error ?? "Could not complete this request.");
  return body;
}

export default function CouponWorkspace({ onOrderOpen }: { onOrderOpen: (id: string) => void }) {
  const pathname = usePathname();
  const directId = pathname.startsWith("/coupons/") ? pathname.split("/")[2] : null;
  const [coupons, setCoupons] = useState<Coupon[]>([]);
  const [products, setProducts] = useState<Product[]>([]);
  const [search, setSearch] = useState("");
  const [archived, setArchived] = useState(false);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [formError, setFormError] = useState("");
  const [notice, setNotice] = useState("");
  const [editing, setEditing] = useState<Coupon | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [draft, setDraft] = useState<Draft>(blank);
  const [detail, setDetail] = useState<Coupon | null>(null);
  const [tab, setTab] = useState("customers");
  const [page, setPage] = useState(0);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [claims, setClaims] = useState<Claim[]>([]);
  const [redemptions, setRedemptions] = useState<Redemption[]>([]);
  const [claim, setClaim] = useState<Claim | null>(null);
  const [claimLimit, setClaimLimit] = useState("");
  const [claimActive, setClaimActive] = useState(true);
  const [removing, setRemoving] = useState<Coupon | null>(null);
  const [revision, setRevision] = useState(0);
  const limit = 20;

  const load = useCallback(async () => {
    setLoading(true); setError("");
    try {
      const params = new URLSearchParams({ resource: "coupons", search, include_archived: String(archived) });
      const data = await responseData(await fetch(`/api/admin?${params}`, { cache: "no-store" }));
      setCoupons(data);
      if (detail) {
        const refreshed = await responseData(await fetch(`/api/admin?resource=coupons&id=${detail.id}`, { cache: "no-store" }));
        setDetail(refreshed);
      }
    } catch (caught) { setError((caught as Error).message); }
    finally { setLoading(false); }
  }, [search, archived, detail?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { const timer = window.setTimeout(() => void load(), 250); return () => window.clearTimeout(timer); }, [load, revision]);
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/admin?resource=catalog", { cache: "no-store", signal: controller.signal }).then(responseData).then(setProducts).catch((caught) => { if (!controller.signal.aborted) setError(caught.message); });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (!directId) return;
    const controller = new AbortController();
    fetch(`/api/admin?resource=coupons&id=${encodeURIComponent(directId)}`, { cache: "no-store", signal: controller.signal }).then(responseData).then(setDetail).catch((caught) => { if (!controller.signal.aborted) setError(caught.message); });
    return () => controller.abort();
  }, [directId]);
  useEffect(() => {
    if (!detail) return;
    const controller = new AbortController();
    setHistoryLoading(true); setClaims([]); setRedemptions([]);
    fetch(`/api/admin?resource=coupons&id=${detail.id}&action=${tab}&limit=${limit}&offset=${page * limit}`, { cache: "no-store", signal: controller.signal })
      .then(responseData).then((data) => { if (controller.signal.aborted) return; setHistoryTotal(data.total); if (tab === "customers") setClaims(data.items); else setRedemptions(data.items); })
      .catch((caught) => { if (!controller.signal.aborted) setError(caught.message); })
      .finally(() => { if (!controller.signal.aborted) setHistoryLoading(false); });
    return () => controller.abort();
  }, [detail?.id, tab, page, revision]); // eslint-disable-line react-hooks/exhaustive-deps

  function openForm(coupon: Coupon | null) {
    setEditing(coupon); setFormError("");
    setDraft(coupon ? { code: coupon.code, product_id: coupon.product_id ?? "", discounted_price: coupon.discounted_price ?? "", discount_percent: coupon.discount_percent,
      type: coupon.product_id ? "product" : "percentage", uses_per_user: String(coupon.uses_per_user), max_users: coupon.max_users === null ? "" : String(coupon.max_users),
      condition: coupon.min_quantity > 1 ? "bulk" : "single", min_quantity: String(Math.max(2, coupon.min_quantity)), max_uses: coupon.max_uses === null ? "" : String(coupon.max_uses),
      expires_at: localInput(coupon.expires_at), is_active: coupon.is_active, is_archived: coupon.is_archived } : blank());
    setFormOpen(true);
  }
  async function save(event: FormEvent) {
    event.preventDefault(); if (saving) return; setSaving(true); setFormError("");
    try {
      const body = { code: draft.code, product_id: draft.type === "product" ? draft.product_id : null, discounted_price: draft.type === "product" ? draft.discounted_price : null,
        discount_percent: draft.type === "percentage" ? draft.discount_percent : "0", uses_per_user: Number(draft.uses_per_user), max_users: draft.max_users ? Number(draft.max_users) : null,
        min_quantity: draft.condition === "bulk" ? Number(draft.min_quantity) : 1, max_uses: draft.max_uses ? Number(draft.max_uses) : null,
        expires_at: draft.expires_at ? new Date(draft.expires_at).toISOString() : null, is_active: draft.is_active, is_archived: draft.is_archived };
      await responseData(await fetch(`/api/admin?resource=coupons${editing ? `&id=${editing.id}` : ""}`, { method: editing ? "PATCH" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }));
      setFormOpen(false); setNotice("Coupon saved."); setRevision((value) => value + 1);
    } catch (caught) { setFormError((caught as Error).message); }
    finally { setSaving(false); }
  }
  async function remove() {
    if (!removing || saving) return; setSaving(true); setFormError("");
    try {
      await responseData(await fetch(`/api/admin?resource=coupons&id=${removing.id}`, { method: "DELETE" }));
      setRemoving(null); setDetail(null); setNotice("Coupon removed from active coupons. Its customer and order history is preserved under archived coupons."); setRevision((value) => value + 1);
    } catch (caught) { setFormError((caught as Error).message); }
    finally { setSaving(false); }
  }
  async function saveClaim(event: FormEvent) {
    event.preventDefault(); if (!claim || !detail || saving) return; setSaving(true); setFormError("");
    try {
      await responseData(await fetch(`/api/admin?resource=coupons&id=${detail.id}&action=customers&claim_id=${claim.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ uses_limit: claimLimit === "" ? null : Number(claimLimit), is_active: claimActive }) }));
      setClaim(null); setNotice("Customer coupon allowance updated."); setRevision((value) => value + 1);
    } catch (caught) { setFormError((caught as Error).message); }
    finally { setSaving(false); }
  }
  const selectedProduct = products.find((product) => product.id === draft.product_id);
  const newPriceValid = draft.type !== "product" || (selectedProduct && Number(draft.discounted_price) < Number(selectedProduct.price));
  const openDetail = (coupon: Coupon) => { setDetail(coupon); setTab("customers"); setPage(0); };

  return <section className="panel deposits-panel coupon-workspace">
    <div className="panel-heading deposits-heading"><div><p className="eyebrow">PRODUCT DISCOUNTS</p><h2>{detail ? detail.code : "Coupons"}</h2><p className="panel-subtitle">Set product prices, customer limits, and single or bulk purchase conditions.</p></div><div className="catalog-actions">{detail && <button className="edit-button" onClick={() => setDetail(null)}>← All coupons</button>}<button className="primary-button compact" onClick={() => openForm(detail)}>{detail ? "Edit coupon" : "Add coupon"}</button><button className="refresh-button" disabled={loading} onClick={() => setRevision((value) => value + 1)}>Refresh</button></div></div>
    {error && <p className="customer-error" role="alert">{error}</p>}{notice && <p className="customer-notice" role="status">{notice}</p>}
    {!detail ? <><div className="coupon-toolbar"><label>Search coupons<input value={search} maxLength={80} onChange={(event) => setSearch(event.target.value)} placeholder="Code or product" /></label><label className="coupon-check"><input type="checkbox" checked={archived} onChange={(event) => setArchived(event.target.checked)} /> Include archived coupons</label></div>
      <div className="generic-table-wrap"><table className="generic-table"><thead><tr>{["Code", "Product", "Current price", "Discounted unit price", "Uses per customer", "Customers", "Condition", "Completed uses", "Status", "Actions"].map((label) => <th key={label}>{label}</th>)}</tr></thead><tbody>
        {coupons.map((coupon) => <tr key={coupon.id}><td><button className="plain-link" onClick={() => openDetail(coupon)}>{coupon.code}</button></td><td>{coupon.product_name ?? "All products (percentage)"}</td><td>{money(coupon.product_price)}</td><td>{coupon.discounted_price !== null ? money(coupon.discounted_price) : `${coupon.discount_percent}% off`}</td><td>{coupon.uses_per_user}</td><td>{coupon.claimed_users} / {coupon.max_users ?? "Unlimited"}</td><td>{coupon.min_quantity > 1 ? `Bulk · ${coupon.min_quantity}+ items` : "Single · any quantity"}</td><td>{coupon.uses}{coupon.max_uses !== null ? ` / ${coupon.max_uses}` : ""}</td><td>{coupon.is_archived ? "Archived" : coupon.is_active ? "Active" : "Disabled"}</td><td><div className="coupon-actions"><button className="edit-button" onClick={() => openDetail(coupon)}>Customers / history</button><button className="edit-button" onClick={() => openForm(coupon)}>Edit</button>{!coupon.is_archived && <button className="edit-button delete-button" onClick={() => { setFormError(""); setRemoving(coupon); }}>Remove</button>}</div></td></tr>)}
        {!coupons.length && <tr><td colSpan={10} className="empty-state">{loading ? "Loading coupons…" : "No coupons found."}</td></tr>}
      </tbody></table></div></> : <>
      <div className="customer-summary coupon-summary">{[["Product", detail.product_name ?? "All products"], ["Current product price", money(detail.product_price)], ["Discounted unit price", detail.discounted_price !== null ? money(detail.discounted_price) : `${detail.discount_percent}% off`], ["Uses per customer", detail.uses_per_user], ["Customers claimed / limit", `${detail.claimed_users} / ${detail.max_users ?? "Unlimited"}`], ["Condition", detail.min_quantity > 1 ? `Bulk · at least ${detail.min_quantity}` : "Any quantity"], ["Completed purchases", detail.uses], ["Expires", date(detail.expires_at)]].map(([label, value]) => <div key={label}><span>{label}</span><strong>{value}</strong></div>)}</div>
      <p className="coupon-help">A valid code entry claims a customer slot. Each completed purchase uses one allowance, regardless of quantity. Removing a coupon preserves this history.</p>
      <div className="customer-tabs">{["customers", "redemptions"].map((value) => <button key={value} aria-pressed={tab === value} onClick={() => { setTab(value); setPage(0); }}>{value === "customers" ? "Claimed customers" : "Purchase history"}</button>)}</div>
      <div className="generic-table-wrap"><table className="generic-table"><thead><tr>{(tab === "customers" ? ["Customer", "Telegram ID", "Claimed", "Used", "Limit", "Remaining", "Status", "Actions"] : ["Customer", "Order", "Discount", "Paid", "Date"]).map((label) => <th key={label}>{label}</th>)}</tr></thead><tbody>
        {tab === "customers" ? claims.map((row) => <tr key={row.id}><td>{row.username ? `@${row.username}` : row.name}</td><td>{row.telegram_id}</td><td>{date(row.claimed_at)}</td><td>{row.uses}</td><td>{row.effective_limit}{row.uses_limit === null ? " (default)" : ""}</td><td>{row.remaining}</td><td>{row.is_active ? "Active" : "Disabled"}</td><td><button className="edit-button" onClick={() => { setClaim(row); setClaimLimit(row.uses_limit === null ? "" : String(row.uses_limit)); setClaimActive(row.is_active); setFormError(""); }}>Edit allowance</button></td></tr>) : redemptions.map((row) => <tr key={row.id}><td>{row.username ? `@${row.username}` : `Telegram ${row.telegram_id}`}</td><td><button className="plain-link" onClick={() => onOrderOpen(row.order_id)}>{row.order_code} →</button></td><td>{money(row.discount)}</td><td>{money(row.total)}</td><td>{date(row.created_at)}</td></tr>)}
        {(tab === "customers" ? !claims.length : !redemptions.length) && <tr><td colSpan={8} className="empty-state">{historyLoading ? "Loading…" : "No records yet."}</td></tr>}
      </tbody></table></div><div className="customer-pagination"><span>{historyTotal} records</span><div><button className="edit-button" disabled={historyLoading || page === 0} onClick={() => setPage(page - 1)}>Previous</button><button className="edit-button" disabled={historyLoading || (page + 1) * limit >= historyTotal} onClick={() => setPage(page + 1)}>Next</button></div></div>
    </>}
    {formOpen && <div className="modal-backdrop" role="presentation"><section className="product-modal" role="dialog" aria-modal="true" aria-labelledby="coupon-form-title"><div className="modal-heading"><div><p className="eyebrow">COUPON SETUP</p><h2 id="coupon-form-title">{editing ? "Edit coupon" : "Create coupon"}</h2></div><button className="modal-close" aria-label="Close" disabled={saving} onClick={() => setFormOpen(false)}>×</button></div><form className="product-form" onSubmit={save}>
      <fieldset disabled={saving} className="coupon-fields"><label>Coupon code<input required minLength={2} maxLength={48} value={draft.code} onChange={(event) => setDraft({ ...draft, code: event.target.value.toUpperCase() })} /></label>
      <label>Discount type<select value={draft.type} onChange={(event) => setDraft({ ...draft, type: event.target.value })}><option value="product">Fixed price for one product</option><option value="percentage">Percentage discount (all products)</option></select></label>
      {draft.type === "product" ? <><label>Product<select required value={draft.product_id} onChange={(event) => setDraft({ ...draft, product_id: event.target.value })}><option value="">Choose a product</option>{products.map((product) => <option key={product.id} value={product.id}>{product.name}{product.is_active ? "" : " (disabled)"}</option>)}</select></label><div className="balance-preview"><span>Current product price<strong>{money(selectedProduct?.price ?? null)}</strong></span><span>Discounted price per item<strong>{draft.discounted_price ? money(draft.discounted_price) : "Enter below"}</strong></span></div><label>Discounted unit price (USD)<input required type="number" min="0" step="0.01" value={draft.discounted_price} onChange={(event) => setDraft({ ...draft, discounted_price: event.target.value })} /></label>{selectedProduct && !newPriceValid && <p className="customer-error">The discounted price must be lower than the product price.</p>}</> : <label>Discount percentage<input required type="number" min="0.01" max="100" step="0.01" value={draft.discount_percent} onChange={(event) => setDraft({ ...draft, discount_percent: event.target.value })} /></label>}
      <div className="form-columns"><label>Uses per customer (1–100)<input required type="number" min="1" max="100" step="1" value={draft.uses_per_user} onChange={(event) => setDraft({ ...draft, uses_per_user: event.target.value })} /></label><label>Customer limit<input type="number" min="1" max="2147483647" step="1" value={draft.max_users} onChange={(event) => setDraft({ ...draft, max_users: event.target.value })} placeholder="Blank = unlimited" /></label></div>
      <label>Condition<select value={draft.condition} onChange={(event) => setDraft({ ...draft, condition: event.target.value })}><option value="single">Single — any quantity</option><option value="bulk">Bulk — minimum quantity required</option></select></label>{draft.condition === "bulk" && <label>Minimum quantity to receive the discounted price<input required type="number" min="2" max="100" step="1" value={draft.min_quantity} onChange={(event) => setDraft({ ...draft, min_quantity: event.target.value })} /></label>}
      <label>Total purchase limit (optional)<input type="number" min="1" max="2147483647" value={draft.max_uses} onChange={(event) => setDraft({ ...draft, max_uses: event.target.value })} placeholder="Blank = only customer and per-customer limits apply" /></label><label>Expiry (your local time, optional)<input type="datetime-local" value={draft.expires_at} onChange={(event) => setDraft({ ...draft, expires_at: event.target.value })} /></label>
      <label className="coupon-check"><input type="checkbox" checked={draft.is_active} onChange={(event) => setDraft({ ...draft, is_active: event.target.checked })} /> Active</label>{editing && <label className="coupon-check"><input type="checkbox" checked={draft.is_archived} onChange={(event) => setDraft({ ...draft, is_archived: event.target.checked })} /> Archived (uncheck to restore)</label>}
      <p className="field-hint">A customer claims a slot when they enter a valid code for an eligible order. Fixed coupon prices do not stack with tier discounts; the lower price applies.</p></fieldset>
      {formError && <p className="customer-error" role="alert">{formError}</p>}<div className="modal-actions"><button type="button" className="cancel-button" disabled={saving} onClick={() => setFormOpen(false)}>Cancel</button><button className="primary-button compact" disabled={saving || !newPriceValid}>{saving ? "Saving…" : "Save coupon"}</button></div></form></section></div>}
    {claim && <div className="modal-backdrop" role="presentation"><section className="product-modal" role="dialog" aria-modal="true" aria-labelledby="coupon-claim-title"><div className="modal-heading"><h2 id="coupon-claim-title">Customer allowance</h2><button className="modal-close" aria-label="Close" disabled={saving} onClick={() => setClaim(null)}>×</button></div><form className="product-form" onSubmit={saveClaim}><p>{claim.username ? `@${claim.username}` : claim.name} · Telegram {claim.telegram_id} · {claim.uses} completed uses</p><label>Total uses allowed for this customer (0–100)<input disabled={saving} type="number" min="0" max="100" step="1" value={claimLimit} onChange={(event) => setClaimLimit(event.target.value)} placeholder={`Default: ${detail?.uses_per_user}`} /></label><label className="coupon-check"><input disabled={saving} type="checkbox" checked={claimActive} onChange={(event) => setClaimActive(event.target.checked)} /> Customer claim is active</label><p className="field-hint">Blank uses the coupon default. Completed uses stay in the history. Disabling a claim prevents this customer from using the code and frees a customer slot.</p>{formError && <p className="customer-error" role="alert">{formError}</p>}<div className="modal-actions"><button type="button" className="cancel-button" disabled={saving} onClick={() => setClaim(null)}>Cancel</button><button className="primary-button compact" disabled={saving}>{saving ? "Saving…" : "Save allowance"}</button></div></form></section></div>}
    {removing && <div className="modal-backdrop" role="presentation"><section className="product-modal" role="dialog" aria-modal="true" aria-labelledby="coupon-remove-title"><h2 id="coupon-remove-title">Remove {removing.code}?</h2><p className="coupon-help">This disables the code and moves it to archived coupons. Customer claims and purchase history remain available.</p>{formError && <p className="customer-error" role="alert">{formError}</p>}<div className="modal-actions"><button className="cancel-button" disabled={saving} onClick={() => setRemoving(null)}>Cancel</button><button className="primary-button compact" disabled={saving} onClick={() => void remove()}>{saving ? "Removing…" : "Remove coupon"}</button></div></section></div>}
  </section>;
}
