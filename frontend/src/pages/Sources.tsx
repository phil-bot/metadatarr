import { useState, type ChangeEvent } from "react";
import { apiGet, apiWrite, errorMessage } from "../lib/api";
import { useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import type { Msg, OrphanItem, SourceInfo } from "../lib/types";
import { Chip, ErrorBox, Link, Loading, Notice, PageHeader } from "../components/ui";

// Deklarative Quellen tragen das Präfix decl-; eingebaute Quellen bleiben unverändert.
const isDeclarative = (id: string) => id.startsWith("decl-");

export default function Sources() {
  const sources = useLoad(() => apiGet<{ items: SourceInfo[] }>("/api/v1/sources"), []);
  const orphans = useLoad(() => apiGet<{ items: OrphanItem[] }>("/api/v1/candidates/orphaned"), []);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [msg, setMsg] = useState<Msg | null>(null);

  const toggle = async (source: SourceInfo) => {
    // Aktivieren einer deklarativen Quelle geht nur im Editor, weil dort die Netzfreigabe bestätigt wird.
    if (isDeclarative(source.id) && !source.enabled) {
      navigate(`/quellen/${source.id}`);
      return;
    }
    setBusyId(source.id);
    setMsg(null);
    try {
      await apiWrite("PUT", `/api/v1/sources/${source.id}/enabled`, { enabled: !source.enabled });
      setMsg({ tone: "ok", text: `${source.name} ${source.enabled ? "deaktiviert" : "aktiviert"}.` });
      sources.reload();
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusyId(null);
    }
  };

  const exportSource = async (source: SourceInfo) => {
    setBusyId(source.id);
    setMsg(null);
    try {
      const payload = await apiGet<unknown>(`/api/v1/sources/${source.id}/export`);
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `${source.id}.json`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setMsg({ tone: "ok", text: "Export erstellt. Zugangsdaten sind nicht enthalten." });
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusyId(null);
    }
  };

  const importFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setMsg(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(await file.text());
    } catch {
      setMsg({ tone: "error", text: "Die Datei ist kein gültiges JSON." });
      return;
    }
    try {
      const result = await apiWrite<{ item: { name: string }; secretsRequired: { slot: string }[] }>(
        "POST",
        "/api/v1/sources/import",
        parsed,
      );
      const hint = result.secretsRequired.length > 0 ? " Zugangsdaten bitte im Editor eintragen." : "";
      setMsg({ tone: "ok", text: `${result.item.name} importiert und deaktiviert.${hint}` });
      sources.reload();
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    }
  };

  const removeSource = async (source: SourceInfo) => {
    if (!window.confirm(`Quelle „${source.name}“ löschen? Zugangsdaten und Freigaben werden entfernt.`)) return;
    setBusyId(source.id);
    setMsg(null);
    try {
      const result = await apiWrite<{ candidatesKept: number }>("DELETE", `/api/v1/sources/${source.id}`);
      setMsg({
        tone: "ok",
        text: `${source.name} gelöscht. ${result.candidatesKept} Vorschläge bleiben mit der Kennzeichnung „Quelle gelöscht“ erhalten.`,
      });
      sources.reload();
      orphans.reload();
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusyId(null);
    }
  };

  return (
    <>
      <PageHeader eyebrow="QUELLEN" title="Metadaten-Quellen" />
      <p className="intro">
        Quellen liefern Vorschläge für fehlende Titel. Die Konfiguration ist lokal; Zugangsdaten stehen nur in der Umgebung oder im
        geschützten Speicher und werden nie angezeigt. Eigene Quellen legst du im Editor an; sie starten deaktiviert und brauchen eine
        ausdrückliche Netzfreigabe.
      </p>
      <div className="row-actions">
        <Link to="/quellen/neu" className="btn">
          Neue Quelle
        </Link>
        <label className="btn quiet file-button">
          Quelle importieren
          <input type="file" accept="application/json,.json" className="sr-only" onChange={importFile} />
        </label>
      </div>
      {msg && <Notice tone={msg.tone === "ok" ? "ok" : "error"}>{msg.text}</Notice>}
      {orphans.data && orphans.data.items.length > 0 && (
        <Notice tone="info">
          {orphans.data.items.map((item) => (
            <span key={item.sourceId} className="block">
              {item.label}: {item.count} Vorschläge stammen von einer entfernten Quelle.
            </span>
          ))}
        </Notice>
      )}
      {sources.loading && !sources.data && <Loading label="Quellen werden geladen …" />}
      {sources.error && <ErrorBox error={sources.error} onRetry={sources.reload} />}
      {sources.data && (
        <ul className="cards">
          {sources.data.items.map((source) => {
            const declarative = isDeclarative(source.id);
            return (
              <li key={source.id} className="card">
                <div className="card-head">
                  <h2>{source.name}</h2>
                  <button
                    type="button"
                    className={source.enabled ? "btn" : "btn quiet"}
                    aria-pressed={source.enabled}
                    disabled={busyId === source.id}
                    onClick={() => toggle(source)}
                  >
                    {source.enabled ? "Aktiv" : "Inaktiv"}
                  </button>
                </div>
                <div className="row-actions">
                  <Chip>{source.nightlyCapable ? "nachts möglich" : "nur auf Knopfdruck"}</Chip>
                  <Chip tone={source.includeInNightly ? "ok" : ""}>
                    {source.includeInNightly ? "im Nachtlauf" : "nicht im Nachtlauf"}
                  </Chip>
                  <Chip tone={source.credentialsConfigured ? "ok" : ""}>
                    {source.credentialsConfigured ? "Zugangsdaten vorhanden" : "keine Zugangsdaten hinterlegt"}
                  </Chip>
                  {declarative && <Chip>eigene Quelle</Chip>}
                </div>
                <p className="small">Erlaubte Hosts: {source.hosts.length > 0 ? source.hosts.join(", ") : "keine"}</p>
                <p className="small">Sprachen: {source.languages.length > 0 ? source.languages.join(", ") : "nicht festgelegt"}</p>
                {declarative && (
                  <div className="row-actions">
                    <Link to={`/quellen/${source.id}`} className="btn quiet">
                      Bearbeiten
                    </Link>
                    <button
                      type="button"
                      className="btn quiet"
                      disabled={busyId === source.id}
                      onClick={() => exportSource(source)}
                    >
                      Exportieren
                    </button>
                    <button
                      type="button"
                      className="btn quiet danger"
                      disabled={busyId === source.id}
                      onClick={() => removeSource(source)}
                    >
                      Löschen
                    </button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}
