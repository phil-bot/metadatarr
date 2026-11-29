import { useState } from "react";
import { apiGet, apiWrite, errorMessage } from "../lib/api";
import { useLoad } from "../lib/hooks";
import { ErrorBox, Loading, Notice } from "./ui";

type TvdbReadSettings = {
  enabled: boolean;
  active: boolean;
  keyStatus: "konfiguriert" | "fehlt";
  registered: boolean;
  hosts: string[];
  languages: string[];
  nightly: boolean;
  nightlyNote: string;
  writesExternal: boolean;
};

export function TvdbReadPanel() {
  const state = useLoad(() => apiGet<TvdbReadSettings>("/api/v1/tvdb-read"), []);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const toggle = async (enabled: boolean) => {
    setBusy(true);
    setMsg(null);
    try {
      await apiWrite<TvdbReadSettings>("PUT", "/api/v1/tvdb-read/enabled", { enabled });
      setMsg({ tone: "ok", text: enabled ? "TVDB-Lesequelle aktiviert." : "TVDB-Lesequelle deaktiviert." });
      state.reload();
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  const data = state.data;
  return (
    <section className="panel" aria-labelledby="tvdb-read-title">
      <h2 id="tvdb-read-title">TVDB (lesend, API v4)</h2>
      <p className="small">Liest nur Übersetzungsstände von TheTVDB. Es werden keine Daten an TVDB geschrieben.</p>
      {msg && <Notice tone={msg.tone === "ok" ? "ok" : "error"}>{msg.text}</Notice>}
      {state.loading && !data && <Loading label="Lesequelle wird geladen …" />}
      {state.error && <ErrorBox error={state.error} onRetry={state.reload} />}
      {data && (
        <div className="stack">
          <p>
            Status: <strong>{data.enabled ? "aktiviert" : "deaktiviert"}</strong> · Schlüssel: <strong>{data.keyStatus}</strong>
          </p>
          {data.enabled && !data.active && (
            <Notice tone="warn">Die Quelle ist aktiviert, aber ohne konfigurierten Schlüssel inaktiv. Der Schlüssel wird nur über die Umgebung gesetzt.</Notice>
          )}
          <p className="small">Sprachen: {data.languages.join(", ")} · Host: {data.hosts.join(", ")} · {data.nightlyNote}</p>
          <div className="row-actions">
            <button type="button" className="btn" disabled={busy} onClick={() => toggle(!data.enabled)}>
              {data.enabled ? "Deaktivieren" : "Aktivieren"}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
