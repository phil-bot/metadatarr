"""Phase-6 JSON-Routen: TVDB-Lesequelle (ein/aus, Schlüsselstatus) und manuelle TVDB-Übersetzung.

Die Aktion folgt dem Muster von G.2: Vorschau ohne Wirkung, Bestätigung, Idempotenzschlüssel, Zustand
executing vor der Wirkung. Hängt ein Lauf im Zustand executing, wird er auf unknown gesetzt und nie wiederholt.
"""
import json
import re
import secrets
import sqlite3
import time

import speicher
from api.phase3 import _canonical_hash, _error, _reply
from core.migrations import DB_LOCK
from net.redaction import REDACTOR
from plugins.registry import SOURCES

TVDB_LABEL = "TVDB (lesend, API v4)"
ACTION_ID = "tvdb-translation"
PREVIEW_TTL_SECONDS = 900
RECOVERY_AFTER_SECONDS = 120


def _db(sql, args=()):
    return speicher.db_exec(sql, args, fetch=True)


def ensure_rows():
    """Legt die Zeilen für die Phase-6-Plugins an, falls sie fehlen (idempotent, ohne Schemaänderung)."""
    now = time.time()
    with DB_LOCK:
        con = sqlite3.connect(speicher.DB_PATH, timeout=10)
        try:
            with con:
                con.execute("INSERT OR IGNORE INTO source_config(id,plugin_key,kind,name,languages_json,enabled,"
                            "include_in_nightly,granted_hosts_json,created_at,updated_at) "
                            "VALUES('tvdb','tvdb','builtin',?,'[\"de\",\"en\"]',0,0,'[\"api4.thetvdb.com\"]',?,?)",
                            (TVDB_LABEL, now, now))
                con.execute("INSERT OR IGNORE INTO action_config(plugin_key,enabled,settings_json,created_at,updated_at) "
                            "VALUES(?,0,'{}',?,?)", (ACTION_ID, now, now))
        finally:
            con.close()


def _source_enabled():
    rows = _db("SELECT enabled FROM source_config WHERE id='tvdb'")
    return bool(rows and rows[0]["enabled"])


def _action_enabled():
    rows = _db("SELECT enabled FROM action_config WHERE plugin_key=?", (ACTION_ID,))
    return bool(rows and rows[0]["enabled"])


def _key_configured():
    from plugins.sources import ScopedSourceSecrets
    return ScopedSourceSecrets("tvdb").configured("api_key")


def sync_registrations():
    """Registry an Schalter und Schlüssel anpassen. Ohne Aktivierung bleibt jedes Plugin aus."""
    from plugins.tvdb_read import sync_registration as sync_source
    from plugins.tvdb_translation import sync_registration as sync_action
    sync_source(_source_enabled(), _key_configured())
    sync_action(_action_enabled())


def tvdb_settings():
    enabled = _source_enabled()
    key_ok = _key_configured()
    return {"id": "tvdb", "name": TVDB_LABEL, "enabled": enabled, "active": enabled and key_ok,
            "keyStatus": "konfiguriert" if key_ok else "fehlt", "registered": SOURCES.get("tvdb") is not None,
            "hosts": ["api4.thetvdb.com"], "languages": ["de", "en"], "nightly": False,
            "nightlyNote": "Kein Nachtlauf für die TVDB-Lesequelle in Phase 6 (Entscheidung, siehe Änderungslog).",
            "writesExternal": False}


def _action_settings():
    return {"id": ACTION_ID, "enabled": _action_enabled(), "registered": _is_action_registered(),
            "requiresPreview": True, "requiresConfirmation": True, "idempotencyProtected": True,
            "sendsToTvdb": False}


def _is_action_registered():
    from plugins.registry import ACTIONS
    return ACTIONS.get(ACTION_ID) is not None


def _audit(action, object_kind, object_id, before, after):
    def safe(value):
        return json.dumps(REDACTOR.redact_value(value), ensure_ascii=False, sort_keys=True)
    with DB_LOCK:
        con = sqlite3.connect(speicher.DB_PATH, timeout=10)
        try:
            with con:
                con.execute("INSERT INTO audit_event(occurred_at,action,object_kind,object_id,before_json,after_json,request_id) "
                            "VALUES(?,?,?,?,?,?,?)",
                            (time.time(), action, object_kind, str(object_id), safe(before), safe(after), secrets.token_hex(8)))
        finally:
            con.close()


def _set_enabled(handler, target, body):
    if not isinstance(body, dict) or set(body) != {"enabled"} or not isinstance(body["enabled"], bool):
        return _error(handler, 400, "invalid_request", "Erwartet wird genau {enabled: boolean}.")
    before = _source_enabled() if target == "tvdb" else _action_enabled()
    now = time.time()
    with DB_LOCK:
        con = sqlite3.connect(speicher.DB_PATH, timeout=10)
        try:
            with con:
                if target == "tvdb":
                    con.execute("UPDATE source_config SET enabled=?,updated_at=? WHERE id='tvdb'", (int(body["enabled"]), now))
                else:
                    con.execute("UPDATE action_config SET enabled=?,updated_at=? WHERE plugin_key=?",
                                (int(body["enabled"]), now, ACTION_ID))
        finally:
            con.close()
    sync_registrations()
    if before != body["enabled"]:
        if target == "tvdb":
            _audit("tvdb-read.enabled", "source", "tvdb", {"enabled": before}, {"enabled": body["enabled"]})
        else:
            _audit("action.tvdb-translation.enabled", "action", ACTION_ID, {"enabled": before}, {"enabled": body["enabled"]})
    return _reply(handler, 200, tvdb_settings() if target == "tvdb" else _action_settings())


def _con_reader(con):
    def read(sql, args=()):
        return [dict(row) for row in con.execute(sql, args).fetchall()]
    return read


def _build_preview(reader, ticket_id):
    from plugins.tvdb_translation import TVDBTranslationAction, action_context
    return TVDBTranslationAction().preview(action_context(reader), {"ticketId": ticket_id})


def _translation_preview(handler, body):
    if not _action_enabled():
        return _error(handler, 403, "action_disabled", "Die TVDB-Übersetzungsaktion ist deaktiviert.")
    if not isinstance(body, dict) or set(body) != {"ticketId"} or not isinstance(body["ticketId"], int) \
            or isinstance(body["ticketId"], bool):
        return _error(handler, 400, "invalid_request", "Erwartet wird genau {ticketId: integer}.")
    try:
        preview = _build_preview(_db, body["ticketId"])
    except ValueError as exc:
        return _error(handler, 409, "preview_rejected", str(exc))
    preview_hash = _canonical_hash(preview)
    preview_id = secrets.token_urlsafe(24)
    now = time.time()
    with DB_LOCK:
        con = sqlite3.connect(speicher.DB_PATH, timeout=10)
        try:
            with con:
                con.execute("INSERT INTO action_preview(id,plugin_key,entity_kind,entity_id,preview_hash,snapshot_json,"
                            "created_at,expires_at,consumed_at) VALUES(?,?,?,?,?,?,?,?,NULL)",
                            (preview_id, ACTION_ID, "ticket", str(body["ticketId"]), preview_hash,
                             json.dumps(preview, ensure_ascii=False, separators=(",", ":")), now, now + PREVIEW_TTL_SECONDS))
        finally:
            con.close()
    return _reply(handler, 200, {"previewId": preview_id, "previewHash": preview_hash,
                                 "expiresAt": now + PREVIEW_TTL_SECONDS, "confirmationRequired": True,
                                 "effect": "Lokale Vorbereitung: nichts wird an TVDB gesendet.",
                                 "preview": preview})


def recover_stale_executions(now=None):
    """Hängende Läufe (executing, älter als die Schwelle) werden unknown. Keine automatische Wiederholung."""
    now = time.time() if now is None else now
    with DB_LOCK:
        con = sqlite3.connect(speicher.DB_PATH, timeout=10)
        try:
            with con:
                cursor = con.execute("UPDATE action_execution SET state='unknown',finished_at=?,result_summary=? "
                                     "WHERE plugin_key=? AND state='executing' AND started_at < ?",
                                     (now, json.dumps({"message": "Ergebnis unklar; Wiederholung nur nach neuer Bestätigung"}),
                                      ACTION_ID, now - RECOVERY_AFTER_SECONDS))
                return cursor.rowcount
        finally:
            con.close()


def _claim_execution(body):
    """Prüft Vorschau, Idempotenz und Inhalt und setzt den Lauf auf executing. Gibt (Fehler, Daten) zurück."""
    now = time.time()
    with DB_LOCK:
        con = sqlite3.connect(speicher.DB_PATH, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            con.execute("BEGIN IMMEDIATE")
            if con.execute("SELECT 1 FROM action_execution WHERE idempotency_key=?", (body["idempotencyKey"],)).fetchone():
                con.rollback()
                return ("idempotency_reused", "Dieser Idempotenzschlüssel wurde bereits verwendet."), None
            row = con.execute("SELECT * FROM action_preview WHERE id=? AND plugin_key=?",
                              (body["previewId"], ACTION_ID)).fetchone()
            if not row or row["consumed_at"] is not None or row["expires_at"] < now:
                con.rollback()
                return ("preview_expired", "Vorschau fehlt, ist abgelaufen oder wurde bereits verwendet."), None
            ticket = con.execute("SELECT * FROM ticket WHERE id=?", (int(row["entity_id"]),)).fetchone()
            if not ticket:
                con.rollback()
                return ("ticket_changed", "Das Ticket existiert nicht mehr."), None
            try:
                current = _build_preview(_con_reader(con), ticket["id"])
            except ValueError as exc:
                con.rollback()
                return ("preview_rejected", str(exc)), None
            current_hash = _canonical_hash(current)
            if current_hash != row["preview_hash"]:
                con.rollback()
                return ("preview_changed", "Ticketinhalt hat sich seit der Vorschau geändert."), None
            execution_id = secrets.token_urlsafe(18)
            con.execute("INSERT INTO action_execution(id,plugin_key,entity_kind,entity_id,preview_hash,idempotency_key,"
                        "state,started_at,result_summary) VALUES(?,?,?,?,?,?, 'executing', ?, '{}')",
                        (execution_id, ACTION_ID, "ticket", str(ticket["id"]), current_hash, body["idempotencyKey"], now))
            con.execute("UPDATE action_preview SET consumed_at=? WHERE id=?", (now, body["previewId"]))
            con.commit()
            return None, {"executionId": execution_id, "preview": current, "ticketId": ticket["id"],
                          "ticketStatus": ticket["status"]}
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


def _finish(execution_id, state, summary):
    with DB_LOCK:
        con = sqlite3.connect(speicher.DB_PATH, timeout=10)
        try:
            with con:
                con.execute("UPDATE action_execution SET state=?,finished_at=?,result_summary=? WHERE id=?",
                            (state, time.time(), json.dumps(summary, ensure_ascii=False), execution_id))
        finally:
            con.close()


def _translation_execute(handler, body):
    if not _action_enabled():
        return _error(handler, 403, "action_disabled", "Die TVDB-Übersetzungsaktion ist deaktiviert.")
    if not isinstance(body, dict) or set(body) != {"previewId", "confirm", "idempotencyKey"}:
        return _error(handler, 400, "invalid_request", "Vorschau-ID, confirm und Idempotenzschlüssel sind Pflicht.")
    if body["confirm"] is not True:
        return _error(handler, 400, "confirmation_required", "Die manuelle Erledigung braucht confirm=true.")
    idem = body["idempotencyKey"]
    if not isinstance(idem, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{16,128}", idem):
        return _error(handler, 400, "invalid_idempotency_key", "Idempotenzschlüssel muss 16 bis 128 sichere Zeichen haben.")
    if not isinstance(body["previewId"], str) or len(body["previewId"]) > 128:
        return _error(handler, 400, "invalid_preview", "Vorschau-ID ist ungültig.")
    recover_stale_executions()
    failure, claim = _claim_execution(body)
    if failure is not None:
        status = 409
        return _error(handler, status, failure[0], failure[1])
    from plugins.tvdb_translation import TVDBTranslationAction, action_context
    preview = claim["preview"]
    try:
        result = TVDBTranslationAction().execute(action_context(None), preview, True)
        summary = {"ticketId": claim["ticketId"], "items": result["summary"]["items"], "manual": True}
    except Exception:
        _finish(claim["executionId"], "unknown", {"message": "Ergebnis unklar"})
        return _error(handler, 502, "action_result_unknown",
                      "Ergebnis unklar. Es wird nicht automatisch wiederholt; bitte den Stand prüfen.")
    # Erst nach erfolgreichem Lauf als succeeded markieren; ein Fehler beim Protokollieren
    # darf den Erfolg nicht in unknown umschreiben.
    _finish(claim["executionId"], "succeeded", summary)
    _audit("tvdb-translation.manuell_erledigt", "ticket", claim["ticketId"],
           {"ticketStatus": claim["ticketStatus"]},
           {"language": preview["language"], "items": summary["items"], "executionId": claim["executionId"]})
    return _reply(handler, 200, {"state": "succeeded", "ticketId": claim["ticketId"], "items": summary["items"]})


def dispatch_phase6(handler, method, path, body=None):
    method = method.upper()
    if not (path in {"/api/v1/tvdb-read", "/api/v1/tvdb-read/enabled"} or path.startswith("/api/v1/actions")):
        return False
    ensure_rows()
    sync_registrations()
    if method == "GET" and path == "/api/v1/tvdb-read":
        return _reply(handler, 200, tvdb_settings())
    if method == "PUT" and path == "/api/v1/tvdb-read/enabled":
        return _set_enabled(handler, "tvdb", body)
    if method == "GET" and path == "/api/v1/actions/tvdb-translation":
        return _reply(handler, 200, _action_settings())
    if method == "PUT" and path == "/api/v1/actions/tvdb-translation/enabled":
        return _set_enabled(handler, "action", body)
    if method == "POST" and path == "/api/v1/actions/tvdb-translation/preview":
        return _translation_preview(handler, body)
    if method == "POST" and path == "/api/v1/actions/tvdb-translation/execute":
        return _translation_execute(handler, body)
    return False
