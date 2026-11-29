"""Phase 5, Nacharbeiten G und H: Vorschläge gelöschter Quellen (G) und Quellen-Sperre nur je Quelle (H, Option A).
Temporäre Datenbank, kein Netzzugriff."""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import speicher
from core.migrations import migrate_database, migrate_phase3_database
from ticket import create_ticket
from vorschlaege import ORPHAN_MESSAGE, SuggestionRefused, accept_high, suggestion_action

SERIES = 231
SEASON = 21
LIVE = "decl-live-a"
OTHER = "decl-live-b"
GONE = "decl-testquelle-geloescht"


class RegressionBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = str(Path(self.temp.name) / "regression.db")
        migrate_database(self.db)
        migrate_phase3_database(self.db)
        env = patch.dict(os.environ, {"METADATARR_SECRET_KEY": "k" * 48})
        env.start()
        self.addCleanup(env.stop)
        for p in (patch.object(speicher, "DB_PATH", self.db), patch.object(config, "DB_PATH", self.db)):
            p.start()
            self.addCleanup(p.stop)
        con = sqlite3.connect(self.db)
        with con:
            for sid, name in ((LIVE, "Quelle A"), (OTHER, "Quelle B")):
                con.execute(
                    "INSERT INTO source_config(id,plugin_key,kind,name,created_at,updated_at) "
                    "VALUES(?,?,'declarative',?,0,0)", (sid, sid, name),
                )
        con.close()

    def add(self, source, episode, level="hoch", marked=0, status="offen"):
        con = sqlite3.connect(self.db)
        with con:
            cur = con.execute(
                "INSERT INTO suggestion(series_id,season,episode,source,source_key,title_de,title_en,description,"
                "link,level,status,created,marked) VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?)",
                (SERIES, SEASON, episode, source, f"{source}-{episode}", f"Folge {episode}", "", "Text",
                 "https://source.invalid/x", level, status, marked),
            )
            sid = cur.lastrowid
        con.close()
        return sid

    def row(self, sug_id):
        return speicher.db_exec("SELECT * FROM suggestion WHERE id = ?", (sug_id,), fetch=True)[0]

    def candidate(self, source, episode):
        """Entwurf eines Vorschlags für store_suggestions, wie ihn die Quellen liefern."""
        return {
            "season": SEASON, "episode": episode, "source": source, "source_key": f"{source}-{episode}",
            "title_de": f"Folge {episode}", "title_en": "", "description": "Text", "channel": "",
            "air_date": "", "link": "https://source.invalid/x", "hint": "", "level": "hoch",
        }

    def series(self):
        return {"id": SERIES, "title": "Testserie", "tba": [], "tvdbId": 1}


class OrphanSuggestionTests(RegressionBase):
    """G: Vorschläge gelöschter Quellen sind nicht markier- und nicht ticketfähig."""

    def test_orphan_suggestion_cannot_be_marked(self):
        sug = self.add(GONE, 4)
        with self.assertRaises(SuggestionRefused) as ctx:
            suggestion_action(sug, {"aktion": ["toggle"]})
        self.assertEqual(str(ctx.exception), ORPHAN_MESSAGE)
        self.assertEqual(self.row(sug)["marked"], 0)

    def test_orphan_mark_can_still_be_removed(self):
        sug = self.add(GONE, 4, marked=1)
        suggestion_action(sug, {"aktion": ["toggle"]})
        self.assertEqual(self.row(sug)["marked"], 0)

    def test_accept_high_never_picks_orphans(self):
        orphan = self.add(GONE, 1)
        count, _, _ = accept_high(SERIES, SEASON)
        self.assertEqual(count, 0)
        self.assertEqual(self.row(orphan)["marked"], 0)
        self.assertEqual(self.row(orphan)["status"], "offen")

    def test_accept_high_uses_live_suggestion_next_to_orphan(self):
        orphan = self.add(GONE, 2)
        live = self.add(LIVE, 2)
        count, _, _ = accept_high(SERIES, SEASON)
        self.assertEqual(count, 1)
        self.assertEqual(self.row(live)["marked"], 1)
        self.assertEqual(self.row(orphan)["marked"], 0)
        self.assertEqual(self.row(orphan)["status"], "offen")

    def test_ticket_skips_orphan_marks_and_reports_them(self):
        self.add(GONE, 4, marked=1)
        self.add(LIVE, 5, marked=1)
        tid, msg = create_ticket(self.series(), SEASON, "de")
        self.assertIsNotNone(tid, msg)
        items = speicher.db_exec("SELECT episode FROM ticket_item WHERE ticket_id = ?", (tid,), fetch=True)
        self.assertEqual([r["episode"] for r in items], [5])
        self.assertIn("übersprungen", msg)

    def test_ticket_with_only_orphan_marks_creates_nothing(self):
        self.add(GONE, 4, marked=1)
        tid, msg = create_ticket(self.series(), SEASON, "de")
        self.assertIsNone(tid)
        self.assertIn("gelöschter Quellen", msg)
        self.assertEqual(speicher.db_exec("SELECT COUNT(*) AS n FROM ticket", fetch=True)[0]["n"], 0)


class SourceScopedBlockTests(RegressionBase):
    """H (Option A): Haken oder Ticket einer Quelle sperren nur Vorschläge derselben Quelle."""

    def test_new_source_gets_suggestion_despite_other_source_ticket(self):
        from speicher import store_suggestions
        a4 = self.add(LIVE, 4, marked=1)
        tid, _ = create_ticket(self.series(), SEASON, "de")
        self.assertIsNotNone(tid)
        self.assertEqual(self.row(a4)["marked"], 0)  # Ticket übernimmt die Folge, der Haken fällt weg
        store_suggestions(SERIES, OTHER, [self.candidate(OTHER, 4), self.candidate(OTHER, 5)], SEASON)
        rows = speicher.db_exec(
            "SELECT episode, status FROM suggestion WHERE series_id = ? AND source = ? ORDER BY episode",
            (SERIES, OTHER), fetch=True,
        )
        self.assertEqual([(r["episode"], r["status"]) for r in rows], [(4, "offen"), (5, "offen")])
        # Das Ticket der Quelle A bleibt unverändert
        self.assertEqual(
            speicher.db_exec("SELECT COUNT(*) AS n FROM ticket_item WHERE ticket_id = ?", (tid,), fetch=True)[0]["n"], 1,
        )

    def test_same_source_ticket_still_blocks_duplicates(self):
        from speicher import store_suggestions
        self.add(LIVE, 4, marked=1)
        create_ticket(self.series(), SEASON, "de")
        before = speicher.db_exec("SELECT COUNT(*) AS n FROM suggestion WHERE series_id=? AND source=? AND episode=4",
                                  (SERIES, LIVE), fetch=True)[0]["n"]
        store_suggestions(SERIES, LIVE, [self.candidate(LIVE, 4)], SEASON)
        after = speicher.db_exec("SELECT COUNT(*) AS n FROM suggestion WHERE series_id=? AND source=? AND episode=4",
                                 (SERIES, LIVE), fetch=True)[0]["n"]
        self.assertEqual(before, 1)
        self.assertEqual(after, 1)

    def test_same_source_mark_still_blocks_duplicates(self):
        from speicher import store_suggestions
        self.add(LIVE, 6, marked=1)
        store_suggestions(SERIES, LIVE, [self.candidate(LIVE, 6)], SEASON)
        n = speicher.db_exec("SELECT COUNT(*) AS n FROM suggestion WHERE series_id=? AND source=? AND episode=6",
                             (SERIES, LIVE), fetch=True)[0]["n"]
        self.assertEqual(n, 1)


if __name__ == "__main__":
    unittest.main()
