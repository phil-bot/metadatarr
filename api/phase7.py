"""Phase 7, JSON-Routen fuer Vorschlaege, Uebernehmen, Bereinigung, CSV-Bericht und Sonarr-Diagnose.

Die Fachlogik bleibt in vorschlaege.py und ticket.py. Dieses Modul uebersetzt nur Anfragen und Antworten.
Die Service-Funktionen liefern (Status, Nutzlast) und sind ohne HTTP testbar. Keine Schreibaktion
richtet sich an Sonarr oder TVDB; die Diagnose liest Sonarr nur per GET.
"""
import re
import urllib.parse

import speicher

ACTIONS = ("toggle", "discard", "reopen")
COUNT_KEYS = {"offen": "offen", "markiert": "markiert", "im Ticket": "imTicket", "verworfen": "verworfen"}


def _db(sql, args=()):
    return speicher.db_exec(sql, args, fetch=True)


def _problem(code, detail):
    return {"type": "about:blank", "title": "Anfrage nicht verarbeitet", "code": code, "detail": detail}


def _season_from_query(query):
    """Gibt (gueltig, Staffel oder None) zurueck. Fehlt der Parameter, gelten alle Staffeln."""
    raw = (query.get("season") or [""])[0]
    if raw == "":
        return True, None
    if not raw.isdigit():
        return False, None
    return True, int(raw)


def _valid_season(value):
    if value is None:
        return False
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _state(row, busy):
    """Anzeigestatus wie in der bisherigen Oberflaeche: verworfen, im Ticket, markiert oder offen."""
    if row["status"] == "verworfen":
        return "verworfen"
    if row["id"] in busy:
        return "im Ticket"
    if row["marked"]:
        return "markiert"
    return "offen"


def _item(row, busy, links, known):
    from vorschlaege import clean_title, is_orphan
    link = row["link"] or ""
    return {
        "id": row["id"],
        "season": row["season"],
        "episode": row["episode"],
        "status": _state(row, busy),
        "marked": bool(row["marked"]),
        "level": row["level"],
        "source": row["source"],
        "channel": row["channel"] or "",
        "titleDe": clean_title(row["title_de"] or ""),
        "titleEn": clean_title(row["title_en"] or ""),
        "description": row["description"] or "",
        "hint": row["hint"] or "",
        "link": link if link.startswith(("http://", "https://")) else "",
        "orphan": bool(is_orphan(row["source"], known)),
        "tickets": [{"id": tid, "language": lang} for tid, lang, _ in links.get(row["id"], [])],
    }


def list_suggestions(series_id, season=None):
    """Vorschlaege einer Serie, optional einer Staffel, mit Zaehlung je Status."""
    from vorschlaege import busy_ids, known_source_ids, ticket_links
    links = ticket_links(series_id)
    busy = busy_ids(links)
    known = known_source_ids()
    if season is None:
        rows = _db("SELECT * FROM suggestion WHERE series_id = ? ORDER BY season, episode, id", (series_id,))
    else:
        rows = _db("SELECT * FROM suggestion WHERE series_id = ? AND season = ? ORDER BY episode, id",
                   (series_id, season))
    items = [_item(row, busy, links, known) for row in rows]
    counts = {"offen": 0, "markiert": 0, "imTicket": 0, "verworfen": 0}
    for item in items:
        counts[COUNT_KEYS[item["status"]]] += 1
    return 200, {"seriesId": series_id, "season": season, "counts": counts, "items": items}


def act_on_suggestion(sug_id, body):
    """Haken setzen oder entfernen (toggle), verwerfen, wieder oeffnen. Antwort enthaelt den neuen Stand."""
    if not isinstance(body, dict) or set(body) != {"action"}:
        return 400, _problem("invalid_request", "Erwartet wird genau {action: toggle | discard | reopen}.")
    action = body["action"]
    if action not in ACTIONS:
        return 400, _problem("invalid_action", "Erwartet wird action = toggle, discard oder reopen.")
    from vorschlaege import SuggestionRefused, busy_ids, known_source_ids, suggestion_action, ticket_links
    before = _db("SELECT * FROM suggestion WHERE id = ?", (sug_id,))
    if not before:
        return 404, _problem("suggestion_not_found", "Vorschlag nicht gefunden.")
    try:
        suggestion_action(sug_id, {"aktion": [action]})
    except SuggestionRefused as exc:
        return 409, _problem("suggestion_refused", str(exc))
    row = _db("SELECT * FROM suggestion WHERE id = ?", (sug_id,))[0]
    links = ticket_links(row["series_id"])
    changed = (before[0]["status"], before[0]["marked"]) != (row["status"], row["marked"])
    return 200, {"changed": changed, "item": _item(row, busy_ids(links), links, known_source_ids())}


def accept_high_for(series_id, body):
    """Setzt je Folge der Staffel den Haken beim Vorschlag mit hoher Sicherheit. Kein Ticket, kein Versand."""
    if not isinstance(body, dict) or set(body) != {"season"}:
        return 400, _problem("invalid_request", "Erwartet wird genau {season: integer}.")
    season = body["season"]
    if not _valid_season(season):
        return 400, _problem("invalid_season", "season muss eine nichtnegative Ganzzahl sein.")
    from vorschlaege import accept_high
    count, skip_mark, skip_busy = accept_high(series_id, season)
    return 200, {"seriesId": series_id, "season": season, "marked": count,
                 "skippedMarked": skip_mark, "skippedBusy": skip_busy, "writesExternal": False}


def cleanup_orphans_for(series_id, body):
    """Entfernt verwaiste Vorschlaege gelöschter Quellen. Nur mit confirm=true; Tickets und Verweise bleiben."""
    if not isinstance(body, dict) or set(body) != {"confirm"}:
        return 400, _problem("invalid_request", "Erwartet wird genau {confirm: true}.")
    if body["confirm"] is not True:
        return 400, _problem("confirmation_required", "Bereinigung braucht confirm=true; es wurde nichts entfernt.")
    from vorschlaege import cleanup_orphans
    result = cleanup_orphans(series_id)
    return 200, {"seriesId": series_id,
                 "found": result.get("gefunden", 0),
                 "deleted": result.get("geloescht", 0),
                 "keptInTicket": result.get("im_ticket", 0),
                 "keptEdited": result.get("bearbeitet", 0),
                 "keptReferenced": result.get("verweis", 0)}


def find_series(series_id):
    """Liest den Sonarr-Bestand per GET und sucht die Serie. Keine Schreibaktion."""
    from sonarr import get_data
    data = get_data()
    return next((item for item in data.get("series", []) if item.get("id") == series_id), None)


def season_report(series_id, season, lookup=find_series):
    """CSV-Bericht einer Staffel. Erfolg: (200, Text mit BOM). Fehler: (Status, Problem-Objekt)."""
    if not _valid_season(season):
        return 400, _problem("invalid_season", "Staffel muss eine nichtnegative Ganzzahl sein.")
    try:
        series = lookup(series_id)
    except Exception:
        return 502, _problem("sonarr_unavailable", "Sonarr nicht erreichbar; kein Bericht erstellt.")
    if series is None:
        return 404, _problem("series_not_found", "Serie nicht im Sonarr-Bestand gefunden.")
    from ticket import report_csv
    from vorschlaege import suggestion_map
    # BOM vorn, damit Excel die Umlaute richtig liest
    return 200, "\ufeff" + report_csv(series, season, suggestion_map(series_id))


def sonarr_check(lookup=None):
    """Diagnose: prueft per GET, ob der Sonarr-Bestand geladen werden kann. Meldet nie Zugangsdaten oder Fehlertexte."""
    from config import SONARR_API_KEY, SONARR_URL
    if not SONARR_URL or not SONARR_API_KEY:
        return 200, {"check": "sonarr", "ok": False, "message": "Sonarr ist nicht konfiguriert."}
    try:
        if lookup is None:
            from sonarr import get_data
            lookup = lambda: get_data(force=True)  # noqa: E731
        data = lookup()
    except Exception:
        return 200, {"check": "sonarr", "ok": False, "message": "Verbindung zu Sonarr fehlgeschlagen."}
    return 200, {"check": "sonarr", "ok": True, "message": "Verbindung zu Sonarr erfolgreich getestet.",
                 "seriesTotal": data.get("seriesTotal", 0)}


def dispatch_phase7(handler, method, path, body=None):
    """Routet die Phase-7-Pfade. Gibt True zurueck, wenn der Pfad hier bearbeitet wurde."""
    from api.phase3 import _error, _reply
    if method == "GET":
        match = re.fullmatch(r"/api/v1/series/(\d+)/suggestions", path)
        if match:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query)
            ok, season = _season_from_query(query)
            if not ok:
                _error(handler, 400, "invalid_season", "season muss eine nichtnegative Ganzzahl sein.")
                return True
            status, payload = list_suggestions(int(match.group(1)), season)
            _reply(handler, status, payload)
            return True
        match = re.fullmatch(r"/api/v1/series/(\d+)/seasons/(\d+)/report\.csv", path)
        if match:
            season = int(match.group(2))
            status, payload = season_report(int(match.group(1)), season)
            if isinstance(payload, str):
                handler._send(status, payload, "text/csv; charset=utf-8", {
                    "X-Content-Type-Options": "nosniff",
                    "Content-Disposition": f"attachment; filename=\"metadatarr-s{season:02d}-vorschlaege.csv\"",
                })
            else:
                _reply(handler, status, payload)
            return True
        return False
    if method == "POST":
        match = re.fullmatch(r"/api/v1/suggestions/(\d+)/state", path)
        if match:
            status, payload = act_on_suggestion(int(match.group(1)), body)
            _reply(handler, status, payload)
            return True
        match = re.fullmatch(r"/api/v1/series/(\d+)/accept-high", path)
        if match:
            status, payload = accept_high_for(int(match.group(1)), body)
            _reply(handler, status, payload)
            return True
        match = re.fullmatch(r"/api/v1/series/(\d+)/orphans/cleanup", path)
        if match:
            status, payload = cleanup_orphans_for(int(match.group(1)), body)
            _reply(handler, status, payload)
            return True
        if path == "/api/v1/diagnostics/sonarr":
            status, payload = sonarr_check()
            _reply(handler, status, payload)
            return True
    return False
