"""TVDB-Übersetzung, manuell unterstützt (Plan G.4, Phase 6).

Lokale Vorbereitung: zeigt je Ticket Sprache, Serie, Staffel, Folge, Titel und Beschreibung zum Kopieren,
verlinkt die Serienseite und protokolliert die manuelle Erledigung nach Bestätigung. Es wird nichts an
TVDB gesendet. Eine Automatisierung der TVDB-Weboberfläche ist nicht vorgesehen (Plan G.4, TVDB-Bedingungen §5).
"""
from plugins.registry import ACTIONS, ActionPlugin, register_action, ActionContext

ACTION_ID = "tvdb-translation"
LANGUAGE_LABELS = {"de": "Deutsch", "en": "Englisch"}
SERIES_PAGE = "https://thetvdb.com/?tab=series&id={tvdb_id}"


def _row(value):
    return dict(value) if value is not None else {}


class TVDBTranslationAction(ActionPlugin):
    key = ACTION_ID
    label = "TVDB-Übersetzung (manuell)"
    effects = ("local-record-only",)
    needs_secrets = ()

    def preview(self, ctx, request):
        """Erzeugt den Kopiertext aus lokalen Daten. Keine HTTP-Anfrage, keine Schreibwirkung."""
        ticket_id = int(request["ticketId"])
        rows = ctx.reader("SELECT * FROM ticket WHERE id=?", (ticket_id,))
        if not rows:
            raise ValueError("Ticket nicht gefunden.")
        ticket = _row(rows[0])
        language = ticket.get("lang")
        if language not in LANGUAGE_LABELS:
            raise ValueError("Ticketsprache wird nicht unterstützt.")
        items = []
        for item in ctx.reader("SELECT * FROM ticket_item WHERE ticket_id=? ORDER BY season, episode", (ticket_id,)):
            item = _row(item)
            found = ctx.reader("SELECT * FROM suggestion WHERE id=?", (item["suggestion_id"],))
            suggestion = _row(found[0]) if found else {}
            title = suggestion.get("title_de" if language == "de" else "title_en") or ""
            items.append({"season": item["season"], "episode": item["episode"], "title": title,
                          "description": suggestion.get("description") or ""})
        tvdb_id = ticket.get("tvdb_id")
        link = SERIES_PAGE.format(tvdb_id=int(tvdb_id)) if tvdb_id else ""
        return {
            "ticketId": ticket_id,
            "language": language,
            "languageLabel": LANGUAGE_LABELS[language],
            "seriesTitle": ticket.get("series_title") or "",
            "tvdbSeriesId": int(tvdb_id) if tvdb_id else None,
            "link": link,
            "items": items,
            "copyText": _copy_text(LANGUAGE_LABELS[language], ticket.get("series_title") or "", link, items),
            "sentToTvdb": False,
        }

    def execute(self, ctx, preview, confirmation):
        """Nur lokale Protokollierung der bestätigten manuellen Erledigung."""
        if confirmation is not True:
            raise ValueError("Ausdrückliche Bestätigung fehlt.")
        return {"externalId": "", "summary": {"ticketId": preview["ticketId"], "items": len(preview["items"]),
                                              "manual": True}}


def _copy_text(language_label, series_title, link, items):
    lines = [f"Sprache: {language_label}", f"Serie: {series_title}", f"Serienseite: {link or 'keine TVDB-Serien-ID'}"]
    for item in items:
        lines.append("")
        lines.append(f"Staffel {item['season']}, Folge {item['episode']}")
        lines.append(f"Titel: {item['title'] or '(leer)'}")
        lines.append(f"Beschreibung: {item['description'] or '(leer)'}")
    return "\n".join(lines)


def sync_registration(enabled):
    """Nur registriert, wenn die Aktion aktiviert ist (Plan E.1 / Phase-6-Auftrag: ohne Aktivierung aus)."""
    if enabled:
        if ACTIONS.get(ACTION_ID) is None:
            register_action(TVDBTranslationAction)
    elif ACTIONS.get(ACTION_ID) is not None:
        ACTIONS.unregister(ACTION_ID)


def action_context(reader):
    return ActionContext(http=None, reader=reader, writer=None, secrets=None)
