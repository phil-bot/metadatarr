import { useState } from "react";
import { ApiError, apiGet, apiWrite, errorMessage } from "../lib/api";
import { useLoad } from "../lib/hooks";
import { formatTs } from "../lib/format";
import type { Ticket } from "../lib/types";
import { ErrorBox, Loading, Notice } from "./ui";

type ActionSettings = { id: string; enabled: boolean; registered: boolean; sendsToTvdb: boolean };

type TranslationPreview = {
  previewId: string;
  expiresAt: number;
  effect: string;
  preview: { copyText: string; link: string; languageLabel: string; seriesTitle: string; items: unknown[] };
};

type Tone = "ok" | "warn" | "error";

// Idempotenzschlüssel nur aus sicheren Zeichen (Server-Regel: A-Z, a-z, 0-9, Punkt, Doppelpunkt, Bindestrich).
function newIdempotencyKey(): string {
  return `ui-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

export function TvdbTranslationPanel() {
  const settings = useLoad(() => apiGet<ActionSettings>("/api/v1/actions/tvdb-translation"), []);
  const tickets = useLoad(() => apiGet<{ items: Ticket[] }>("/api/v1/tickets"), []);
  const [ticketId, setTicketId] = useState<number | null>(null);
  const [preview, setPreview] = useState<TranslationPreview | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [msg, setMsg] = useState<{ tone: Tone; text: string } | null>(null);

  const enabled = settings.data?.enabled ?? false;
  const expired = preview ? Date.now() / 1000 > preview.expiresAt : false;

  const reset = () => {
    setPreview(null);
    setConfirmed(false);
    setCopied(false);
  };

  const makePreview = async () => {
    if (ticketId === null) return;
    setBusy(true);
    setMsg(null);
    reset();
    try {
      const result = await apiWrite<TranslationPreview>("POST", "/api/v1/actions/tvdb-translation/preview", { ticketId });
      setPreview(result);
      setIdempotencyKey(newIdempotencyKey());
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  const copyText = async () => {
    if (!preview) return;
    try {
      await navigator.clipboard.writeText(preview.preview.copyText);
      setCopied(true);
    } catch {
      setMsg({ tone: "warn", text: "Die Zwischenablage ist nicht verfügbar. Bitte den Text manuell markieren." });
    }
  };

  const submit = async () => {
    if (!preview || !confirmed || expired) return;
    setBusy(true);
    setMsg(null);
    try {
      const result = await apiWrite<{ state: string; items: number }>("POST", "/api/v1/actions/tvdb-translation/execute", {
        previewId: preview.previewId,
        confirm: true,
        idempotencyKey,
      });
      setMsg({ tone: "ok", text: `Manuelle Erledigung protokolliert (${result.items} Folgen). Nichts wurde an TVDB gesendet.` });
      setTicketId(null);
      tickets.reload();
    } catch (cause) {
      const unknownResult = cause instanceof ApiError && cause.code === "action_result_unknown";
      setMsg({ tone: unknownResult ? "warn" : "error", text: errorMessage(cause) });
    } finally {
      // Jede Ausführung verbraucht die Vorschau; ein neuer Lauf braucht eine neue Vorschau.
      reset();
      setBusy(false);
    }
  };

  return (
    <section className="panel" aria-labelledby="translation-title">
      <h2 id="translation-title">TVDB-Übersetzung (manuell)</h2>
      <p className="small">
        Erstellt einen Kopiertext für die manuelle Übersetzung in TheTVDB. Die Aktion sendet nichts an TVDB und protokolliert nur die
        bestätigte Erledigung.
      </p>
      {msg && <Notice tone={msg.tone === "warn" ? "warn" : msg.tone === "ok" ? "ok" : "error"}>{msg.text}</Notice>}
      {settings.loading && !settings.data && <Loading label="Aktion wird geladen …" />}
      {settings.error && <ErrorBox error={settings.error} onRetry={settings.reload} />}
      {settings.data && !enabled && (
        <Notice tone="info">Die Übersetzungsaktion ist deaktiviert. Sie lässt sich im Abschnitt „Aktivierung“ der Einstellungen einschalten.</Notice>
      )}
      {tickets.loading && !tickets.data && <Loading label="Tickets werden geladen …" />}
      {tickets.error && <ErrorBox error={tickets.error} onRetry={tickets.reload} />}
      {tickets.data && tickets.data.items.length === 0 && <Notice tone="info">Keine Tickets vorhanden.</Notice>}
      {tickets.data && tickets.data.items.length > 0 && (
        <div className="stack">
          <label className="field">
            <span>Ticket</span>
            <select
              value={ticketId ?? ""}
              disabled={!enabled}
              onChange={(event) => {
                setTicketId(event.target.value ? Number(event.target.value) : null);
                reset();
              }}
            >
              <option value="">Bitte wählen</option>
              {tickets.data.items.map((ticket) => (
                <option key={ticket.id} value={ticket.id}>
                  #{ticket.id} · {ticket.seriesTitle} · Staffel {ticket.season}
                </option>
              ))}
            </select>
          </label>
          <div className="row-actions">
            <button type="button" className="btn" disabled={busy || !enabled || ticketId === null} onClick={makePreview}>
              Vorschau erstellen
            </button>
          </div>
        </div>
      )}

      {preview && (
        <div className="stack" aria-label="Vorschau der TVDB-Übersetzung">
          <p>{preview.effect}</p>
          <p className="small">
            {expired ? "Die Vorschau ist abgelaufen. Bitte eine neue erstellen." : `Gültig bis ${formatTs(preview.expiresAt)}.`}
          </p>
          <p>
            Sprache: <strong>{preview.preview.languageLabel}</strong> · Serie: <strong>{preview.preview.seriesTitle}</strong> · Folgen:{" "}
            {preview.preview.items.length}
          </p>
          <pre className="block" tabIndex={0} aria-label="Kopiertext">
            {preview.preview.copyText}
          </pre>
          <div className="row-actions">
            <button type="button" className="btn quiet" onClick={copyText}>
              {copied ? "Kopiert" : "Kopiertext kopieren"}
            </button>
            {preview.preview.link && (
              <a className="btn quiet" href={preview.preview.link} target="_blank" rel="noopener noreferrer">
                Serienseite auf TheTVDB öffnen
              </a>
            )}
          </div>
          <label className="check">
            <input type="checkbox" checked={confirmed} disabled={expired} onChange={(event) => setConfirmed(event.target.checked)} />
            Ich habe die Übersetzung manuell in TheTVDB erledigt. Metadatarr sendet nichts an TVDB.
          </label>
          <div className="row-actions">
            <button type="button" className="btn danger" disabled={busy || !confirmed || expired} onClick={submit}>
              {busy ? "Wird protokolliert …" : "Erledigung protokollieren"}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
