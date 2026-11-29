"""Phase-6-API: TVDB-Lesequelle (ein/aus), manuelle TVDB-Übersetzung (Vorschau, Bestätigung, Idempotenz),
CSRF, Netzgrenze und Geheimnisfreiheit. Alle Netzzugriffe sind blockiert; die Datenbank ist temporär.
"""
import contextlib
import io
import json
import os
import socket
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import config
import speicher
from api import phase6, router
from core.migrations import migrate_database, migrate_phase3_database
from net.http_client import NetworkPolicyError, SafeHTTPClient
from plugins import tvdb_read
from plugins.registry import ACTIONS, SOURCES

CANARY_KEY = "CANARY-TVDB-KEY-7f3a9c1e"
HOST = "metadatarr.test:8080"


class HandlerStub:
    def __init__(self, headers, body):
        self.headers = headers
        self.rfile = io.BytesIO(body)
        self.response = None

    def _send(self, status, body, content_type="application/json; charset=utf-8", headers=None):
        self.response = (status, body, content_type, headers or {})


class Phase6ApiBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "test.db")
        migrate_database(self.db)
        migrate_phase3_database(self.db)
        for patcher in (patch("core.missing.DB_PATH", self.db), patch.object(speicher, "DB_PATH", self.db),
                        patch.object(config, "DB_PATH", self.db), patch("core.audit.record"),
                        patch.dict(os.environ, {"TVDB_API_KEY": CANARY_KEY, "METADATARR_SECRET_KEY": ""})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.no_network = patch.object(SafeHTTPClient, "request", side_effect=AssertionError("kein HTTP erlaubt"))
        self.no_reader = patch.object(tvdb_read.TVDBReader, "_send", side_effect=AssertionError("kein TVDB-Aufruf"))
        self.no_network.start()
        self.no_reader.start()
        self.addCleanup(self.no_network.stop)
        self.addCleanup(self.no_reader.stop)
        self.addCleanup(self._unregister_plugins)

    def _unregister_plugins(self):
        for registry, key in ((SOURCES, "tvdb"), (ACTIONS, phase6.ACTION_ID)):
            if registry.get(key) is not None:
                registry.unregister(key)

    def call(self, method, path, payload=None, *, csrf=True, origin=True):
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        sid, token, _new = router._SESSIONS.issue(None)
        headers = {"Host": HOST, "Origin": "http://" + HOST if origin else "http://evil.test",
                   "Cookie": "metadatarr_session=" + sid, "X-CSRF-Token": token if csrf else "wrong",
                   "Content-Type": "application/json", "Content-Length": str(len(body))}
        handler = HandlerStub(headers, body)
        router.dispatch(handler, method, path)
        return handler

    @staticmethod
    def data(handler):
        raw = handler.response[1]
        return json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)

    def enable(self, *, source=True, action=True):
        if source:
            self.call("PUT", "/api/v1/tvdb-read/enabled", {"enabled": True})
        if action:
            self.call("PUT", "/api/v1/actions/tvdb-translation/enabled", {"enabled": True})

    def seed_ticket(self, lang="de", tvdb_id=81189, title="Titel Eins", description="Beschreibung eins"):
        now = time.time()
        con = sqlite3.connect(self.db)
        try:
            with con:
                cur = con.execute("INSERT INTO ticket(series_id,series_title,tvdb_id,season,lang,status,body,hints,"
                                  "created,updated) VALUES(33,'Testserie',?,1,?,'erstellt','','[]',?,?)",
                                  (tvdb_id, lang, now, now))
                ticket_id = cur.lastrowid
                cur = con.execute("INSERT INTO suggestion(series_id,season,episode,source,source_key,title_de,"
                                  "title_en,description,level,created) VALUES(33,1,1,'manual','k-1',?,'Title One',?,"
                                  "'ticket',?)", (title, description, now))
                con.execute("INSERT INTO ticket_item(ticket_id,suggestion_id,season,episode,title) VALUES(?,?,1,1,'')",
                            (ticket_id, cur.lastrowid))
        finally:
            con.close()
        return ticket_id

    def rows(self, sql, args=()):
        con = sqlite3.connect(self.db)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def preview(self, ticket_id):
        handler = self.call("POST", "/api/v1/actions/tvdb-translation/preview", {"ticketId": ticket_id})
        self.assertEqual(handler.response[0], 200, handler.response)
        return self.data(handler)

    def execute(self, preview_id, key="idem-key-0000000001", confirm=True):
        return self.call("POST", "/api/v1/actions/tvdb-translation/execute",
                         {"previewId": preview_id, "confirm": confirm, "idempotencyKey": key})


class SourceAndActionSwitchTests(Phase6ApiBase):
    def test_source_read_settings_show_key_status_not_key(self):
        handler = self.call("GET", "/api/v1/tvdb-read")
        body = self.data(handler)
        self.assertEqual(handler.response[0], 200)
        self.assertEqual((body["keyStatus"], body["enabled"], body["active"]), ("konfiguriert", False, False))
        self.assertFalse(body["nightly"])
        self.assertFalse(body["writesExternal"])
        self.assertNotIn(CANARY_KEY, json.dumps(body))

    def test_enabling_source_registers_only_with_key(self):
        handler = self.call("PUT", "/api/v1/tvdb-read/enabled", {"enabled": True})
        self.assertEqual(handler.response[0], 200)
        self.assertTrue(self.data(handler)["registered"])
        with patch.dict(os.environ, {"TVDB_API_KEY": ""}):
            body = self.data(self.call("GET", "/api/v1/tvdb-read"))
        self.assertFalse(body["active"])

    def test_source_enable_rejects_malformed_body(self):
        for payload in ({"enabled": "ja"}, {"enabled": True, "extra": 1}, {}):
            with self.subTest(payload=payload):
                self.assertEqual(self.call("PUT", "/api/v1/tvdb-read/enabled", payload).response[0], 400)

    def test_action_registration_follows_switch(self):
        self.assertTrue(self.data(self.call("PUT", "/api/v1/actions/tvdb-translation/enabled", {"enabled": True}))["registered"])
        self.assertIsNotNone(ACTIONS.get(phase6.ACTION_ID))
        body = self.data(self.call("PUT", "/api/v1/actions/tvdb-translation/enabled", {"enabled": False}))
        self.assertFalse(body["registered"])
        self.assertIsNone(ACTIONS.get(phase6.ACTION_ID))

    def test_action_status_endpoint_reflects_switch(self):
        self.assertFalse(self.data(self.call("GET", "/api/v1/actions/tvdb-translation"))["enabled"])
        self.call("PUT", "/api/v1/actions/tvdb-translation/enabled", {"enabled": True})
        body = self.data(self.call("GET", "/api/v1/actions/tvdb-translation"))
        self.assertTrue(body["enabled"])
        self.assertFalse(body["sendsToTvdb"])

    def test_disabled_action_refuses_preview_and_execute(self):
        ticket_id = self.seed_ticket()
        self.assertEqual(self.call("POST", "/api/v1/actions/tvdb-translation/preview", {"ticketId": ticket_id}).response[0], 403)
        self.assertEqual(self.call("POST", "/api/v1/actions/tvdb-translation/execute",
                                   {"previewId": "x", "confirm": True, "idempotencyKey": "idem-key-0000000001"}).response[0], 403)

    def test_audit_records_switch_changes(self):
        self.call("PUT", "/api/v1/tvdb-read/enabled", {"enabled": True})
        self.call("PUT", "/api/v1/tvdb-read/enabled", {"enabled": True})
        actions = [row[0] for row in self.rows("SELECT action FROM audit_event")]
        self.assertEqual(actions, ["tvdb-read.enabled"])


class TranslationPreviewTests(Phase6ApiBase):
    def test_preview_builds_copy_text_locally_without_writes(self):
        self.enable()
        ticket_id = self.seed_ticket()
        body = self.preview(ticket_id)
        preview = body["preview"]
        self.assertEqual(preview["language"], "de")
        self.assertFalse(preview["sentToTvdb"])
        self.assertEqual(preview["link"], "https://thetvdb.com/?tab=series&id=81189")
        self.assertIn("Staffel 1, Folge 1", preview["copyText"])
        self.assertIn("Titel: Titel Eins", preview["copyText"])
        self.assertIn("Beschreibung: Beschreibung eins", preview["copyText"])
        self.assertIn("nichts wird an TVDB gesendet", body["effect"])
        self.assertTrue(body["confirmationRequired"])
        self.assertEqual(len(self.rows("SELECT id FROM action_preview")), 1)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM action_execution")[0][0], 0)

    def test_preview_rejects_unsupported_language_and_unknown_ticket(self):
        self.enable()
        ticket_id = self.seed_ticket(lang="fr")
        self.assertEqual(self.call("POST", "/api/v1/actions/tvdb-translation/preview", {"ticketId": ticket_id}).response[0], 409)
        self.assertEqual(self.call("POST", "/api/v1/actions/tvdb-translation/preview", {"ticketId": 9999}).response[0], 409)

    def test_preview_rejects_malformed_body(self):
        self.enable()
        for payload in ({"ticketId": "1"}, {"ticketId": True}, {"ticketId": 1, "x": 2}, {}):
            with self.subTest(payload=payload):
                self.assertEqual(self.call("POST", "/api/v1/actions/tvdb-translation/preview", payload).response[0], 400)


class TranslationExecuteTests(Phase6ApiBase):
    def setUp(self):
        super().setUp()
        self.enable()
        self.ticket_id = self.seed_ticket()

    def test_execute_requires_confirmation_and_safe_idempotency_key(self):
        preview_id = self.preview(self.ticket_id)["previewId"]
        self.assertEqual(self.execute(preview_id, confirm=False).response[0], 400)
        self.assertEqual(self.execute(preview_id, key="kurz").response[0], 400)
        self.assertEqual(self.execute(preview_id, key="mit leerzeichen 123456").response[0], 400)
        handler = self.call("POST", "/api/v1/actions/tvdb-translation/execute",
                            {"previewId": preview_id, "confirm": True, "idempotencyKey": "idem-key-0000000001", "x": 1})
        self.assertEqual(handler.response[0], 400)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM action_execution")[0][0], 0)

    def test_success_is_recorded_once_and_previews_are_single_use(self):
        preview_id = self.preview(self.ticket_id)["previewId"]
        handler = self.execute(preview_id)
        self.assertEqual(handler.response[0], 200)
        self.assertEqual(self.data(handler), {"state": "succeeded", "ticketId": self.ticket_id, "items": 1})
        self.assertEqual(self.rows("SELECT state FROM action_execution")[0][0], "succeeded")
        audit = self.rows("SELECT action, object_kind FROM audit_event WHERE action='tvdb-translation.manuell_erledigt'")
        self.assertEqual(len(audit), 1)
        self.assertEqual(self.execute(preview_id, key="idem-key-0000000002").response[0], 409)
        self.assertEqual(self.execute(preview_id, key="idem-key-0000000001").response[0], 409)

    def test_reused_idempotency_key_with_new_preview_is_rejected(self):
        first = self.preview(self.ticket_id)["previewId"]
        self.assertEqual(self.execute(first, key="idem-key-0000000003").response[0], 200)
        second = self.preview(self.ticket_id)["previewId"]
        handler = self.execute(second, key="idem-key-0000000003")
        self.assertEqual(handler.response[0], 409)
        self.assertIn("idempotency_reused", json.dumps(self.data(handler)))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM action_execution")[0][0], 1)

    def test_changed_ticket_content_blocks_execution(self):
        preview_id = self.preview(self.ticket_id)["previewId"]
        con = sqlite3.connect(self.db)
        with con:
            con.execute("UPDATE suggestion SET description='geändert' WHERE source_key='k-1'")
        con.close()
        handler = self.execute(preview_id)
        self.assertEqual(handler.response[0], 409)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM action_execution")[0][0], 0)

    def test_crash_during_execute_marks_unknown_and_never_retries(self):
        preview_id = self.preview(self.ticket_id)["previewId"]
        with patch("plugins.tvdb_translation.TVDBTranslationAction.execute", side_effect=RuntimeError("boom")):
            handler = self.execute(preview_id)
        self.assertEqual(handler.response[0], 502)
        self.assertNotIn("boom", json.dumps(self.data(handler)))
        self.assertEqual(self.rows("SELECT state FROM action_execution")[0][0], "unknown")
        retry = self.execute(preview_id, key="idem-key-0000000004")
        self.assertEqual(retry.response[0], 409)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM action_execution")[0][0], 1)

    def test_stale_executing_run_becomes_unknown_without_retry(self):
        now = time.time()
        con = sqlite3.connect(self.db)
        with con:
            con.execute("INSERT INTO action_execution(id,plugin_key,entity_kind,entity_id,preview_hash,idempotency_key,"
                        "state,started_at,result_summary) VALUES('old-run','tvdb-translation','ticket','1','h',"
                        "'idem-key-0000000009','executing',?,'{}')", (now - 600,))
            con.execute("INSERT INTO action_execution(id,plugin_key,entity_kind,entity_id,preview_hash,idempotency_key,"
                        "state,started_at,result_summary) VALUES('fresh-run','tvdb-translation','ticket','2','h',"
                        "'idem-key-0000000010','executing',?,'{}')", (now,))
        con.close()
        self.assertEqual(phase6.recover_stale_executions(now), 1)
        states = dict(self.rows("SELECT id, state FROM action_execution"))
        self.assertEqual(states, {"old-run": "unknown", "fresh-run": "executing"})

    def test_csrf_and_origin_are_enforced_before_any_effect(self):
        self.assertEqual(self.call("POST", "/api/v1/actions/tvdb-translation/preview",
                                   {"ticketId": self.ticket_id}, csrf=False).response[0], 403)
        self.assertEqual(self.call("POST", "/api/v1/actions/tvdb-translation/preview",
                                   {"ticketId": self.ticket_id}, origin=False).response[0], 403)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM action_preview")[0][0], 0)


class NetworkBoundaryTests(unittest.TestCase):
    @staticmethod
    def _client(address):
        def resolver(host, port, type=0):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
        return SafeHTTPClient(resolver=resolver)

    def test_other_hosts_are_refused_by_policy(self):
        client = self._client("93.184.216.34")
        with self.assertRaises(NetworkPolicyError):
            client._validate("https://evil.example/v4/login", tvdb_read.TVDBReader.profile())
        with self.assertRaises(NetworkPolicyError):
            client._validate("https://api4.thetvdb.com.evil.example/v4/login", tvdb_read.TVDBReader.profile())

    def test_private_resolution_is_refused_for_the_tvdb_host(self):
        client = self._client("10.0.0.5")
        with self.assertRaises(NetworkPolicyError):
            client._validate("https://api4.thetvdb.com/v4/episodes/1/extended", tvdb_read.TVDBReader.profile())

    def test_granted_host_with_public_address_passes_policy_without_connecting(self):
        client = self._client("93.184.216.34")
        result = client._validate("https://api4.thetvdb.com/v4/episodes/1/extended", tvdb_read.TVDBReader.profile())
        self.assertEqual(result[1], "api4.thetvdb.com")


class CanaryTests(Phase6ApiBase):
    def test_key_never_appears_in_responses_audit_rows_or_stdout(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            handlers = [
                self.call("PUT", "/api/v1/tvdb-read/enabled", {"enabled": True}),
                self.call("GET", "/api/v1/tvdb-read"),
                self.call("PUT", "/api/v1/actions/tvdb-translation/enabled", {"enabled": True}),
            ]
            ticket_id = self.seed_ticket()
            preview = self.call("POST", "/api/v1/actions/tvdb-translation/preview", {"ticketId": ticket_id})
            handlers.append(preview)
            preview_id = self.data(preview)["previewId"]
            handlers.append(self.execute(preview_id))
        texts = [json.dumps(self.data(h)) if h.response and h.response[1] else "" for h in handlers]
        texts += [str(row) for table in ("audit_event", "action_execution", "action_preview", "source_config",
                                         "action_config") for row in self.rows(f"SELECT * FROM {table}")]
        texts.append(stdout.getvalue())
        for text in texts:
            self.assertNotIn(CANARY_KEY, text)


if __name__ == "__main__":
    unittest.main()
