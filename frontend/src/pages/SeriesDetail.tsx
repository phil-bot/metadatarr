import { useEffect, useMemo, useState, type FormEvent } from "react";
import { apiGet, apiWrite, errorMessage } from "../lib/api";
import { airState, deDate, episodeCode, langLabel, parseLanguages, describeCount } from "../lib/format";
import { episodeState, seasonGapCount, seriesGapCount, useInventory } from "../lib/inventory";
import { navigate } from "../lib/router";
import type { Msg, Season, SearchResult } from "../lib/types";
import { Chip, Empty, ErrorBox, Link, Loading, Notice, PageHeader, Poster, StatusChip } from "../components/ui";

export default function SeriesDetail({ id }: { id: number }) {
  const inv = useInventory();
  const series = useMemo(() => inv.data?.series.find((item) => item.id === id) ?? null, [inv.data, id]);
  const [picked, setPicked] = useState<number | null>(null);

  if (inv.loading && !inv.data) return <Loading label="Serie wird geladen …" />;
  if (inv.error) return <ErrorBox error={inv.error} onRetry={inv.reload} />;
  if (!series) {
    return (
      <>
        <PageHeader title="Serie nicht gefunden" />
        <Notice tone="warn">Serie {id} ist nicht im Sonarr-Bestand.</Notice>
        <p>
          <Link to="/serien" className="btn quiet">
            Zur Serienliste
          </Link>
        </p>
      </>
    );
  }

  const targets = series.targetLanguages;
  const seasons = series.seasons;
  const season: Season | null = seasons.find((item) => item.seasonNumber === picked) ?? seasons[0] ?? null;

  return (
    <>
      <nav className="crumbs" aria-label="Pfad">
        <Link to="/serien">Serien</Link> / <span>{series.title}</span>
      </nav>
      <div className="series-head">
        <Poster seriesId={series.id} title={series.title} large />
        <div>
          <PageHeader eyebrow={`SERIE · SONARR-ID ${series.id}`} title={series.title} />
          <p className="meta">
            {series.year ?? "–"} · {series.network || "Sender unbekannt"} · {series.episodeCount} Folgen · Originalsprache{" "}
            {series.originalLanguage || "unbekannt"}
          </p>
          <p className="meta">
            TVDB-ID {series.tvdbId ?? "–"} · Status {series.status || "–"} · Lücken gesamt {seriesGapCount(series)}
          </p>
          <p className="meta">
            Zielsprachen: {targets.map(langLabel).join(", ") || "keine"}
            {series.targetLanguagesOverride ? " (Serienausnahme)" : " (global)"}
          </p>
        </div>
      </div>

      <section className="panel">
        <h2>Serientitel und -beschreibung</h2>
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Sprache</th>
              <th scope="col">Titel</th>
              <th scope="col">Beschreibung</th>
            </tr>
          </thead>
          <tbody>
            {targets.map((lang) => (
              <tr key={lang}>
                <td data-label="Sprache">{langLabel(lang)}</td>
                <td data-label="Titel">
                  <StatusChip state={series.fieldStatus["series.title"]?.[lang]} />
                </td>
                <td data-label="Beschreibung">
                  <StatusChip state={series.fieldStatus["series.overview"]?.[lang]} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>Staffeln und Folgen</h2>
        <div className="season-tabs" role="group" aria-label="Staffel wählen">
          {seasons.map((item) => (
            <button
              key={item.seasonNumber}
              type="button"
              className="btn quiet"
              aria-pressed={season?.seasonNumber === item.seasonNumber}
              onClick={() => setPicked(item.seasonNumber)}
            >
              {item.seasonNumber === 0 ? "Specials" : `Staffel ${item.seasonNumber}`}{" "}
              <span className="mut">· {seasonGapCount(item, targets)}</span>
            </button>
          ))}
        </div>
        {season && <EpisodeTable season={season} targets={targets} />}
      </section>

      <section className="panel">
        <h2>Ticket-Vorlagen</h2>
        <p className="small">
          Erstellt eine lokale Vorlage für die gewählte Staffel. Eingereicht wird nur nach deiner Bestätigung unter „TVDB-Aktionen“.
        </p>
        <TicketCreate seriesId={series.id} season={season?.seasonNumber ?? null} />
      </section>

      <section className="panel">
        <h2>Quellen abfragen</h2>
        <SourceSearch seriesId={series.id} seasons={seasons.map((item) => item.seasonNumber)} />
      </section>

      <section className="panel">
        <h2>Zielsprachen dieser Serie</h2>
        <TargetForm seriesId={series.id} current={targets} onSaved={inv.reload} />
      </section>

      <section className="panel">
        <h2>Vorschläge</h2>
        <SuggestionPanel
          seriesId={series.id}
          seasons={seasons.map((item) => item.seasonNumber)}
          initialSeason={season?.seasonNumber ?? null}
        />
      </section>
    </>
  );
}

function EpisodeTable({ season, targets }: { season: Season; targets: string[] }) {
  if (season.episodes.length === 0) return <Empty>Keine Folgen in dieser Staffel.</Empty>;
  return (
    <div className="table-wrap">
      <table className="table episodes">
        <thead>
          <tr>
            <th scope="col">Folge</th>
            <th scope="col">Sendung</th>
            {targets.map((lang) => (
              <th scope="col" key={lang}>
                Titel {langLabel(lang)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {season.episodes.map((episode) => {
            const air = airState(episode.airDate);
            return (
              <tr key={`${episode.season}-${episode.episode}`}>
                <td data-label="Folge">
                  <span className="code">{episodeCode(episode.season, episode.episode)}</span>
                  {episode.hasFile && <span className="small mut"> · Datei</span>}
                </td>
                <td data-label="Sendung">
                  <Chip tone={air === "angekündigt" ? "busy" : ""}>{air}</Chip>{" "}
                  <span className="small">{deDate(episode.airDate)}</span>
                </td>
                {targets.map((lang) => (
                  <td key={lang} data-label={`Titel ${langLabel(lang)}`}>
                    <div className="cell-value">{episode.title?.trim() ? episode.title : <span className="mut">(leer)</span>}</div>
                    <StatusChip state={episodeState(episode, "episode.title", lang)} />{" "}
                    <StatusChip state={episodeState(episode, "episode.overview", lang)} prefix="Beschreibung" />
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function TicketCreate({ seriesId, season }: { seriesId: number; season: number | null }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const create = async (lang: "de" | "en") => {
    if (season === null) return;
    setBusy(true);
    setError(null);
    try {
      const payload = await apiWrite<{ item: { id: number } }>("POST", "/api/v1/tickets", { seriesId, season, lang });
      navigate(`/tickets/${payload.item.id}`);
    } catch (cause) {
      setError(errorMessage(cause));
      setBusy(false);
    }
  };

  return (
    <>
      <div className="row-actions">
        <button type="button" className="btn" disabled={busy || season === null} onClick={() => create("de")}>
          Vorlage Deutsch
        </button>
        <button type="button" className="btn" disabled={busy || season === null} onClick={() => create("en")}>
          Vorlage Englisch
        </button>
      </div>
      {error && <Notice tone="error">{error}</Notice>}
    </>
  );
}

function SourceSearch({ seriesId, seasons }: { seriesId: number; seasons: number[] }) {
  const [season, setSeason] = useState("alle");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<SearchResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const body: { season?: number } = season === "alle" ? {} : { season: Number(season) };
      setResult(await apiWrite<SearchResult>("POST", `/api/v1/series/${seriesId}/search`, body));
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <p className="small">Fragt die aktiven Quellen nur auf deinen Knopfdruck ab. Gefundene Vorschläge werden lokal gespeichert; an Quellen oder TVDB wird nichts geschrieben.</p>
      <div className="row-actions">
        <label className="field">
          <span>Umfang</span>
          <select value={season} onChange={(event) => setSeason(event.target.value)}>
            <option value="alle">Alle Staffeln</option>
            {seasons.map((number) => (
              <option key={number} value={String(number)}>
                {number === 0 ? "Specials" : `Staffel ${number}`}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="btn" onClick={run} disabled={busy}>
          {busy ? "Abfrage läuft …" : "Quellen abfragen"}
        </button>
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {result && (
        <div className="notice info">
          {result.sources ? (
            <ul className="plain-list">
              {result.sources.map((source) => (
                <li key={source.id}>
                  <strong>{source.id}</strong>: {describeCount(source.count)}
                  {source.note ? ` (${source.note})` : ""}
                </li>
              ))}
            </ul>
          ) : (
            <p>
              Ergebnis: {describeCount(result.count)}
              {result.note ? ` (${result.note})` : ""}
            </p>
          )}
        </div>
      )}
    </>
  );
}

function TargetForm({ seriesId, current, onSaved }: { seriesId: number; current: string[]; onSaved: () => void }) {
  const [text, setText] = useState(current.join(", "));
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<Msg | null>(null);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    const languages = parseLanguages(text);
    if (languages.length === 0) {
      setMsg({ tone: "error", text: "Mindestens eine Sprache angeben oder auf globale Einstellung zurücksetzen." });
      return;
    }
    await send(languages);
  };

  const send = async (languages: string[] | null) => {
    setBusy(true);
    setMsg(null);
    try {
      await apiWrite("PUT", `/api/v1/series/${seriesId}/target-languages`, { languages });
      setMsg({ tone: "ok", text: languages ? "Zielsprachen gespeichert." : "Auf globale Zielsprachen zurückgesetzt." });
      if (languages === null) setText("");
      onSaved();
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={save} className="stack">
      <label className="field">
        <span>Sprachcodes, durch Komma getrennt (z. B. de, en-US)</span>
        <input value={text} onChange={(event) => setText(event.target.value)} />
      </label>
      <div className="row-actions">
        <button type="submit" className="btn" disabled={busy}>
          Speichern
        </button>
        <button type="button" className="btn quiet" disabled={busy} onClick={() => send(null)}>
          Auf global zurücksetzen
        </button>
      </div>
      {msg && <Notice tone={msg.tone === "ok" ? "ok" : "error"}>{msg.text}</Notice>}
    </form>
  );
}

type SuggestionState = "offen" | "markiert" | "imTicket" | "verworfen";

type Suggestion = {
  id: number;
  season: number;
  episode: number;
  status: SuggestionState;
  marked: boolean;
  level: string;
  source: string;
  channel: string;
  titleDe: string;
  titleEn: string;
  description: string;
  hint: string;
  link: string;
  orphan: boolean;
  tickets: { id: number; language: string }[];
};

type SuggestionList = {
  counts: Record<SuggestionState, number>;
  items: Suggestion[];
};

const STATE_LABEL: Record<SuggestionState, string> = {
  offen: "offen",
  markiert: "markiert",
  imTicket: "im Ticket",
  verworfen: "verworfen",
};

function suggestionQuery(season: string): string {
  return season === "alle" ? "" : `?season=${encodeURIComponent(season)}`;
}

function SuggestionPanel({
  seriesId,
  seasons,
  initialSeason,
}: {
  seriesId: number;
  seasons: number[];
  initialSeason: number | null;
}) {
  const [season, setSeason] = useState<string>(initialSeason === null ? "alle" : String(initialSeason));
  const [list, setList] = useState<SuggestionList | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [msg, setMsg] = useState<Msg | null>(null);
  const [confirmCleanup, setConfirmCleanup] = useState(false);
  const [diag, setDiag] = useState<Msg | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    apiGet<SuggestionList>(`/api/v1/series/${seriesId}/suggestions${suggestionQuery(season)}`)
      .then((data) => {
        if (active) setList(data);
      })
      .catch((cause: unknown) => {
        if (active) setError(errorMessage(cause));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [seriesId, season]);

  const refresh = async () => {
    try {
      setList(await apiGet<SuggestionList>(`/api/v1/series/${seriesId}/suggestions${suggestionQuery(season)}`));
    } catch (cause) {
      setError(errorMessage(cause));
    }
  };

  const act = async (item: Suggestion, action: "toggle" | "discard" | "reopen") => {
    setBusyId(item.id);
    setMsg(null);
    try {
      await apiWrite("POST", `/api/v1/suggestions/${item.id}/state`, { action });
      await refresh();
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusyId(null);
    }
  };

  // Der Server verlangt eine Staffel; ohne Auswahl bleibt der Knopf deaktiviert.
  const acceptHigh = async () => {
    if (season === "alle") return;
    setBusy(true);
    setMsg(null);
    try {
      const result = await apiWrite<{ marked: number; writesExternal: boolean }>(
        "POST",
        `/api/v1/series/${seriesId}/accept-high`,
        { season: Number(season) },
      );
      const note = result.writesExternal ? "" : " Nichts wurde an Quellen oder TVDB geschrieben.";
      setMsg({ tone: "ok", text: `${result.marked} hohe Vorschläge markiert.${note}` });
      await refresh();
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  // Bereinigung wirkt auf die ganze Serie, nicht nur auf die gewählte Staffel.
  const cleanup = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const result = await apiWrite<{ deleted: number }>("POST", `/api/v1/series/${seriesId}/orphans/cleanup`, {
        confirm: true,
      });
      setMsg({ tone: "ok", text: `${result.deleted} verwaiste Vorschläge entfernt.` });
      setConfirmCleanup(false);
      await refresh();
    } catch (cause) {
      setMsg({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  const diagnose = async () => {
    setBusy(true);
    setDiag(null);
    try {
      const result = await apiWrite<{ ok: boolean; message: string; seriesTotal?: number }>(
        "POST",
        "/api/v1/diagnostics/sonarr",
        {},
      );
      const extra = result.ok && result.seriesTotal !== undefined ? ` Serien in Sonarr: ${result.seriesTotal}.` : "";
      setDiag({ tone: result.ok ? "ok" : "error", text: `${result.message}${extra}` });
    } catch (cause) {
      setDiag({ tone: "error", text: errorMessage(cause) });
    } finally {
      setBusy(false);
    }
  };

  const counts = list?.counts;

  return (
    <>
      <div className="row-actions">
        <label className="field">
          <span>Staffel</span>
          <select value={season} onChange={(event) => setSeason(event.target.value)}>
            <option value="alle">Alle Staffeln</option>
            {seasons.map((number) => (
              <option key={number} value={String(number)}>
                {number === 0 ? "Specials" : `Staffel ${number}`}
              </option>
            ))}
          </select>
        </label>
      </div>

      {error && <Notice tone="error">{error}</Notice>}
      {msg && <Notice tone={msg.tone === "ok" ? "ok" : "error"}>{msg.text}</Notice>}
      {loading && !list && <Loading label="Vorschläge werden geladen …" />}

      {list && counts && (
        <>
          <p className="small">
            offen {counts.offen} · markiert {counts.markiert} · im Ticket {counts.imTicket} · verworfen {counts.verworfen}
          </p>

          <div className="row-actions">
            <button type="button" className="btn" disabled={busy || season === "alle"} onClick={acceptHigh}>
              Alle hohen markieren
            </button>
            {season === "alle" && <span className="small mut">Für „Alle hohen markieren“ zuerst eine Staffel wählen.</span>}
            {season !== "alle" && (
              <a className="btn quiet" href={`/api/v1/series/${seriesId}/seasons/${season}/report.csv`} download>
                CSV exportieren
              </a>
            )}
          </div>

          {list.items.length === 0 ? (
            <Empty>Keine Vorschläge für diese Auswahl.</Empty>
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th scope="col">Folge</th>
                    <th scope="col">Vorschlag</th>
                    <th scope="col">Quelle</th>
                    <th scope="col">Status</th>
                    <th scope="col">Aktion</th>
                  </tr>
                </thead>
                <tbody>
                  {list.items.map((item) => {
                    const code = episodeCode(item.season, item.episode);
                    const rowBusy = busy || busyId === item.id;
                    const locked = item.status === "imTicket";
                    return (
                      <tr key={item.id}>
                        <td data-label="Folge">
                          <span className="code">{code}</span>
                        </td>
                        <td data-label="Vorschlag">
                          <div className="cell-value">{item.titleDe || <span className="mut">(ohne deutschen Titel)</span>}</div>
                          {item.titleEn && <div className="small">{item.titleEn}</div>}
                          {item.description && <div className="small">{item.description}</div>}
                          {item.hint && <div className="small mut">{item.hint}</div>}
                        </td>
                        <td data-label="Quelle">
                          <div>
                            {item.source}
                            {item.channel ? ` · ${item.channel}` : ""}
                          </div>
                          <div className="small">Stufe {item.level}</div>
                          {item.orphan && <div className="small">Quelle nicht mehr vorhanden</div>}
                          {item.link && (
                            <a href={item.link} target="_blank" rel="noreferrer noopener" className="small">
                              Quelle öffnen
                            </a>
                          )}
                        </td>
                        <td data-label="Status">
                          <Chip tone={item.status === "markiert" ? "busy" : ""}>{STATE_LABEL[item.status]}</Chip>
                          {item.tickets.length > 0 && (
                            <div className="small">Ticket {item.tickets.map((ticket) => `#${ticket.id}`).join(", ")}</div>
                          )}
                        </td>
                        <td data-label="Aktion">
                          <div className="row-actions">
                            {item.status === "verworfen" ? (
                              <button
                                type="button"
                                className="btn quiet"
                                disabled={rowBusy}
                                aria-label={`${code} wieder öffnen`}
                                onClick={() => act(item, "reopen")}
                              >
                                Wieder öffnen
                              </button>
                            ) : (
                              <>
                                {!item.orphan && (
                                  <button
                                    type="button"
                                    className="btn quiet"
                                    disabled={rowBusy || locked}
                                    aria-label={`${code} Haken ${item.marked ? "entfernen" : "setzen"}`}
                                    onClick={() => act(item, "toggle")}
                                  >
                                    {item.marked ? "Haken entfernen" : "Haken setzen"}
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="btn quiet"
                                  disabled={rowBusy || locked}
                                  aria-label={`${code} verwerfen`}
                                  onClick={() => act(item, "discard")}
                                >
                                  Verwerfen
                                </button>
                              </>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          <div className="stack">
            <h3>Verwaiste Vorschläge bereinigen</h3>
            <p className="small">
              Entfernt Vorschläge, deren Quelle nicht mehr existiert und die nicht geschützt sind. Die Bereinigung gilt für die ganze Serie, nicht nur für die gewählte Staffel.
            </p>
            <label>
              <input type="checkbox" checked={confirmCleanup} onChange={(event) => setConfirmCleanup(event.target.checked)} />{" "}
              Ich bestätige das Entfernen verwaister Vorschläge dieser Serie
            </label>
            <div className="row-actions">
              <button type="button" className="btn" disabled={busy || !confirmCleanup} onClick={cleanup}>
                Verwaiste Vorschläge bereinigen
              </button>
            </div>
          </div>
        </>
      )}

      <div className="stack">
        <h3>Sonarr-Verbindung prüfen</h3>
        <p className="small">Liest nur den Bestand aus Sonarr (GET). Es wird nichts geschrieben.</p>
        <div className="row-actions">
          <button type="button" className="btn quiet" disabled={busy} onClick={diagnose}>
            Verbindung prüfen
          </button>
        </div>
        {diag && <Notice tone={diag.tone === "ok" ? "ok" : "error"}>{diag.text}</Notice>}
      </div>
    </>
  );
}

