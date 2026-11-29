"""Phase 5: Quellen-Editor-API (Anlegen, Test, Vorschau, Freigabe, Löschen, Export/Import, Geheimnisse,
Vorab-Prüfung der Quellenschalter, Plugin-Trennung). Temporäre Datenbank, lokaler Testserver, kein externes Netz."""
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import speicher
from api.phase3 import dispatch_phase3
from api.sources_editor import EXPORT_FORMAT, SCHEMA_VERSION
from core.migrations import migrate_database
from core.migrations import migrate_phase3_database
from plugins.declarative import DeclarativeSourcePlugin
from plugins.registry import ACTIONS, ActionPlugin, PluginRegistrationError, PluginRegistry, SourcePlugin

CANARY = "KANARIEN-geheimnis-9d41"
COUNTED = ("source_config", "secret", "audit_event", "candidate_value", "candidate_state", "action_execution",
           "ticket_status_event", "metadata_snapshot")


class HandlerStub:
    def __init__(self):
        self.headers = {}
        self.rfile = io.BytesIO(b"")
        self.response = None

    def _send(self, status, body, content_type="application/json; charset=utf-8", headers=None):
        self.response = (status, body, content_type, headers or {})


class Server:
    """Lokaler Testserver: /daten liefert Folgen und zeichnet den Authorization-Header auf;
    /fehler antwortet mit 500 und spiegelt das Geheimnis im Körper (darf nie zurückkommen)."""

    def __init__(self):
        self.auth_seen = []
        seen = self.auth_seen

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                if self.path.startswith("/fehler"):
                    body = ("Serverfehler mit " + (self.headers.get("Authorization") or "")).encode("utf-8")
                    status = 500
                elif self.path.startswith("/treffer"):
                    body = json.dumps([{"name": "Pilot", "s": 1, "e": 1, "d": "2020-01-01"}]).encode("utf-8")
                    status = 200
                else:
                    body = json.dumps([{"name": "Pilot"}]).encode("utf-8")
                    status = 200
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def raw_definition(url, auth=None):
    return {"schemaVersion": 1, "name": "Kanarien-Quelle", "languages": ["de"],
            "request": {"method": "GET", "url": url, "query": [], "headers": [],
                        "body": {"type": "none", "content": ""}},
            "auth": auth or {"type": "none"}, "pagination": {"type": "none"},
            "parse": {"format": "json", "records": "$[*]"},
            "mapping": [{"field": "episode.title", "language": "de", "from": "$.name"}],
            "match": {"by": ["seasonEpisode"]}, "limits": {"minIntervalSeconds": 0, "timeoutSeconds": 5}}


class EditorApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.temp.name) / "editor.db")
        migrate_database(self.db)
        migrate_phase3_database(self.db)
        self.env = patch.dict(os.environ, {"METADATARR_SECRET_KEY": "k" * 48})
        self.env.start()
        # Quellen-Geheimnisse lesen den Pfad aus config.DB_PATH; beide Pfade auf die Testdatenbank legen.
        import config
        self.db_patch = patch.object(speicher, "DB_PATH", self.db)
        self.cfg_patch = patch.object(config, "DB_PATH", self.db)
        self.db_patch.start()
        self.cfg_patch.start()
        self.addCleanup(self.cfg_patch.stop)
        self.server = Server()
        self.addCleanup(self.server.close)
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.env.stop)
        self.addCleanup(self.temp.cleanup)
        self.base = f"http://127.0.0.1:{self.server.port}"

    # Helfer ---------------------------------------------------------------
    def call(self, method, path, body=None):
        stub = HandlerStub()
        handled = dispatch_phase3(stub, method, path, body)
        self.assertTrue(handled, f"Route nicht erkannt: {method} {path}")
        status, raw, _ct, _h = stub.response
        self.assertNotIn(CANARY, raw)
        return status, (json.loads(raw) if raw else None)

    def create(self, definition=None):
        status, payload = self.call("POST", "/api/v1/sources",
                                    {"definition": definition or raw_definition(self.base + "/daten")})
        self.assertEqual(status, 201, payload)
        return payload["item"]["id"]

    def store_secret(self, source_id, value=CANARY):
        status, payload = self.call("PUT", f"/api/v1/sources/{source_id}/secret", {"slot": "auth", "value": value})
        self.assertEqual(status, 200, payload)
        return payload

    def snapshot(self):
        con = sqlite3.connect(self.db)
        try:
            existing = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in COUNTED if t in existing}
        finally:
            con.close()

    def row(self, source_id):
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        try:
            return dict(con.execute("SELECT * FROM source_config WHERE id=?", (source_id,)).fetchone() or {})
        finally:
            con.close()

    def db_dump(self):
        """Gesamter Datenbankinhalt als Text, für die Geheimnis-Suche."""
        con = sqlite3.connect(self.db)
        try:
            parts = []
            for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                for row in con.execute(f"SELECT * FROM {name}").fetchall():
                    parts.append(repr(row))
            return "\n".join(parts).encode("utf-8", "replace")
        finally:
            con.close()

    # Anlegen und Prüfen ---------------------------------------------------
    def test_create_is_disabled_without_grants(self):
        source_id = self.create()
        row = self.row(source_id)
        self.assertEqual(row["enabled"], 0)
        self.assertEqual(row["granted_hosts_json"], "[]")
        self.assertEqual(row["kind"], "declarative")

    def test_unknown_placeholder_and_expression_are_rejected(self):
        for url in (self.base + "/{{series.title.upper}}", self.base + "/{{ season + 1 }}"):
            with self.subTest(url=url):
                status, payload = self.call("POST", "/api/v1/source-editor/validate",
                                            {"definition": raw_definition(url)})
                self.assertFalse(payload["valid"])
                status, payload = self.call("POST", "/api/v1/sources",
                                            {"definition": raw_definition(url)})
                self.assertEqual(status, 400)

    def test_test_and_preview_write_nothing(self):
        source_id = self.create()
        before = self.snapshot()
        before_row = self.row(source_id)
        status, payload = self.call("POST", "/api/v1/source-editor/test",
                                    {"definition": raw_definition(self.base + "/daten"), "sourceId": source_id,
                                     "confirmHost": "127.0.0.1", "allowPrivate": True})
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["writesExternal"])
        status, payload = self.call("POST", "/api/v1/source-editor/preview",
                                    {"definition": raw_definition(self.base + "/daten"), "sourceId": source_id,
                                     "confirmHost": "127.0.0.1", "allowPrivate": True})
        self.assertEqual(payload["recordsFound"], 1)
        self.assertEqual(payload["records"][0]["fields"]["episode.title"]["de"], "Pilot")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.row(source_id), before_row)

    def test_probe_requires_host_confirmation(self):
        status, payload = self.call("POST", "/api/v1/source-editor/test",
                                    {"definition": raw_definition(self.base + "/daten"),
                                     "allowPrivate": True})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"] if isinstance(payload.get("error"), dict) else payload.get("code"),
                         "confirm_host_required")

    # Freigabe -------------------------------------------------------------
    def test_grant_flow_requires_confirmation_and_exact_host(self):
        source_id = self.create()
        status, payload = self.call("PUT", f"/api/v1/sources/{source_id}/enabled", {"enabled": True})
        self.assertEqual(status, 409)
        status, _ = self.call("PUT", f"/api/v1/sources/{source_id}/grants",
                              {"enabled": True, "grantedHosts": ["127.0.0.1"]})
        self.assertEqual(status, 400)
        status, _ = self.call("PUT", f"/api/v1/sources/{source_id}/grants",
                              {"enabled": True, "confirm": True, "grantedHosts": ["evil.example"]})
        self.assertEqual(status, 400)
        self.assertEqual(self.row(source_id)["enabled"], 0)
        status, _ = self.call("PUT", f"/api/v1/sources/{source_id}/grants",
                              {"enabled": True, "confirm": True, "grantedHosts": ["127.0.0.1"]})
        self.assertEqual(status, 200)
        row = self.row(source_id)
        self.assertEqual((row["enabled"], row["granted_hosts_json"]), (1, '["127.0.0.1"]'))

    def test_authenticated_source_cannot_be_granted_without_secret(self):
        source_id = self.create(raw_definition(self.base + "/daten", {"type": "bearer"}))
        status, payload = self.call("PUT", f"/api/v1/sources/{source_id}/grants",
                                    {"enabled": True, "confirm": True, "grantedHosts": ["127.0.0.1"]})
        self.assertEqual(status, 409)
        self.assertEqual(self.row(source_id)["enabled"], 0)

    def test_changing_host_resets_grants_and_disables(self):
        source_id = self.create()
        self.call("PUT", f"/api/v1/sources/{source_id}/grants",
                  {"enabled": True, "confirm": True, "grantedHosts": ["127.0.0.1"]})
        status, payload = self.call("PUT", f"/api/v1/sources/{source_id}/definition",
                                    {"definition": raw_definition("http://127.0.0.2:%d/daten" % self.server.port)})
        self.assertEqual(status, 200, payload)
        row = self.row(source_id)
        self.assertEqual((row["enabled"], row["granted_hosts_json"]), (0, "[]"))

    def test_auth_change_resets_grant_and_drops_secret(self):
        source_id = self.create(raw_definition(self.base + "/daten", {"type": "bearer"}))
        self.store_secret(source_id)
        self.call("PUT", f"/api/v1/sources/{source_id}/grants",
                  {"enabled": True, "confirm": True, "grantedHosts": ["127.0.0.1"]})
        status, payload = self.call("PUT", f"/api/v1/sources/{source_id}/definition",
                                    {"definition": raw_definition(self.base + "/daten", {"type": "header", "name": "X-Key"})})
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["grantsReset"])
        row = self.row(source_id)
        self.assertEqual((row["enabled"], row["granted_hosts_json"]), (0, "[]"))
        self.assertFalse(payload["item"]["secretStatus"]["configured"])
        # Regression: der Konfigurationsstatus darf nicht vom Redaktor maskiert werden.
        status, view = self.call("GET", f"/api/v1/sources/{source_id}/editor")
        self.assertIs(view["secretStatus"]["configured"], False)

    def test_disabling_is_allowed_without_confirmation(self):
        source_id = self.create()
        self.call("PUT", f"/api/v1/sources/{source_id}/grants",
                  {"enabled": True, "confirm": True, "grantedHosts": ["127.0.0.1"]})
        status, _ = self.call("PUT", f"/api/v1/sources/{source_id}/enabled", {"enabled": False})
        self.assertEqual(status, 200)
        self.assertEqual(self.row(source_id)["enabled"], 0)

    # Löschen, Export, Import ----------------------------------------------
    def test_delete_removes_secret_and_grants_and_keeps_candidates_with_label(self):
        source_id = self.create(raw_definition(self.base + "/daten", {"type": "bearer"}))
        self.store_secret(source_id)
        self.call("PUT", f"/api/v1/sources/{source_id}/grants",
                  {"enabled": True, "confirm": True, "grantedHosts": ["127.0.0.1"]})
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO candidate_value(series_id,season,episode,field_key,language,value,source_id,created_at)"
                    " VALUES(1,1,1,'episode.title','de','Pilot',?,0)", (source_id,))
        con.commit()
        con.close()
        status, payload = self.call("DELETE", f"/api/v1/sources/{source_id}")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["candidatesKept"], 1)
        self.assertEqual(payload["label"], "Quelle gelöscht")
        con = sqlite3.connect(self.db)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM secret WHERE owner_kind='source' AND owner_id=?",
                                     (source_id,)).fetchone()[0], 0)
        con.close()
        self.assertEqual(self.row(source_id), {})
        status, payload = self.call("GET", "/api/v1/candidates/orphaned")
        self.assertEqual(payload["items"][0]["sourceId"], source_id)
        self.assertEqual(payload["items"][0]["label"], "Quelle gelöscht")

    def test_export_has_no_secret_and_import_starts_disabled_without_grants(self):
        source_id = self.create(raw_definition(self.base + "/daten", {"type": "bearer"}))
        self.store_secret(source_id)
        status, exported = self.call("GET", f"/api/v1/sources/{source_id}/export")
        self.assertEqual(status, 200)
        self.assertEqual(exported["format"], EXPORT_FORMAT)
        self.assertEqual(exported["schemaVersion"], SCHEMA_VERSION)
        self.assertEqual(set(exported), {"format", "schemaVersion", "definition"})
        self.assertNotIn(CANARY, json.dumps(exported))
        status, imported = self.call("POST", "/api/v1/sources/import", exported)
        self.assertEqual(status, 201, imported)
        new_id = imported["item"]["id"]
        self.assertNotEqual(new_id, source_id)
        self.assertEqual(self.row(new_id)["enabled"], 0)
        self.assertEqual(self.row(new_id)["granted_hosts_json"], "[]")
        self.assertEqual(imported["secretsRequired"][0]["slot"], "auth")

    def test_import_rejects_secret_fields_at_any_level(self):
        definition = raw_definition(self.base + "/daten")
        base = {"format": EXPORT_FORMAT, "schemaVersion": SCHEMA_VERSION, "definition": definition}
        status, _ = self.call("POST", "/api/v1/sources/import", {**base, "secret": CANARY})
        self.assertEqual(status, 400)
        nested = json.loads(json.dumps(definition))
        nested["auth"]["secret"] = CANARY
        status, _ = self.call("POST", "/api/v1/sources/import", {**base, "definition": nested})
        self.assertEqual(status, 400)

    # Geheimnisse ----------------------------------------------------------
    def test_secret_is_write_only_and_never_leaves_the_store(self):
        source_id = self.create(raw_definition(self.base + "/daten", {"type": "bearer"}))
        status, payload = self.call("PUT", f"/api/v1/sources/{source_id}/secret",
                                    {"slot": "auth", "value": CANARY})
        self.assertEqual(payload, {"id": source_id, "slot": "auth", "configured": True})
        status, view = self.call("GET", f"/api/v1/sources/{source_id}/editor")
        self.assertEqual(view["secretStatus"], {"slot": "auth", "required": True, "configured": True})
        # Probe gegen den Testserver: das Geheimnis muss dort ankommen, aber nirgends zurückkommen.
        status, probe = self.call("POST", "/api/v1/source-editor/test",
                                  {"definition": raw_definition(self.base + "/daten", {"type": "bearer"}),
                                   "sourceId": source_id, "confirmHost": "127.0.0.1", "allowPrivate": True})
        self.assertTrue(probe["ok"], probe)
        self.assertIn("Bearer " + CANARY, self.server.auth_seen)
        status, failing = self.call("POST", "/api/v1/source-editor/test",
                                    {"definition": raw_definition(self.base + "/fehler", {"type": "bearer"}),
                                     "sourceId": source_id, "confirmHost": "127.0.0.1", "allowPrivate": True})
        self.assertFalse(failing["ok"])
        self.assertNotIn(CANARY, json.dumps(failing))
        for path in (f"/api/v1/sources/{source_id}/editor", f"/api/v1/sources/{source_id}/export",
                     "/api/v1/sources"):
            status, payload = self.call("GET", path)
            self.assertNotIn(CANARY, json.dumps(payload), path)
        self.assertNotIn(CANARY.encode("utf-8"), self.db_dump())

    def test_secret_is_refused_for_sources_without_auth(self):
        source_id = self.create()
        status, _ = self.call("PUT", f"/api/v1/sources/{source_id}/secret", {"slot": "auth", "value": CANARY})
        self.assertEqual(status, 409)

    def test_secret_request_shape_is_strict(self):
        source_id = self.create(raw_definition(self.base + "/daten", {"type": "bearer"}))
        for body in ({"slot": "auth"}, {"slot": "other", "value": CANARY}, {"slot": "auth", "value": "", "x": 1}):
            with self.subTest(body=sorted(body)):
                status, _ = self.call("PUT", f"/api/v1/sources/{source_id}/secret", body)
                self.assertEqual(status, 400)

    # Vorab-Prüfung der Quellenschalter ------------------------------------
    def test_builtin_source_toggle_persists_in_database_and_list(self):
        status, payload = self.call("PUT", "/api/v1/sources/mediathek/enabled", {"enabled": False})
        self.assertEqual(status, 200, payload)
        con = sqlite3.connect(self.db)
        enabled = con.execute("SELECT enabled FROM source_config WHERE id='mediathek'").fetchone()
        con.close()
        self.assertEqual(enabled[0], 0)
        status, listing = self.call("GET", "/api/v1/sources")
        item = next(i for i in listing["items"] if i["id"] == "mediathek")
        self.assertFalse(item["enabled"])
        self.call("PUT", "/api/v1/sources/mediathek/enabled", {"enabled": True})

    def test_granted_declarative_source_feeds_the_search_as_candidates(self):
        """Der Suchpfad über vorschlaege.search_series: ein Treffer wird als Kandidat gespeichert."""
        from vorschlaege import search_series
        definition = raw_definition(self.base + "/treffer")
        definition["mapping"] = [
            {"field": "episode.title", "language": "de", "from": "$.name"},
            {"field": "match.season", "from": "$.s"},
            {"field": "match.episode", "from": "$.e"},
            {"field": "match.airDate", "from": "$.d"},
        ]
        definition["match"] = {"by": ["seasonEpisode", "airDate"]}
        source_id = self.create(definition)
        status, payload = self.call("PUT", f"/api/v1/sources/{source_id}/grants",
                                    {"enabled": True, "confirm": True, "grantedHosts": ["127.0.0.1"],
                                     "allowPrivate": True})
        self.assertEqual(status, 200, payload)
        series = {"id": 7, "title": "Test Serie", "year": 2020, "language": "German", "tvdbId": 999,
                  "tba": [{"id": 7001, "season": 1, "episode": 1, "airDate": "2020-01-01"}]}
        count, note = search_series(series, source_id, None)
        self.assertEqual(count, 1, note)
        con = sqlite3.connect(self.db)
        stored = con.execute("SELECT COUNT(*) FROM candidate_value WHERE source_id=?", (source_id,)).fetchone()[0]
        con.close()
        self.assertGreaterEqual(stored, 1)

    # Plugin-Trennung ------------------------------------------------------
    def test_declarative_plugin_is_not_an_action_and_not_registered_globally(self):
        with self.assertRaises(PluginRegistrationError):
            ACTIONS.register(DeclarativeSourcePlugin)
        from plugins.registry import SOURCES
        self.assertNotIn("declarative", SOURCES.keys())

    def test_one_class_cannot_live_in_two_registries(self):
        class ClaimProbe(SourcePlugin):
            key = "claim-probe-p5"
            label = "Prüfung"
            languages = ("de",)
            fields = ("episode.title",)
            nightly_capable = False

            def fetch(self, ctx, query):
                return []

        PluginRegistry("source", SourcePlugin).register(ClaimProbe)
        with self.assertRaises(PluginRegistrationError):
            PluginRegistry("action", ActionPlugin).register(ClaimProbe)


if __name__ == "__main__":
    unittest.main()
