"""Phase 5, Bereinigung verwaister Vorschläge: entfernt Vorschläge gelöschter Quellen und schützt Tickets,
bearbeitete Vorschläge und Verweise. Temporäre Datenbank, kein Netzzugriff."""
import sqlite3

import speicher
from core.candidates import sync_suggestion
from test_phase5_regression import GONE, LIVE, SEASON, SERIES, RegressionBase
from vorschlaege import cleanup_orphans, orphan_plan

AUDIT = "vorschlaege.verwaiste_bereinigt"


def count(sql, args=()):
    return speicher.db_exec(sql, args, fetch=True)[0][0]


class CleanupTests(RegressionBase):
    def add_synced(self, source, episode):
        sug = self.add(source, episode)
        sync_suggestion(sug)
        return sug

    def test_removes_unprotected_orphans_with_candidates_and_states(self):
        a = self.add_synced(GONE, 4)
        b = self.add_synced(GONE, 5)
        live = self.add_synced(LIVE, 4)
        plan = orphan_plan(SERIES)
        self.assertEqual((plan["gefunden"], plan["geloescht"]), (2, 2))
        cleanup_orphans(SERIES)
        self.assertEqual(count("SELECT COUNT(*) FROM suggestion WHERE id IN (?,?)", (a, b)), 0)
        self.assertEqual(count("SELECT COUNT(*) FROM suggestion WHERE id = ?", (live,)), 1)
        self.assertEqual(count("SELECT COUNT(*) FROM candidate_value WHERE source_id = ?", (GONE,)), 0)
        self.assertGreater(count("SELECT COUNT(*) FROM candidate_value WHERE suggestion_id = ?", (live,)), 0)
        self.assertEqual(count("SELECT COUNT(*) FROM candidate_state WHERE candidate_id NOT IN "
                               "(SELECT id FROM candidate_value)"), 0)

    def test_tickets_edits_and_failed_tickets_protect_orphans(self):
        in_ticket = self.add_synced(GONE, 6)
        edited = self.add_synced(GONE, 7)
        plain = self.add_synced(GONE, 8)
        failed = self.add_synced(GONE, 9)
        con = sqlite3.connect(self.db)
        with con:
            con.execute("UPDATE suggestion SET edited = 1 WHERE id = ?", (edited,))
            tid = con.execute(
                "INSERT INTO ticket(series_id, series_title, season, lang, status, body, created, updated) "
                "VALUES (?,?,?,?,?,?,0,0)", (SERIES, "Testserie", SEASON, "de", "erstellt", ""),
            ).lastrowid
            con.execute("INSERT INTO ticket_item(ticket_id, suggestion_id, season, episode, title) "
                        "VALUES (?,?,?,?,?)", (tid, in_ticket, SEASON, 6, ""))
            fid = con.execute(
                "INSERT INTO ticket(series_id, series_title, season, lang, status, body, created, updated) "
                "VALUES (?,?,?,?,?,?,0,0)", (SERIES, "Testserie", SEASON, "en", "nicht erfolgreich", ""),
            ).lastrowid
            con.execute("INSERT INTO ticket_item(ticket_id, suggestion_id, season, episode, title) "
                        "VALUES (?,?,?,?,?)", (fid, failed, SEASON, 9, ""))
        con.close()
        plan = orphan_plan(SERIES)
        self.assertEqual((plan["gefunden"], plan["geloescht"], plan["im_ticket"], plan["bearbeitet"]), (4, 1, 2, 1))
        cleanup_orphans(SERIES)
        for sug, expected in ((in_ticket, 1), (edited, 1), (failed, 1), (plain, 0)):
            self.assertEqual(count("SELECT COUNT(*) FROM suggestion WHERE id = ?", (sug,)), expected)

    def test_reference_from_kept_value_protects_its_suggestion(self):
        old = self.add_synced(GONE, 10)
        self.add_synced(LIVE, 10)
        old_cand = count("SELECT id FROM candidate_value WHERE suggestion_id = ? ORDER BY id LIMIT 1", (old,))
        con = sqlite3.connect(self.db)
        with con:
            con.execute(
                "INSERT INTO candidate_value(series_id, season, episode, field_key, language, value, source_id, "
                "suggestion_id, derived_from_id, created_at) VALUES (?,?,?,?,?,?,?,NULL,?,0)",
                (SERIES, SEASON, 10, "episode.title", "en", "Abgeleitet", LIVE, old_cand),
            )
        con.close()
        plan = orphan_plan(SERIES)
        self.assertEqual((plan["geloescht"], plan["verweis"]), (0, 1))
        cleanup_orphans(SERIES)
        self.assertEqual(count("SELECT COUNT(*) FROM suggestion WHERE id = ?", (old,)), 1)
        self.assertEqual(count("SELECT COUNT(*) FROM candidate_value WHERE id = ?", (old_cand,)), 1)

    def test_other_series_stays_untouched(self):
        self.add_synced(GONE, 11)
        con = sqlite3.connect(self.db)
        with con:
            con.execute(
                "INSERT INTO suggestion(series_id,season,episode,source,source_key,title_de,title_en,description,"
                "link,level,status,created,marked) VALUES(?,?,?,?,?,?,?,?,?,?,?,0,0)",
                (SERIES + 1, SEASON, 1, GONE, "fremd", "Fremd", "", "", "", "hoch", "offen"),
            )
        con.close()
        cleanup_orphans(SERIES)
        self.assertEqual(count("SELECT COUNT(*) FROM suggestion WHERE series_id = ?", (SERIES + 1,)), 1)

    def test_audit_event_only_when_something_changes_and_rerun_is_idempotent(self):
        cleanup_orphans(SERIES)
        self.assertEqual(count("SELECT COUNT(*) FROM audit_event WHERE action = ?", (AUDIT,)), 0)
        self.add_synced(GONE, 13)
        self.add_synced(LIVE, 13)
        cleanup_orphans(SERIES)
        again = cleanup_orphans(SERIES)
        self.assertEqual((again["gefunden"], again["geloescht"]), (0, 0))
        self.assertEqual(count("SELECT COUNT(*) FROM audit_event WHERE action = ?", (AUDIT,)), 1)


class CleanupUiTests(RegressionBase):
    def add_synced(self, source, episode):
        sug = self.add(source, episode)
        sync_suggestion(sug)
        return sug

    def test_button_only_with_orphans_and_requires_confirmation_field(self):
        from web import season_bars
        _, bottom = season_bars(SERIES, [SEASON], SEASON, 0, 0, {"de": 0, "en": 0})
        self.assertNotIn("verwaiste-bereinigen", bottom)
        self.add_synced(GONE, 14)
        _, bottom = season_bars(SERIES, [SEASON], SEASON, 0, 0, {"de": 0, "en": 0})
        self.assertIn(f"/series/{SERIES}/verwaiste-bereinigen?staffel={SEASON}", bottom)
        self.assertIn("name='bestaetigt' value='ja'", bottom)
        self.assertIn("Verwaiste entfernen (1)", bottom)

    def test_result_text_names_what_is_kept(self):
        from web import orphan_result_text
        self.assertEqual(
            orphan_result_text({"geloescht": 0, "im_ticket": 0, "bearbeitet": 0, "verweis": 0}),
            "Keine Vorschläge gelöschter Quellen zum Entfernen.",
        )
        self.assertEqual(
            orphan_result_text({"geloescht": 2, "im_ticket": 1, "bearbeitet": 0, "verweis": 1}),
            "2 Vorschläge gelöschter Quellen entfernt. Behalten: 1 in einem Ticket, 1 wegen Verweisen.",
        )
