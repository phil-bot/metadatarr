import { useState, type InputHTMLAttributes, type ReactNode } from "react";
import { apiGet, apiWrite, errorMessage } from "../lib/api";
import { useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import type { DeclDefinition, EditorMeta, EditorView, MappingEntry, Msg, ProbeResult } from "../lib/types";
import { ErrorBox, Loading, Notice, PageHeader } from "../components/ui";

const STEPS = ["Grunddaten", "Anfrage", "Zugang", "Paginierung", "Antwort", "Zuordnung", "Test und Freigabe"];

const AUTH_LABELS: Record<string, string> = {
  none: "Keine Zugangsdaten",
  header: "Eigener Header",
  bearer: "Bearer-Token",
  basic: "Basis-Authentifizierung (Benutzername und Passwort)",
  query: "Parameter in der Adresse (weniger sicher)",
};
const PAGE_LABELS: Record<string, string> = {
  none: "Keine Paginierung",
  page: "Seitenzahl",
  offset: "Versatz (Offset)",
  "next-url": "Nächste Adresse aus der Antwort",
  "link-header": "Link-Header (rel=next)",
  cursor: "Cursor aus der Antwort",
};
const FORMAT_LABELS: Record<string, string> = { json: "JSON", xml: "XML", html: "HTML (CSS-Selektoren)" };
const FIELD_LABELS: Record<string, string> = {
  "episode.title": "Episodentitel",
  "episode.overview": "Episodenbeschreibung",
  "match.season": "Staffelnummer",
  "match.episode": "Episodennummer",
  "match.airDate": "Erstausstrahlung",
};
const MATCH_LABELS: Record<string, string> = { seasonEpisode: "Staffel und Episode", airDate: "Erstausstrahlungsdatum" };
const TRANSFORM_LABELS: Record<string, string> = {
  trim: "Leerzeichen am Rand entfernen",
  collapseWhitespace: "Mehrfache Leerzeichen zusammenfassen",
};
const BODY_LABELS: Record<string, string> = { none: "Kein Body", json: "JSON", form: "Formular", text: "Text" };
const FORBIDDEN_HEADERS = "Authorization, Cookie, Host";

export function emptyDefinition(): DeclDefinition {
  return {
    schemaVersion: 1,
    name: "",
    description: "",
    languages: ["de"],
    request: { method: "GET", url: "", query: [], headers: [], body: { type: "none", content: "" } },
    auth: { type: "none" },
    pagination: { type: "none" },
    parse: { format: "json", records: "$[*]" },
    mapping: [{ field: "episode.title", language: "de", from: "$.name", transform: ["trim"] }],
    match: { by: ["seasonEpisode"] },
    limits: { timeoutSeconds: 20, maxBytes: 2000000, minIntervalSeconds: 1 },
  };
}

// Standardwerte je Paginierungsart. So bleiben nur Schlüssel übrig, die das Schema für die Art erlaubt.
function paginationDefaults(type: string): DeclDefinition["pagination"] {
  switch (type) {
    case "page":
      return { type, param: "page", start: 1, size: 50, maxPages: 5 };
    case "offset":
      return { type, param: "offset", size: 50, maxPages: 5 };
    case "next-url":
      return { type, nextPath: "$.next", maxPages: 5 };
    case "cursor":
      return { type, param: "cursor", nextPath: "$.next", maxPages: 5 };
    case "link-header":
      return { type, maxPages: 5 };
    default:
      return { type: "none" };
  }
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.toLowerCase();
  } catch {
    return "";
  }
}

export default function SourceEditor({ id }: { id: string | null }) {
  const meta = useLoad(() => apiGet<EditorMeta>("/api/v1/source-editor/meta"), []);
  const existing = useLoad(
    () => (id ? apiGet<EditorView>(`/api/v1/sources/${id}/editor`) : Promise.resolve(null)),
    [id],
  );
  if (meta.error) return <ErrorBox error={meta.error} onRetry={meta.reload} />;
  if (existing.error) return <ErrorBox error={existing.error} onRetry={existing.reload} />;
  if (!meta.data || (id && !existing.data)) return <Loading label="Editor wird geladen …" />;
  return (
    <EditorForm key={id ?? "neu"} id={id} initial={existing.data} meta={meta.data} />
  );
}

function EditorForm({ id, initial, meta }: { id: string | null; initial: EditorView | null; meta: EditorMeta }) {
  const [def, setDef] = useState<DeclDefinition>(() => (initial ? initial.definition : emptyDefinition()));
  const [sourceId, setSourceId] = useState<string | null>(id);
  const [enabled, setEnabled] = useState<boolean>(initial?.enabled ?? false);
  const [grants, setGrants] = useState<EditorView["grants"] | null>(initial?.grants ?? null);
  const [secretConfigured, setSecretConfigured] = useState<boolean>(initial?.secretStatus.configured ?? false);
  const [secretDraft, setSecretDraft] = useState("");
  const [notes, setNotes] = useState<string[]>(initial?.warnings ?? []);
  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<Msg | null>(null);
  const [validation, setValidation] = useState<string | null>(null);
  const [probe, setProbe] = useState<ProbeResult | null>(null);
  const [probeMode, setProbeMode] = useState<"test" | "preview">("test");
  const [confirmHost, setConfirmHost] = useState("");
  const [allowExternal, setAllowExternal] = useState(false);
  const [allowPrivate, setAllowPrivate] = useState(false);
  const [grantConfirmed, setGrantConfirmed] = useState(false);

  const host = hostOf(def.request.url);
  const needsSecret = def.auth.type !== "none";
  const update = (patch: Partial<DeclDefinition>) => setDef((current) => ({ ...current, ...patch }));

  const save = async () => {
    setBusy(true);
    setMsg(null);
    try {
      if (!sourceId) {
        const created = await apiWrite<{ item: EditorView }>("POST", "/api/v1/sources", { definition: def });
        navigate(`/quellen/${created.item.id}`);
        return;
      }
      const updated = await apiWrite<{ item: EditorView; warnings: string[]; grantsReset: boolean }>(
        "PUT",
        `/api/v1/sources/${sourceId}/definition`,
        { definition: def },
      );
      setDef(updated.item.definition);
      setEnabled(updated.item.enabled);
      setGrants(updated.item.grants);
      setSecretConfigured(updated.item.secretStatus.configured);
      setNotes(updated.warnings);
      setMsg({
        tone: "ok",
        text: updated.grantsReset
          ? "Entwurf gespeichert. Host oder Anmeldung haben sich geändert: Netzfreigabe zurückgesetzt, Quelle deaktiviert."
          : "Entwurf gespeichert.",
      });
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  const validate = async () => {
    setBusy(true);
    setValidation(null);
    try {
      const result = await apiWrite<{ valid: boolean; message?: string; warnings: string[] }>(
        "POST",
        "/api/v1/source-editor/validate",
        { definition: def },
      );
      setValidation(result.valid ? "Die Definition ist gültig." : `Nicht gültig: ${result.message ?? "Unbekannter Fehler."}`);
      setNotes(result.warnings);
    } catch (cause) {
      setValidation(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  };

  const storeSecret = async () => {
    if (!sourceId || !secretDraft) return;
    setBusy(true);
    setMsg(null);
    try {
      await apiWrite("PUT", `/api/v1/sources/${sourceId}/secret`, { slot: "auth", value: secretDraft });
      setSecretConfigured(true);
      setMsg({ tone: "ok", text: "Zugangsdaten gespeichert. Sie werden nicht wieder angezeigt." });
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setSecretDraft("");
      setBusy(false);
    }
  };

  const removeSecret = async () => {
    if (!sourceId) return;
    setBusy(true);
    setMsg(null);
    try {
      await apiWrite("DELETE", `/api/v1/sources/${sourceId}/secret`);
      setSecretConfigured(false);
      setMsg({ tone: "ok", text: "Zugangsdaten entfernt." });
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  const runProbe = async (mode: "test" | "preview") => {
    setBusy(true);
    setMsg(null);
    setProbe(null);
    try {
      const body = {
        definition: def,
        sourceId: sourceId ?? undefined,
        secret: secretDraft || undefined,
        confirmHost,
        allowExternal,
        allowPrivate,
      };
      setProbe(await apiWrite<ProbeResult>("POST", `/api/v1/source-editor/${mode}`, body));
      setProbeMode(mode);
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setSecretDraft("");
      setBusy(false);
    }
  };

  const grant = async () => {
    if (!sourceId) return;
    setBusy(true);
    setMsg(null);
    try {
      const result = await apiWrite<{ item: EditorView }>("PUT", `/api/v1/sources/${sourceId}/grants`, {
        enabled: true,
        confirm: true,
        grantedHosts: [host],
        allowExternal,
        allowPrivate,
      });
      setEnabled(result.item.enabled);
      setGrants(result.item.grants);
      setGrantConfirmed(false);
      setMsg({ tone: "ok", text: `Quelle aktiviert. Zugriff auf ${host} ist freigegeben.` });
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  const disable = async () => {
    if (!sourceId) return;
    setBusy(true);
    setMsg(null);
    try {
      const result = await apiWrite<{ item: EditorView }>("PUT", `/api/v1/sources/${sourceId}/enabled`, { enabled: false });
      setEnabled(false);
      setGrants(result.item.grants);
      setMsg({ tone: "ok", text: "Quelle deaktiviert. Die Netzfreigabe bleibt gespeichert, bis du sie änderst." });
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  // Kleine Eingabebausteine, alle Beschriftungen sind über label verbunden.
  const field = (label: string, control: ReactNode, hint?: string) => (
    <div className="field">
      <label className="field-label">{label}</label>
      {control}
      {hint && <p className="small">{hint}</p>}
    </div>
  );
  const text = (value: string, onChange: (value: string) => void, extra: InputHTMLAttributes<HTMLInputElement> = {}) => (
    <input className="input" type="text" value={value} onChange={(event) => onChange(event.target.value)} {...extra} />
  );
  const select = (value: string, options: string[], labels: Record<string, string>, onChange: (value: string) => void) => (
    <select className="input" value={value} onChange={(event) => onChange(event.target.value)}>
      {options.map((option) => (
        <option key={option} value={option}>
          {labels[option] ?? option}
        </option>
      ))}
    </select>
  );
  const number = (value: number | undefined, onChange: (value: number) => void, bounds?: [number, number]) => (
    <input
      className="input"
      type="number"
      value={value ?? ""}
      min={bounds?.[0]}
      max={bounds?.[1]}
      onChange={(event) => onChange(Number(event.target.value))}
    />
  );

  const setPair = (
    list: "query" | "headers",
    index: number,
    patch: Partial<{ name: string; value: string }>,
  ) => {
    setDef((current) => ({
      ...current,
      request: {
        ...current.request,
        [list]: current.request[list].map((item, i) => (i === index ? { ...item, ...patch } : item)),
      },
    }));
  };
  const removePair = (list: "query" | "headers", index: number) =>
    setDef((current) => ({
      ...current,
      request: { ...current.request, [list]: current.request[list].filter((_, i) => i !== index) },
    }));
  const addPair = (list: "query" | "headers") =>
    setDef((current) => ({
      ...current,
      request: { ...current.request, [list]: [...current.request[list], { name: "", value: "" }] },
    }));

  const setMapping = (index: number, patch: Partial<MappingEntry>) =>
    update({ mapping: def.mapping.map((entry, i) => (i === index ? { ...entry, ...patch } : entry)) });
  const toggleTransform = (index: number, name: string) => {
    const entry = def.mapping[index];
    const active = entry.transform.some((item) => item === name);
    const next = active
      ? entry.transform.filter((item) => item !== name)
      : [...entry.transform, name];
    setMapping(index, { transform: next });
  };

  const renderStep = () => {
    switch (step) {
      case 0:
        return (
          <>
            {field("Name der Quelle", text(def.name, (name) => update({ name }), { required: true, maxLength: 80 }),
              "Wird in der Quellenliste angezeigt.")}
            {field("Beschreibung", <textarea className="input" value={def.description} maxLength={500}
              onChange={(event) => update({ description: event.target.value })} />)}
            <fieldset className="field">
              <legend className="field-label">Sprachen</legend>
              {meta.languages.map((language) => (
                <label key={language} className="check">
                  <input
                    type="checkbox"
                    checked={def.languages.includes(language)}
                    onChange={(event) =>
                      update({
                        languages: event.target.checked
                          ? [...def.languages, language]
                          : def.languages.filter((item) => item !== language),
                      })
                    }
                  />{" "}
                  {language}
                </label>
              ))}
            </fieldset>
          </>
        );
      case 1: {
        const bodyAllowed = def.request.method === "POST";
        return (
          <>
            {field("HTTP-Methode", select(def.request.method, meta.methods, {}, (method) => {
              update({
                request: {
                  ...def.request,
                  method,
                  body: method === "POST" ? def.request.body : { type: "none", content: "" },
                },
              });
            }))}
            {field(
              "Adresse",
              text(def.request.url, (url) => update({ request: { ...def.request, url } }), { required: true }),
              `Platzhalter sind nur an festen Stellen erlaubt: ${meta.placeholders.join(", ")}. Der Host darf keinen Platzhalter enthalten.`,
            )}
            <fieldset className="field">
              <legend className="field-label">Abfrageparameter</legend>
              {def.request.query.map((pair, index) => (
                <div key={index} className="row-actions">
                  {text(pair.name, (name) => setPair("query", index, { name }), { "aria-label": "Parametername" })}
                  {text(pair.value, (value) => setPair("query", index, { value }), { "aria-label": "Parameterwert" })}
                  <button type="button" className="btn quiet" onClick={() => removePair("query", index)}>
                    Entfernen
                  </button>
                </div>
              ))}
              <button type="button" className="btn quiet" onClick={() => addPair("query")}>
                Parameter hinzufügen
              </button>
            </fieldset>
            <fieldset className="field">
              <legend className="field-label">Zusätzliche Header</legend>
              <p className="small">Diese Header sind nicht erlaubt: {FORBIDDEN_HEADERS}.</p>
              {def.request.headers.map((pair, index) => (
                <div key={index} className="row-actions">
                  {text(pair.name, (name) => setPair("headers", index, { name }), { "aria-label": "Headername" })}
                  {text(pair.value, (value) => setPair("headers", index, { value }), { "aria-label": "Headerwert" })}
                  <button type="button" className="btn quiet" onClick={() => removePair("headers", index)}>
                    Entfernen
                  </button>
                </div>
              ))}
              <button type="button" className="btn quiet" onClick={() => addPair("headers")}>
                Header hinzufügen
              </button>
            </fieldset>
            {bodyAllowed &&
              field(
                "Anfrage-Body",
                <>
                  {select(def.request.body.type, meta.bodyTypes, BODY_LABELS, (type) =>
                    update({ request: { ...def.request, body: { type, content: "" } } }),
                  )}
                  {def.request.body.type !== "none" && (
                    <textarea
                      className="input"
                      value={def.request.body.content}
                      onChange={(event) =>
                        update({ request: { ...def.request, body: { ...def.request.body, content: event.target.value } } })
                      }
                    />
                  )}
                </>,
                "Ein JSON-Body muss gültig sein. Platzhalter stehen dort als Text in Anführungszeichen.",
              )}
          </>
        );
      }
      case 2: {
        const authType = def.auth.type;
        return (
          <>
            {field(
              "Anmeldung",
              select(authType, meta.authTypes, AUTH_LABELS, (type) => {
                const auth = type === "header" ? { type, name: "X-Api-Key" } : type === "query" ? { type, name: "api_key" } : { type };
                update({ auth: type === "basic" ? { type, username: "" } : auth });
              }),
            )}
            {(authType === "header" || authType === "query") &&
              field("Name des Parameters oder Headers",
                text(def.auth.name ?? "", (name) => update({ auth: { ...def.auth, name } }), { required: true }))}
            {authType === "basic" &&
              field("Benutzername", text(def.auth.username ?? "", (username) => update({ auth: { ...def.auth, username } })))}
            {authType === "query" && (
              <Notice tone="warn">
                Der Schlüssel wird in der Adresse übertragen und kann in Protokollen des Dienstes erscheinen. Header oder
                Bearer-Token sind vorzuziehen.
              </Notice>
            )}
            {needsSecret && (
              <div className="field">
                <p className="small">
                  Zugangsdaten: {secretConfigured ? "gespeichert" : "noch nicht gespeichert"}. Der Wert wird nicht angezeigt.
                </p>
                <label className="field-label" htmlFor="secret-input">
                  Neuer Zugangswert
                </label>
                <input
                  id="secret-input"
                  className="input"
                  type="password"
                  autoComplete="off"
                  value={secretDraft}
                  onChange={(event) => setSecretDraft(event.target.value)}
                />
                <div className="row-actions">
                  <button type="button" className="btn" disabled={busy || !sourceId || !secretDraft} onClick={storeSecret}>
                    Zugangsdaten speichern
                  </button>
                  {secretConfigured && (
                    <button type="button" className="btn quiet" disabled={busy || !sourceId} onClick={removeSecret}>
                      Zugangsdaten entfernen
                    </button>
                  )}
                </div>
                {!sourceId && <p className="small">Speichere den Entwurf zuerst; danach lassen sich Zugangsdaten hinterlegen.</p>}
              </div>
            )}
          </>
        );
      }
      case 3: {
        const pag = def.pagination;
        return (
          <>
            {field("Art der Paginierung", select(pag.type, meta.paginationTypes, PAGE_LABELS, (type) =>
              update({ pagination: paginationDefaults(type) })))}
            {(pag.type === "page" || pag.type === "offset" || pag.type === "cursor") &&
              field("Parametername", text(pag.param ?? "", (param) => update({ pagination: { ...pag, param } })))}
            {pag.type === "page" &&
              field("Erste Seite", number(pag.start, (start) => update({ pagination: { ...pag, start } })))}
            {(pag.type === "page" || pag.type === "offset") &&
              field("Datensätze je Seite", number(pag.size, (size) => update({ pagination: { ...pag, size } }),
                [1, meta.maxRecordsPerPage]))}
            {(pag.type === "next-url" || pag.type === "cursor") &&
              field("Pfad zur nächsten Seite (JSON-Pfad)", text(pag.nextPath ?? "", (nextPath) =>
                update({ pagination: { ...pag, nextPath } })), "Nur bei JSON-Antworten.")}
            {pag.type !== "none" &&
              field("Höchstzahl der Seiten", number(pag.maxPages, (maxPages) => update({ pagination: { ...pag, maxPages } }),
                [1, meta.maxPages]))}
          </>
        );
      }
      case 4:
        return (
          <>
            {field("Format der Antwort", select(def.parse.format, meta.parseFormats, FORMAT_LABELS, (format) =>
              update({ parse: { ...def.parse, format } })))}
            {field(
              "Pfad zu den Datensätzen",
              text(def.parse.records, (records) => update({ parse: { ...def.parse, records } })),
              "JSON: JSON-Pfad, XML: XPath-Ausdruck, HTML: CSS-Selektor (Präfix css:).",
            )}
            <fieldset className="field">
              <legend className="field-label">Grenzen</legend>
              {(["timeoutSeconds", "maxBytes", "minIntervalSeconds"] as const).map((key) => (
                <div key={key} className="field">
                  <label className="field-label">{LIMIT_LABELS[key]}</label>
                  {number(def.limits[key], (value) => update({ limits: { ...def.limits, [key]: value } }), meta.limits[key])}
                </div>
              ))}
            </fieldset>
          </>
        );
      case 5:
        return (
          <>
            {def.mapping.map((entry, index) => (
              <fieldset key={index} className="field">
                <legend className="field-label">Zuordnung {index + 1}</legend>
                {select(entry.field, meta.mappingFields, FIELD_LABELS, (fieldName) => setMapping(index, { field: fieldName }))}
                {select(entry.language, meta.languages, {}, (language) => setMapping(index, { language }))}
                {text(entry.from, (from) => setMapping(index, { from }), { "aria-label": "Quelle im Datensatz" })}
                <p className="small">Mehrere Alternativen mit | trennen. Die erste nicht leere Fundstelle gilt.</p>
                {meta.transforms
                  .filter((name) => name in TRANSFORM_LABELS)
                  .map((name) => (
                    <label key={name} className="check">
                      <input
                        type="checkbox"
                        checked={entry.transform.some((item) => item === name)}
                        onChange={() => toggleTransform(index, name)}
                      />{" "}
                      {TRANSFORM_LABELS[name]}
                    </label>
                  ))}
                <button
                  type="button"
                  className="btn quiet"
                  disabled={def.mapping.length <= 1}
                  onClick={() => update({ mapping: def.mapping.filter((_, i) => i !== index) })}
                >
                  Zuordnung entfernen
                </button>
              </fieldset>
            ))}
            <button
              type="button"
              className="btn quiet"
              onClick={() => update({ mapping: [...def.mapping, { field: "episode.title", language: "de", from: "", transform: ["trim"] }] })}
            >
              Zuordnung hinzufügen
            </button>
            <fieldset className="field">
              <legend className="field-label">Zuordnung zu Folgen über</legend>
              {meta.matchBy.filter((name) => name in MATCH_LABELS).map((name) => (
                <label key={name} className="check">
                  <input
                    type="checkbox"
                    checked={def.match.by.includes(name)}
                    onChange={(event) =>
                      update({
                        match: {
                          by: event.target.checked
                            ? [...def.match.by, name]
                            : def.match.by.filter((item) => item !== name),
                        },
                      })
                    }
                  />{" "}
                  {MATCH_LABELS[name]}
                </label>
              ))}
            </fieldset>
          </>
        );
      default:
        return renderTest();
    }
  };

  const renderTest = () => (
    <>
      <div className="row-actions">
        <button type="button" className="btn quiet" disabled={busy} onClick={validate}>
          Definition prüfen
        </button>
      </div>
      {validation && <Notice tone={validation.startsWith("Die Definition ist gültig") ? "ok" : "error"}>{validation}</Notice>}
      {field(
        `Host zur Bestätigung (${host || "noch keine gültige Adresse"})`,
        text(confirmHost, setConfirmHost),
        "Nur wenn du den Host hier eingibst, läuft ein Test oder eine Vorschau.",
      )}
      <fieldset className="field">
        <legend className="field-label">Zieladressen</legend>
        <label className="check">
          <input type="checkbox" checked={allowPrivate} onChange={(event) => setAllowPrivate(event.target.checked)} />{" "}
          Private oder lokale Adressen erlauben (nur für eigene Dienste)
        </label>
        <label className="check">
          <input type="checkbox" checked={allowExternal} onChange={(event) => setAllowExternal(event.target.checked)} />{" "}
          Öffentliche Adressen erlauben
        </label>
      </fieldset>
      {!sourceId && needsSecret && (
        <p className="small">Ohne Speichern gilt der Zugangswert aus Schritt 3 nur für diesen Test.</p>
      )}
      <div className="row-actions">
        <button type="button" className="btn" disabled={busy || !confirmHost} onClick={() => runProbe("test")}>
          Verbindung testen
        </button>
        <button type="button" className="btn" disabled={busy || !confirmHost} onClick={() => runProbe("preview")}>
          Vorschau laden
        </button>
      </div>
      {probe && (
        <section aria-live="polite" className="card">
          {!probe.ok && <Notice tone="error">{probe.message ?? "Der Test ist fehlgeschlagen."}</Notice>}
          {probe.ok && probeMode === "test" && (
            <p>
              HTTP {probe.httpStatus}, {probe.pages} Seite(n), {probe.bytes} Byte, {probe.durationMs} ms. Es wurde nichts gespeichert
              und keine Aktion ausgelöst.
            </p>
          )}
          {probe.ok && probeMode === "preview" && (
            <>
              <p>
                {probe.recordsFound} Datensätze gefunden. Vorschau der ersten {probe.records?.length ?? 0}. Es wurde nichts gespeichert.
              </p>
              <ul>
                {(probe.records ?? []).map((record) => (
                  <li key={record.index}>
                    {Object.entries(record.fields).map(([fieldName, langs]) => (
                      <span key={fieldName} className="block">
                        {FIELD_LABELS[fieldName] ?? fieldName}: {Object.values(langs).join(" / ")}
                      </span>
                    ))}
                  </li>
                ))}
              </ul>
            </>
          )}
          {probe.warnings.length > 0 && <Notice tone="warn">{probe.warnings.join(" ")}</Notice>}
        </section>
      )}
      <section className="card">
        <h2>Freigabe</h2>
        {!sourceId && <p className="small">Speichere den Entwurf zuerst. Eine neue Quelle startet deaktiviert.</p>}
        {sourceId && (
          <>
            <p>
              Status: {enabled ? "aktiv" : "inaktiv"}.{" "}
              {grants && grants.hosts.length > 0 ? `Freigegeben: ${grants.hosts.join(", ")}.` : "Keine Netzfreigabe."}
            </p>
            {!enabled && (
              <>
                <label className="check">
                  <input type="checkbox" checked={grantConfirmed} onChange={(event) => setGrantConfirmed(event.target.checked)} />{" "}
                  Ich bestätige den Zugriff auf {host || "den Host der Adresse"}.
                </label>
                <button type="button" className="btn" disabled={busy || !grantConfirmed || !host} onClick={grant}>
                  Quelle aktivieren
                </button>
              </>
            )}
            {enabled && (
              <button type="button" className="btn quiet" disabled={busy} onClick={disable}>
                Quelle deaktivieren
              </button>
            )}
          </>
        )}
      </section>
    </>
  );

  return (
    <>
      <PageHeader eyebrow="QUELLEN" title={sourceId ? `Quelle bearbeiten: ${def.name || "ohne Namen"}` : "Neue Quelle"} />
      <p className="intro">
        Eigene Quellen bestehen aus einer festen Anfrage und einer Zuordnung von Feldern. Es gibt keine Skripte und keine
        frei formulierten Ausdrücke. Gespeichert wird nur die Definition; Zugangsdaten gehen in den geschützten Speicher.
      </p>
      {msg && <Notice tone={msg.tone === "ok" ? "ok" : "error"}>{msg.text}</Notice>}
      {notes.length > 0 && <Notice tone="warn">{notes.join(" ")}</Notice>}
      <nav aria-label="Schritte des Editors">
        <ol className="steps">
          {STEPS.map((label, index) => (
            <li key={label}>
              <button
                type="button"
                className={index === step ? "btn" : "btn quiet"}
                aria-current={index === step ? "step" : undefined}
                onClick={() => setStep(index)}
              >
                {index + 1}. {label}
              </button>
            </li>
          ))}
        </ol>
      </nav>
      <section className="card" aria-label={STEPS[step]}>
        <h2>{STEPS[step]}</h2>
        {renderStep()}
      </section>
      <div className="row-actions">
        <button type="button" className="btn quiet" disabled={step === 0} onClick={() => setStep(step - 1)}>
          Zurück
        </button>
        <button type="button" className="btn quiet" disabled={step === STEPS.length - 1} onClick={() => setStep(step + 1)}>
          Weiter
        </button>
        <button type="button" className="btn" disabled={busy || !def.name || !def.request.url} onClick={save}>
          Entwurf speichern
        </button>
        <button type="button" className="btn quiet" onClick={() => navigate("/quellen")}>
          Zur Quellenliste
        </button>
      </div>
    </>
  );
}

const LIMIT_LABELS: Record<string, string> = {
  timeoutSeconds: "Zeitlimit in Sekunden",
  maxBytes: "Größenlimit der Antwort in Byte",
  minIntervalSeconds: "Mindestabstand zwischen Anfragen in Sekunden",
};
