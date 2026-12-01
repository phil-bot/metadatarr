"""Phase 7, Schritt 7.1: JSON-Routen fuer Vorschlaege, Uebernehmen, Bereinigung, CSV und Diagnose.
Temporaere Datenbank, kein Netzzugriff. Sonarr wird nur als Attrappe (lookup) aufgerufen."""
from unittest.mock import patch

import config
import speicher
from api import phase7
from core.candidates import sync_suggestion
from test_phase5_regression import GONE, LIVE, OTHER, SEASON, SERIES, RegressionBase


class FakeHandler:
    def __init__(self, path=""):
        self.path = path
        self.sent = []

    def _send(self, status, body, ctype, headers=None):
        self.sent.append((status, body, ctype, headers or {}))


def count_suggestions(sug_id):
    return speicher.db_exec("SELECT COUNT(*) FROM suggestion WHERE id = ?", (sug_id,), fetch=True)[0][0]


class SuggestionServiceTests(RegressionBase):
    def test_list_counts_items_and_season_filter(self):
        self.add(LIVE, 1)
        self.add(LIVE, 2, marked=1)
        self.add(GONE, 3, status="verworfen")
        status, payload = phase7.list_suggestions(SERIES)
        self.assertEqual(status, 200)
        self.assertEqual(payload["counts"], {"offen": 1, "markiert": 1, "imTicket": 0, "verworfen": 1})
        orphan = next(item for item in payload["items"] if item["source"] == GONE)
        self.assertTrue(orphan["orphan"])
        self.assertEqual(orphan["status"], "verworfen")
        _, other = phase7.list_suggestions(SERIES, SEASON + 1)
        self.assertEqual(other["items"], [])
        _, same = phase7.list_suggestions(SERIES, SEASON)
        self.assertEqual(len(same["items"]), 3)

    def test_toggle_marks_and_unmarks(self):
        sug = self.add(LIVE, 1)
        status, payload = phase7.act_on_suggestion(sug, {"action": "toggle"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["item"]["status"], "markiert")
        self.assertTrue(payload["changed"])
        _, back = phase7.act_on_suggestion(sug, {"action": "toggle"})
        self.assertEqual(back["item"]["status"], "offen")

    def test_orphan_cannot_be_marked(self):
        sug = self.add(GONE, 2)
        status, payload = phase7.act_on_suggestion(sug, {"action": "toggle"})
        self.assertEqual(status, 409)
        self.assertEqual(payload["code"], "suggestion_refused")
        self.assertEqual(self.row(sug)["marked"], 0)

    def test_discard_and_reopen(self):
        sug = self.add(LIVE, 4)
        _, discarded = phase7.act_on_suggestion(sug, {"action": "discard"})
        self.assertEqual(discarded["item"]["status"], "verworfen")
        _, reopened = phase7.act_on_suggestion(sug, {"action": "reopen"})
        self.assertEqual(reopened["item"]["status"], "offen")

    def test_invalid_body_and_unknown_suggestion(self):
        sug = self.add(LIVE, 5)
        self.assertEqual(phase7.act_on_suggestion(sug, {"action": "save"})[0], 400)
        self.assertEqual(phase7.act_on_suggestion(sug, {"action": "toggle", "extra": 1})[0], 400)
        self.assertEqual(phase7.act_on_suggestion(987654, {"action": "toggle"})[0], 404)

    def test_accept_high_marks_one_per_episode_without_external_write(self):
        high = self.add(LIVE, 6, level="hoch")
        self.add(OTHER, 6, level="mittel")  # andere Quelle, sonst verletzt die UNIQUE-Regel (Quelle, Folge)
        status, payload = phase7.accept_high_for(SERIES, {"season": SEASON})
        self.assertEqual(status, 200)
        self.assertEqual(payload["marked"], 1)
        self.assertFalse(payload["writesExternal"])
        self.assertEqual(self.row(high)["marked"], 1)

    def test_accept_high_rejects_bad_season(self):
        self.assertEqual(phase7.accept_high_for(SERIES, {"season": -1})[0], 400)
        self.assertEqual(phase7.accept_high_for(SERIES, {"season": True})[0], 400)
        self.assertEqual(phase7.accept_high_for(SERIES, {})[0], 400)


class CleanupServiceTests(RegressionBase):
    def test_cleanup_requires_explicit_confirmation(self):
        sug = self.add(GONE, 7)
        sync_suggestion(sug)
        self.assertEqual(phase7.cleanup_orphans_for(SERIES, {})[0], 400)
        self.assertEqual(phase7.cleanup_orphans_for(SERIES, {"confirm": False})[0], 400)
        self.assertEqual(count_suggestions(sug), 1)

    def test_cleanup_removes_orphan_with_confirmation(self):
        sug = self.add(GONE, 8)
        sync_suggestion(sug)
        status, payload = phase7.cleanup_orphans_for(SERIES, {"confirm": True})
        self.assertEqual(status, 200)
        self.assertEqual(payload["deleted"], 1)
        self.assertEqual(count_suggestions(sug), 0)


class ReportAndDiagnoseTests(RegressionBase):
    def test_report_errors_are_distinguishable_and_hide_details(self):
        self.assertEqual(phase7.season_report(SERIES, -1, lookup=lambda sid: {})[0], 400)
        self.assertEqual(phase7.season_report(SERIES, SEASON, lookup=lambda sid: None)[0], 404)

        def broken(sid):
            raise RuntimeError("geheim-wert")

        status, payload = phase7.season_report(SERIES, SEASON, lookup=broken)
        self.assertEqual(status, 502)
        self.assertNotIn("geheim-wert", str(payload))

    def test_report_is_csv_text_with_bom(self):
        with patch("ticket.report_csv", return_value="Titel\n"):
            status, text = phase7.season_report(SERIES, SEASON, lookup=lambda sid: {"id": SERIES})
        self.assertEqual(status, 200)
        self.assertTrue(text.startswith("\ufeff"))
        self.assertIn("Titel", text)

    def test_diagnose_without_config_reports_not_configured(self):
        with patch.object(config, "SONARR_URL", ""), patch.object(config, "SONARR_API_KEY", ""):
            _, payload = phase7.sonarr_check()
        self.assertFalse(payload["ok"])
        self.assertIn("nicht konfiguriert", payload["message"])

    def test_diagnose_success_reports_series_total(self):
        with patch.object(config, "SONARR_URL", "http://sonarr.invalid"), patch.object(config, "SONARR_API_KEY", "k"):
            _, payload = phase7.sonarr_check(lookup=lambda: {"seriesTotal": 3})
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["seriesTotal"], 3)

    def test_diagnose_failure_hides_exception_and_key(self):
        def broken():
            raise RuntimeError("schluessel-123")

        with patch.object(config, "SONARR_URL", "http://sonarr.invalid"), \
                patch.object(config, "SONARR_API_KEY", "schluessel-123"):
            _, payload = phase7.sonarr_check(lookup=broken)
        self.assertFalse(payload["ok"])
        self.assertNotIn("schluessel-123", str(payload))


class DispatchTests(RegressionBase):
    def test_get_suggestions_route_sends_json_with_season_filter(self):
        self.add(LIVE, 9)
        handler = FakeHandler(f"/api/v1/series/{SERIES}/suggestions?season={SEASON}")
        self.assertTrue(phase7.dispatch_phase7(handler, "GET", f"/api/v1/series/{SERIES}/suggestions"))
        status, body, ctype, _ = handler.sent[0]
        self.assertEqual(status, 200)
        self.assertIn('"offen":1', body)
        self.assertIn("json", ctype)

    def test_invalid_season_query_is_rejected(self):
        handler = FakeHandler(f"/api/v1/series/{SERIES}/suggestions?season=abc")
        self.assertTrue(phase7.dispatch_phase7(handler, "GET", f"/api/v1/series/{SERIES}/suggestions"))
        self.assertEqual(handler.sent[0][0], 400)

    def test_post_state_route_acts_on_suggestion(self):
        sug = self.add(LIVE, 10)
        handler = FakeHandler()
        self.assertTrue(phase7.dispatch_phase7(handler, "POST", f"/api/v1/suggestions/{sug}/state", {"action": "toggle"}))
        self.assertEqual(handler.sent[0][0], 200)
        self.assertEqual(self.row(sug)["marked"], 1)

    def test_unknown_paths_are_not_claimed(self):
        self.assertFalse(phase7.dispatch_phase7(FakeHandler(), "GET", "/api/v1/unbekannt"))
        self.assertFalse(phase7.dispatch_phase7(FakeHandler(), "POST", "/api/v1/unbekannt", {}))
