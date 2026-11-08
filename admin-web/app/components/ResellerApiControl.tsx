"use client";

import { useEffect, useState } from "react";

export default function ResellerApiControl() {
  const [enabled, setEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    void fetch("/api/admin?resource=reseller-api").then(async (response) => {
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not load reseller API state.");
      setEnabled(Boolean(data.enabled));
    }).catch((caught) => setError(caught instanceof Error ? caught.message : "Could not load reseller API state.")).finally(() => setLoading(false));
  }, []);
  async function toggle() {
    setSaving(true); setError("");
    try {
      const response = await fetch("/api/admin?resource=reseller-api", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: !enabled }) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not update reseller API.");
      setEnabled(Boolean(data.enabled));
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not update reseller API."); }
    finally { setSaving(false); }
  }
  return <section className="panel" style={{ marginBottom: 18 }}><div className="panel-heading"><div><p className="eyebrow">RESELLER PROGRAM</p><h2>Reseller API</h2><p className="panel-subtitle">When disabled, reseller keys cannot list products or place purchases. Existing keys remain available when re-enabled.</p></div><button className={enabled ? "danger-button" : "primary-button compact"} onClick={() => void toggle()} disabled={loading || saving}>{loading ? "Loading…" : saving ? "Saving…" : enabled ? "Turn API off" : "Turn API on"}</button></div>{error && <div className="error-banner">{error}</div>}<p className="field-hint">Status: <strong>{loading ? "Checking…" : enabled ? "Enabled" : "Disabled"}</strong></p></section>;
}
