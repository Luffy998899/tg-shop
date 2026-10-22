"use client";

import { useCallback, useEffect, useState } from "react";

export default function MaintenanceControl() {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const load = useCallback(async () => {
    setBusy(true); setError("");
    try {
      const response = await fetch("/api/admin?resource=maintenance", { cache: "no-store" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not load maintenance status.");
      setEnabled(data.enabled); setMessage(data.message);
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not load maintenance status."); }
    finally { setBusy(false); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const save = async (next: boolean) => {
    setBusy(true); setError(""); setNotice("");
    try {
      const response = await fetch("/api/admin?resource=maintenance", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: next, message }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail ?? data.error ?? "Could not update maintenance.");
      setEnabled(data.enabled); setMessage(data.message);
      setNotice(data.broadcast_id ? `Bot paused. Announcement queued for ${data.recipients} customers. Track delivery in Broadcasts.` : next ? "Maintenance message saved." : "Maintenance is off. Customers can use the bot again.");
    } catch (caught) { setError(caught instanceof Error ? caught.message : "Could not update maintenance."); }
    finally { setBusy(false); }
  };

  return <div className="panel">
    <div className="panel-heading"><div><h3>Bot maintenance {enabled === null ? "" : enabled ? "· ON" : "· OFF"}</h3>
      <p>Pause all customer commands, buttons, purchases and new deposits. Admin tools and monitoring of existing payments remain available.</p>
      <p>Turning maintenance on queues one announcement to all unblocked customers. The broadcast worker must be running. Automatic sweeps are paused.</p>
    </div></div>
    {error && <div className="error-banner" role="alert">{error}<button disabled={busy} onClick={() => void load()}>Reload status</button></div>}
    {notice && <div className="save-success" role="status">{notice}</div>}
    <label>Maintenance message<textarea aria-label="Maintenance message" value={message} maxLength={4000} rows={4} disabled={busy || enabled === null} onChange={(event) => setMessage(event.target.value)} /></label>
    <div className="catalog-actions">
      <button className="primary-button" disabled={busy || enabled === null || !message.trim()} onClick={() => void save(true)}>{enabled ? "Save maintenance message" : "Turn on maintenance & broadcast"}</button>
      {enabled && <button className="secondary-button" disabled={busy || !message.trim()} onClick={() => void save(false)}>Turn off maintenance</button>}
    </div>
  </div>;
}
