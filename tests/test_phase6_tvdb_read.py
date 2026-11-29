"""TVDB-Lesequelle (Phase 6, Plan E.1): Mapping, Anmeldung, Cache, Drosselung, Pause und Geheimnisgrenzen.

Alle HTTP-Antworten sind Attrappen; es gibt keinen Netzzugriff.
"""
import json
import unittest
from unittest.mock import patch

from net.http_client import NetworkPolicyError, ResponseTooLarge
from plugins import tvdb_read
from plugins.registry import SOURCES
from plugins.tvdb_read import (TVDB_API_BASE, TVDBReader, TVDBReadError, TVDBReadSource,
                               status_from_lists, sync_registration)

CANARY_KEY = "CANARY-TVDB-KEY-7f3a9c1e"


class Resp:
    def __init__(self, status, payload=None, raw=None):
        self.status = status
        self.body = raw if raw is not None else json.dumps(payload).encode("utf-8")


class FakeHTTP:
    """Liefert vorbereitete Antworten oder Ausnahmen und zeichnet jede Anfrage auf."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, url, *, profile, method="GET", headers=None, body=None, follow_redirects=True):
        self.calls.append({"url": url, "method": method, "headers": dict(headers or {}), "body": body,
                           "profile": profile, "follow": follow_redirects})
        if not self.responses:
            raise AssertionError("Unerwartete zusätzliche Anfrage")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def login_ok(token="tok-ABC"):
    return Resp(200, {"status": "success", "data": {"token": token}})


def episode(name_list=None, overview_list=None):
    return Resp(200, {"data": {"nameTranslations": name_list, "overviewTranslations": overview_list}})


def make_reader(http, key=CANARY_KEY):
    clock = FakeClock()
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock.advance(seconds)

    reader = TVDBReader(http, lambda: key, clock=clock, sleep=fake_sleep)
    return reader, clock, sleeps


class StatusMappingTests(unittest.TestCase):
    def test_listed_language_is_present(self):
        result = status_from_lists({"nameTranslations": ["deu", "eng"]}, "episode.title", "de")
        self.assertEqual((result["status"], result["label"], result["reason"]), ("present", "vorhanden", "listed"))

    def test_unlisted_language_is_missing(self):
        result = status_from_lists({"nameTranslations": ["eng"]}, "episode.title", "de")
        self.assertEqual((result["status"], result["reason"]), ("missing", "not-listed"))

    def test_comma_joined_list_items_are_split(self):
        result = status_from_lists({"nameTranslations": ["eng,deu,spa"]}, "episode.title", "de")
        self.assertEqual(result["status"], "present")
        self.assertEqual(status_from_lists({"nameTranslations": ["eng,fra"]}, "episode.title", "de")["status"], "missing")

    def test_absent_list_is_unknown_not_missing(self):
        result = status_from_lists({}, "episode.overview", "en")
        self.assertEqual((result["status"], result["reason"]), ("unknown", "missing-list"))

    def test_malformed_lists_are_unknown(self):
        for data in ({"nameTranslations": "deu"}, {"nameTranslations": [1]}, ["deu"], None):
            with self.subTest(data=data):
                self.assertEqual(status_from_lists(data, "episode.title", "de")["status"], "unknown")

    def test_unmapped_language_or_field_is_unknown(self):
        self.assertEqual(status_from_lists({"nameTranslations": ["fra"]}, "episode.title", "fr")["reason"],
                         "language-not-mapped")
        self.assertEqual(status_from_lists({"nameTranslations": ["deu"]}, "episode.season", "de")["reason"],
                         "field-not-mapped")


class ReaderRequestTests(unittest.TestCase):
    def test_login_then_bearer_request_uses_restricted_profile(self):
        http = FakeHTTP(login_ok("tok-ABC"), episode(["deu"], []))
        reader, _, _ = make_reader(http)
        reader.episode_lists(42)
        login, get = http.calls
        self.assertEqual((login["method"], login["url"]), ("POST", TVDB_API_BASE + "/login"))
        self.assertEqual(json.loads(login["body"]), {"apikey": CANARY_KEY})
        self.assertNotIn("Authorization", login["headers"])
        self.assertEqual((get["method"], get["url"]), ("GET", TVDB_API_BASE + "/episodes/42/extended"))
        self.assertEqual(get["headers"]["Authorization"], "Bearer tok-ABC")
        self.assertFalse(get["follow"])
        profile = get["profile"]
        self.assertEqual(profile.granted_hosts, ("api4.thetvdb.com",))
        self.assertEqual(profile.max_redirects, 0)
        self.assertFalse(profile.allow_private)

    def test_cache_hit_avoids_second_request(self):
        http = FakeHTTP(login_ok(), episode(["deu"], []))
        reader, _, _ = make_reader(http)
        first = reader.episode_lists(42)
        second = reader.episode_lists(42)
        self.assertEqual(first, second)
        self.assertEqual(len(http.calls), 2)

    def test_cache_entry_expires_after_ttl(self):
        http = FakeHTTP(login_ok(), episode(["deu"], []), episode(["deu", "eng"], []))
        reader, clock, _ = make_reader(http)
        reader.episode_lists(42)
        clock.advance(tvdb_read.CACHE_TTL_SECONDS + 1)
        refreshed = reader.episode_lists(42)
        self.assertEqual(refreshed["nameTranslations"], ["deu", "eng"])
        self.assertEqual(len(http.calls), 3)

    def test_cache_is_bounded(self):
        http = FakeHTTP(login_ok(), episode([], []), episode([], []), episode([], []))
        reader, _, _ = make_reader(http)
        with patch.object(tvdb_read, "CACHE_MAX_ENTRIES", 2):
            for episode_id in (1, 2, 3):
                reader.episode_lists(episode_id)
        self.assertEqual(len(reader._cache), 2)
        self.assertNotIn(1, reader._cache)

    def test_errors_are_never_cached(self):
        http = FakeHTTP(login_ok(), Resp(404, {"status": "failure"}), episode(["deu"], []))
        reader, _, _ = make_reader(http)
        with self.assertRaises(TVDBReadError) as ctx:
            reader.episode_lists(42)
        self.assertEqual(ctx.exception.reason, "not-found")
        self.assertEqual(reader.episode_lists(42)["nameTranslations"], ["deu"])

    def test_unauthorized_triggers_single_relogin(self):
        http = FakeHTTP(login_ok("tok-1"), Resp(401, {"status": "failure"}), login_ok("tok-2"),
                        episode(["deu"], []))
        reader, _, _ = make_reader(http)
        reader.episode_lists(42)
        self.assertEqual(http.calls[-1]["headers"]["Authorization"], "Bearer tok-2")
        self.assertEqual(len(http.calls), 4)

    def test_missing_key_sends_no_request(self):
        http = FakeHTTP()
        reader, _, _ = make_reader(http, key="")
        with self.assertRaises(TVDBReadError) as ctx:
            reader.episode_lists(42)
        self.assertEqual(ctx.exception.reason, "no-key")
        self.assertEqual(http.calls, [])

    def test_invalid_episode_id_is_rejected_locally(self):
        http = FakeHTTP()
        reader, _, _ = make_reader(http)
        for bad in (True, "1", 0, -4, None):
            with self.subTest(value=bad), self.assertRaises(TVDBReadError) as ctx:
                reader.episode_lists(bad)
            self.assertEqual(ctx.exception.reason, "invalid-id")
        self.assertEqual(http.calls, [])

    def test_login_failure_reports_reason_without_secret(self):
        http = FakeHTTP(Resp(401, {"status": "failure", "message": "bad key"}))
        reader, _, _ = make_reader(http)
        with self.assertRaises(TVDBReadError) as ctx:
            reader.episode_lists(42)
        self.assertEqual(ctx.exception.reason, "login-failed")
        self.assertNotIn(CANARY_KEY, str(ctx.exception))

    def test_login_without_token_is_malformed(self):
        http = FakeHTTP(Resp(200, {"status": "success", "data": {}}))
        reader, _, _ = make_reader(http)
        with self.assertRaises(TVDBReadError) as ctx:
            reader.episode_lists(42)
        self.assertEqual(ctx.exception.reason, "login-malformed")

    def test_non_json_body_is_malformed(self):
        http = FakeHTTP(login_ok(), Resp(200, raw=b"<html>Wartung</html>"))
        reader, _, _ = make_reader(http)
        with self.assertRaises(TVDBReadError) as ctx:
            reader.episode_lists(42)
        self.assertEqual(ctx.exception.reason, "malformed")

    def test_pacing_waits_between_requests(self):
        http = FakeHTTP(login_ok(), episode([], []), episode([], []))
        reader, _, sleeps = make_reader(http)
        reader.episode_lists(1)
        reader.episode_lists(2)
        self.assertEqual(sleeps, [1.0, 1.0])

    def test_too_large_and_timeout_map_to_reasons(self):
        http = FakeHTTP(login_ok(), ResponseTooLarge("zu groß"))
        reader, _, _ = make_reader(http)
        with self.assertRaises(TVDBReadError) as ctx:
            reader.episode_lists(1)
        self.assertEqual(ctx.exception.reason, "too-large")
        http = FakeHTTP(login_ok(), TimeoutError())
        reader, _, _ = make_reader(http)
        with self.assertRaises(TVDBReadError) as ctx:
            reader.episode_lists(1)
        self.assertEqual(ctx.exception.reason, "timeout")

    def test_policy_violation_maps_to_policy_reason(self):
        http = FakeHTTP(login_ok(), NetworkPolicyError("verboten"))
        reader, _, _ = make_reader(http)
        with self.assertRaises(TVDBReadError) as ctx:
            reader.episode_lists(1)
        self.assertEqual(ctx.exception.reason, "policy")


class ReaderFailureTests(unittest.TestCase):
    def test_three_server_errors_pause_then_resume_after_window(self):
        http = FakeHTTP(login_ok(), Resp(500, {}), Resp(500, {}), Resp(500, {}), episode(["deu"], []))
        reader, clock, _ = make_reader(http)
        for episode_id in (1, 2, 3):
            with self.assertRaises(TVDBReadError):
                reader.episode_lists(episode_id)
        calls_before_pause = len(http.calls)
        with self.assertRaises(TVDBReadError) as ctx:
            reader.episode_lists(4)
        self.assertEqual(ctx.exception.reason, "paused")
        self.assertEqual(len(http.calls), calls_before_pause)
        clock.advance(tvdb_read.PAUSE_SECONDS + 1)
        self.assertEqual(reader.episode_lists(5)["nameTranslations"], ["deu"])

    def test_successful_response_resets_failure_counter(self):
        http = FakeHTTP(login_ok(), Resp(500, {}), Resp(500, {}), episode([], []), Resp(500, {}), Resp(500, {}))
        reader, _, _ = make_reader(http)
        for episode_id in (1, 2):
            with self.assertRaises(TVDBReadError):
                reader.episode_lists(episode_id)
        reader.episode_lists(3)
        for episode_id in (4, 5):
            with self.assertRaises(TVDBReadError) as ctx:
                reader.episode_lists(episode_id)
            self.assertNotEqual(ctx.exception.reason, "paused")

    def test_statuses_report_unknown_with_reason_on_failure(self):
        http = FakeHTTP(login_ok(), TimeoutError())
        reader, _, _ = make_reader(http)
        result = reader.statuses(1)
        self.assertEqual(result["episode.title"]["de"]["status"], "unknown")
        self.assertEqual(result["episode.overview"]["en"]["reason"], "timeout")

    def test_statuses_map_each_field_and_language(self):
        http = FakeHTTP(login_ok(), episode(["deu"], ["eng"]))
        reader, _, _ = make_reader(http)
        result = reader.statuses(1)
        self.assertEqual(result["episode.title"]["de"]["status"], "present")
        self.assertEqual(result["episode.title"]["en"]["status"], "missing")
        self.assertEqual(result["episode.overview"]["de"]["status"], "missing")
        self.assertEqual(result["episode.overview"]["en"]["status"], "present")

    def test_output_never_contains_key_or_token(self):
        http = FakeHTTP(login_ok("TOKEN-SECRET-Q9"), episode(["deu"], ["eng"]))
        reader, _, _ = make_reader(http)
        dumped = json.dumps(reader.statuses(1))
        self.assertNotIn(CANARY_KEY, dumped)
        self.assertNotIn("TOKEN-SECRET-Q9", dumped)


class SourceRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(self._unregister)

    def _unregister(self):
        if SOURCES.get("tvdb") is not None:
            SOURCES.unregister("tvdb")

    def test_registered_only_when_enabled_and_key_configured(self):
        sync_registration(True, False)
        self.assertIsNone(SOURCES.get("tvdb"))
        sync_registration(False, True)
        self.assertIsNone(SOURCES.get("tvdb"))
        sync_registration(True, True)
        self.assertIs(SOURCES.get("tvdb"), TVDBReadSource)
        sync_registration(False, True)
        self.assertIsNone(SOURCES.get("tvdb"))

    def test_read_source_has_no_candidates_and_no_nightly_run(self):
        self.assertFalse(TVDBReadSource.nightly_capable)
        self.assertEqual(TVDBReadSource().fetch(None, {"title": "x"}), [])

    def test_profile_grants_only_the_tvdb_api_host(self):
        profile = TVDBReader.profile()
        self.assertEqual(profile.granted_hosts, ("api4.thetvdb.com",))
        self.assertEqual(profile.max_redirects, 0)


if __name__ == "__main__":
    unittest.main()
