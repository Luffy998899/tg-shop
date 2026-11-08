"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import MaintenanceControl from "./MaintenanceControl";
import ResellerApiControl from "./ResellerApiControl";

type Row = Record<string, unknown>;
type Props = { section: string; tiers?: Row[]; onRefresh?: () => void; onBack?: () => void };
const keyOf = (row: Row, index: number) => String(row.id ?? row.date ?? row.key ?? index);
const display = (value: unknown) => value == null ? "—" : typeof value === "object" ? JSON.stringify(value) : String(value);

const definitions: Record<string, { resource: string; title: string; columns: string[]; fields?: { name: string; label: string; type?: string }[] }> = {
  Coupons: { resource: "coupons", title: "Coupons", columns: ["code", "discount_percent", "uses", "max_uses", "expires_at", "is_active"], fields: [{ name: "code", label: "Coupon code" }, { name: "discount_percent", label: "Discount percent", type: "number" }, { name: "max_uses", label: "Use limit (optional)", type: "number" }, { name: "expires_at", label: "Expires at (optional)", type: "datetime-local" }, { name: "is_active", label: "Active", type: "checkbox" }] },
  Replacements: { resource: "replacements", title: "Replacement requests", columns: ["status", "customer", "telegram_id", "product", "quantity", "reason", "resolution", "created_at"] },
  "Customer Tiers": { resource: "tiers", title: "Customer tiers", columns: ["name", "threshold", "discount_percent"], fields: [{ name: "name", label: "Tier name" }, { name: "threshold", label: "Lifetime spend threshold", type: "number" }, { name: "discount_percent", label: "Discount percent", type: "number" }] },
  Broadcasts: { resource: "broadcasts", title: "Broadcasts", columns: ["message", "status", "recipients", "counts", "created_at"], fields: [{ name: "message", label: "Message" }] },
  "Audit Logs": { resource: "audit-logs", title: "Audit logs", columns: ["action", "entity_type", "entity_id", "admin_id", "details", "created_at"] },
  "Admins & Roles": { resource: "admins", title: "Admins", columns: ["telegram_id", "role", "is_active"], fields: [{ name: "telegram_id", label: "Telegram ID", type: "number" }, { name: "role_id", label: "Role" }, { name: "is_active", label: "Active", type: "checkbox" }] },
  Roles: { resource: "roles", title: "Admin roles", columns: ["name", "permissions"], fields: [{ name: "name", label: "Role name" }, { name: "permissions", label: "Permission codes (comma separated)" }] },
  Reports: { resource: "reports", title: "Reports", columns: ["date", "orders", "revenue"] },
  Settings: { resource: "settings", title: "Runtime settings", columns: ["key", "value"] },
  Health: { resource: "health", title: "System health", columns: ["service", "status", "details"] },
};

export default function ResourceWorkspace({ section, tiers = [], onRefresh, onBack }: Props) {
  const pathname = usePathname();
  const definition = definitions[section];
  const recordId = pathname.split("/")[2] ?? "";
  const [rows, setRows] = useState<Row[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<Row | null>(null);
  const [fields, setFields] = useState<Record<string, string>>({});
  const [tierId, setTierId] = useState("");
  const [replacement, setReplacement] = useState<Row | null>(null);
  const [resolution, setResolution] = useState("");
  const [period, setPeriod] = useState("30");
  const [tierOptions, setTierOptions] = useState<Row[]>(tiers);
  const [roleOptions, setRoleOptions] = useState<Row[]>([]);
  const [showRoles, setShowRoles] = useState(false);
  const [reportData, setReportData] = useState<Row | null>(null);
  const [audienceSize, setAudienceSize] = useState<number | null>(null);

  const load = useCallback(async () => {
    if (!definition) return;
    setLoading(true); setError("");
    try {
      const query = definition.resource === "reports" ? `&days=${period}` : "";
      const detailQuery = recordId ? `&id=${encodeURIComponent(recordId)}` : "";
      const response = await fetch(`/api/admin?resource=${encodeURIComponent(definition.resource)}${query}${detailQuery}`, { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? `Could not load ${section.toLowerCase()}.`);
      if (Array.isArray(data)) setRows(data);
      else if (data && typeof data === "object" && "services" in data) setRows(Object.entries(data.services as Record<string, unknown>).map(([service, status]) => ({ service, status, details: (data.details as Record<string, unknown> | undefined)?.[service] ?? "—" })));
      else if (data && typeof data === "object" && "runtime" in data) setRows(Object.entries(data.runtime as Record<string, unknown>).map(([key, value]) => ({ key, value })));
      else if (data && typeof data === "object" && "daily" in data) { setReportData(data); setRows((data.daily as Row[]).length ? data.daily as Row[] : []); }
      else if (Array.isArray(data.items)) setRows(data.items);
      else if (recordId && data && typeof data === "object") setRows([data]);
      else setRows([]);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not load records."); }
    finally { setLoading(false); }
  }, [definition, period, recordId, section]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (section !== "Broadcasts" || tiers.length) return;
    fetch("/api/admin?resource=tiers", { cache: "no-store" }).then((response) => response.json())
      .then((data) => { if (Array.isArray(data)) setTierOptions(data); }).catch(() => setTierOptions([]));
  }, [section, tiers.length]);
  useEffect(() => {
    if (section !== "Admins & Roles") return;
    fetch("/api/admin?resource=roles", { cache: "no-store" }).then((response) => response.json())
      .then((data) => { if (Array.isArray(data)) setRoleOptions(data); }).catch(() => setRoleOptions([]));
  }, [section]);
  useEffect(() => {
    if (section !== "Broadcasts" || !formOpen) return;
    const query = tierId ? `&tier_id=${encodeURIComponent(tierId)}` : "";
    fetch(`/api/admin?resource=broadcasts&action=audience${query}`, { cache: "no-store" }).then((response) => response.json())
      .then((data) => setAudienceSize(Number(data.recipients ?? 0))).catch(() => setAudienceSize(null));
  }, [formOpen, section, tierId]);

  if (!definition) return null;
  if (section === "Admins & Roles" && showRoles) return <ResourceWorkspace section="Roles" onBack={() => setShowRoles(false)} />;
  const openNew = () => { setEditing(null); setFields({}); setTierId(""); setFormOpen(true); };
  const openEdit = (row: Row) => {
    setEditing(row);
    setFields(Object.fromEntries((definition.fields ?? []).map(({ name }) => [name, name === "expires_at" && row[name] ? new Date(String(row[name])).toISOString().slice(0, 16) : String(row[name] ?? "")])));
    setFormOpen(true);
  };
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault(); setLoading(true); setError(""); setNotice("");
    try {
      const body: Record<string, unknown> = { ...fields };
      if (section === "Coupons") { body.discount_percent = Number(fields.discount_percent); body.max_uses = fields.max_uses ? Number(fields.max_uses) : null; body.expires_at = fields.expires_at ? new Date(fields.expires_at).toISOString() : null; body.is_active = editing ? fields.is_active === "true" : true; }
      if (section === "Customer Tiers") { body.threshold = Number(fields.threshold); body.discount_percent = Number(fields.discount_percent); }
      if (section === "Broadcasts") { body.audience_tier_id = tierId || null; }
      if (section === "Admins & Roles") { body.telegram_id = Number(fields.telegram_id); body.role_id = fields.role_id; body.is_active = editing ? fields.is_active === "true" : true; }
      if (section === "Roles") body.permissions = fields.permissions.split(",").map((permission) => permission.trim()).filter(Boolean);
      const method = editing ? (["Customer Tiers", "Roles"].includes(section) ? "PUT" : "PATCH") : "POST";
      const id = editing?.id ? `&id=${encodeURIComponent(String(editing.id))}` : "";
      const response = await fetch(`/api/admin?resource=${encodeURIComponent(definition.resource)}${id}`, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not save changes.");
      setFormOpen(false); setNotice(section === "Broadcasts" ? `Broadcast queued for ${data.recipients} customers.` : "Changes saved.");
      await load(); onRefresh?.();
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not save changes."); }
    finally { setLoading(false); }
  };
  const resolve = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault(); if (!replacement) return; setLoading(true); setError("");
    try {
      const response = await fetch(`/api/admin?resource=replacements&id=${replacement.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ status: fields.status || "RESOLVED", resolution }) });
      const data = await response.json(); if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not resolve request.");
      setReplacement(null); setResolution(""); await load();
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not resolve request."); }
    finally { setLoading(false); }
  };

  return <section className="panel deposits-panel"><div className="panel-heading deposits-heading"><div><p className="eyebrow">OPERATIONS</p><h2>{recordId ? `${definition.title} detail` : definition.title}</h2><p className="panel-subtitle">Records and status from the Nova Keys database.</p></div><div className="catalog-actions">{recordId && <button className="secondary-button compact" onClick={() => window.history.back()}>← Back to list</button>}{onBack && <button className="secondary-button compact" onClick={onBack}>← Back to admins</button>}{section === "Reports" && <select aria-label="Report date range" value={period} onChange={(event) => setPeriod(event.target.value)}><option value="7">Last 7 days</option><option value="30">Last 30 days</option><option value="90">Last 90 days</option><option value="365">Last 365 days</option></select>}{definition.fields && section !== "Replacements" && !recordId && <button className="primary-button compact" onClick={openNew}>{section === "Broadcasts" ? "Compose broadcast" : section === "Admins & Roles" ? "Add admin" : `Add ${section.slice(0, -1).toLowerCase()}`}</button>}<button className="refresh-button" onClick={() => void load()} disabled={loading}>↻ Refresh</button></div></div>
    {section === "Admins & Roles" && <div className="ledger-toolbar"><button className="secondary-button compact" onClick={() => setShowRoles(true)}>Manage roles and permissions →</button></div>}
    {error && <div className="error-banner"><span>{error}</span><button onClick={() => setError("")}>Dismiss</button></div>}{notice && <div className="save-success">{notice}</div>}
    {section === "Settings" && <><MaintenanceControl /><ResellerApiControl /></>}
    <div className="generic-table-wrap">
      <table className="generic-table">
        <thead><tr>{definition.columns.map((column) => <th key={column}>{column.replaceAll("_", " ")}</th>)}{["Customer Tiers", "Replacements", "Coupons", "Admins & Roles", "Roles"].includes(section) && <th>Actions</th>}</tr></thead>
        <tbody>
          {rows.map((row, index) => <tr key={keyOf(row, index)}>
            {definition.columns.map((column) => <td key={column}>{column === "message" ? <span className="truncate-cell">{display(row[column])}</span> : display(row[column])}</td>)}
            {["Customer Tiers", "Coupons", "Admins & Roles", "Roles"].includes(section) && <td><button className="edit-button" onClick={() => openEdit(row)}>Edit</button></td>}
            {section === "Replacements" && <td><button className="edit-button" onClick={() => { setReplacement(row); setResolution(""); }}>Resolve</button></td>}
          </tr>)}
          {!rows.length && <tr><td colSpan={definition.columns.length + 1} className="empty-state">{loading ? "Loading…" : "No records found."}</td></tr>}
        </tbody>
      </table>
    </div>    {section === "Reports" && reportData && <><div className="report-summary">{["revenue", "orders", "new_customers", "average_order_value"].map((key) => <div className="stat-card" key={key}><span className="eyebrow">{key.replaceAll("_", " ")}</span><strong>{display(reportData[key])}</strong><small>Last {String(reportData.period_days)} days</small></div>)}</div><div className="report-chart panel"><div className="panel-heading"><div><p className="eyebrow">SALES PERFORMANCE</p><h3>Revenue by day</h3></div></div><div style={{ width: "100%", height: 280 }}><ResponsiveContainer><BarChart data={rows}><CartesianGrid stroke="#282d2a" vertical={false} /><XAxis dataKey="date" tick={{ fill: "#8c9691", fontSize: 10 }} /><YAxis tick={{ fill: "#8c9691", fontSize: 10 }} /><Tooltip contentStyle={{ background: "#171b19", border: "1px solid #343a36", borderRadius: 8 }} /><Bar dataKey="revenue" fill="#9295ff" radius={[4, 4, 0, 0]} /></BarChart></ResponsiveContainer></div></div><div className="report-products"><h3>Top selling products</h3>{(reportData.top_products as Row[]).map((product, index) => <div key={`${String(product.name)}-${index}`}><span>{String(product.name)}</span><strong>{String(product.quantity)} sold · ${String(product.revenue)}</strong></div>)}{!(reportData.top_products as Row[]).length && <p className="empty-state">No paid orders in this period.</p>}</div></>}
    {formOpen && <div className="modal-backdrop" role="presentation"><section className="product-modal" role="dialog" aria-modal="true"><div className="modal-heading"><div><p className="eyebrow">{section.toUpperCase()}</p><h2>{editing ? "Edit" : "Create"} {section === "Broadcasts" ? "broadcast" : section === "Admins & Roles" ? "admin" : section.toLowerCase().replace(/s$/, "")}</h2></div><button className="modal-close" onClick={() => setFormOpen(false)}>×</button></div><form className="product-form" onSubmit={submit}>{(definition.fields ?? []).map((field) => <label key={field.name}>{field.label}{section === "Admins & Roles" && field.name === "role_id" ? <select required value={fields.role_id ?? ""} onChange={(event) => setFields({ ...fields, role_id: event.target.value })}><option value="">Choose a role</option>{roleOptions.map((role) => <option key={String(role.id)} value={String(role.id)}>{String(role.name)}</option>)}</select> : field.type === "checkbox" ? <input type="checkbox" checked={fields[field.name] === "true"} onChange={(event) => setFields({ ...fields, [field.name]: String(event.target.checked) })} /> : section === "Broadcasts" && field.name === "message" ? <textarea required rows={7} maxLength={4000} value={fields[field.name] ?? ""} onChange={(event) => setFields({ ...fields, [field.name]: event.target.value })} /> : <input required={field.name !== "max_uses" && field.name !== "expires_at"} type={field.type ?? "text"} min={field.type === "number" ? 0 : undefined} value={fields[field.name] ?? ""} onChange={(event) => setFields({ ...fields, [field.name]: event.target.value })} />}</label>)}{section === "Broadcasts" && <label>Audience tier<select value={tierId} onChange={(event) => setTierId(event.target.value)}><option value="">All customers</option>{tierOptions.map((tier) => <option key={String(tier.id)} value={String(tier.id)}>{String(tier.name)}</option>)}</select><small className="field-hint">{audienceSize == null ? "Calculating audience…" : `${audienceSize} eligible recipients`}. Queue includes currently unblocked customers.</small></label>}<div className="modal-actions"><button type="button" className="cancel-button" onClick={() => setFormOpen(false)}>Cancel</button><button className="primary-button compact" disabled={loading || (section === "Broadcasts" && audienceSize === 0)}>{loading ? "Saving…" : section === "Broadcasts" ? "Queue broadcast" : "Save"}</button></div></form></section></div>}
    {replacement && <div className="modal-backdrop" role="presentation"><section className="product-modal" role="dialog" aria-modal="true"><div className="modal-heading"><div><p className="eyebrow">REPLACEMENT REVIEW</p><h2>{String(replacement.product ?? "Request")}</h2><p className="panel-subtitle">{String(replacement.customer ?? "")} · {String(replacement.reason ?? "")}</p></div><button className="modal-close" onClick={() => setReplacement(null)}>×</button></div><form className="product-form" onSubmit={resolve}><label>Decision<select value={fields.status ?? "RESOLVED"} onChange={(event) => setFields({ status: event.target.value })}><option value="RESOLVED">Resolved</option><option value="APPROVED">Approved</option><option value="REJECTED">Rejected</option></select></label><label>Resolution<textarea required rows={4} value={resolution} onChange={(event) => setResolution(event.target.value)} /></label><div className="modal-actions"><button type="button" className="cancel-button" onClick={() => setReplacement(null)}>Cancel</button><button className="primary-button compact">Save resolution</button></div></form></section></div>}
  </section>;
}

