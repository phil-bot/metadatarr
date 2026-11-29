"""Phase 5: Engine (Paginierung, Weiterleitungen, Zugangsdaten, Fehlerbilder).
FakeHTTP für Logik; ein lokaler Server auf 127.0.0.1 für den echten Klienten. Kein externes Netz."""
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import plugins.declarative as engine
from net.http_client import NetworkProfile, SafeHTTPClient
from plugins.declarative import DeclarativeError, run
from plugins.declarative_schema import normalize_definition

SECRET = "CANARY-7f3a9c-geheim"


def defn(url="https://api.example.test/list", fmt="json", records="$[*]", pagination=None, auth=None,
         mapping=None, limits=None, method="GET", body=None):
    base = {
        "schemaVersion": 1, "name": "Engine-Prüfung", "languages": ["de"],
        "request": {"method": method, "url": url, "query": [], "headers": [],
                    "body": body or {"type": "none", "content": ""}},
        "auth": auth or {"type": "none"}, "pagination": pagination or {"type": "none"},
        "parse": {"format": fmt, "records": records},
        "mapping": mapping or [{"field": "episode.title", "language": "de", "from": "$.name"}],
        "match": {"by": ["seasonEpisode"]},
        "limits": {"minIntervalSeconds": 0, **(limits or {})},
    }
    return normalize_definition(base)[0]


class FakeResult:
    def __init__(self, status=200, headers=None, body=b"[]"):
        self.status, self.headers, self.body = status, headers or {}, body


class FakeHTTP:
    """Zeichnet jeden Abruf auf und liefert Antworten aus einer Funktion."""

    def __init__(self, responder):
        self.responder, self.calls = responder, []

    def request(self, url, *, profile, method="GET", headers=None, body=None, follow_redirects=True):
        self.calls.append({"url": url, "method": method, "headers": dict(headers or {}), "body": body,
                           "follow_redirects": follow_redirects})
        return self.responder(url, self.calls[-1])


def json_result(payload, headers=None):
    return FakeResult(200, headers or {}, json.dumps(payload).encode("utf-8"))


def profile(source_id="decl-engine", granted=("api.example.test",), **kw):
    return NetworkProfile(source_id=source_id, granted_hosts=granted, **kw)


class PaginationTests(unittest.TestCase):
    def test_none_sends_exactly_one_request(self):
        http = FakeHTTP(lambda url, call: json_result([{"name": "A"}, {"name": "B"}]))
        result = run(defn(), http=http, profile=profile())
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(len(result["records"]), 2)
        self.assertEqual(result["pages"], 1)

    def test_page_mode_advances_until_empty_page(self):
        pages = {"1": [{"name": "A"}], "2": [{"name": "B"}]}

        def responder(url, call):
            page = parse_qs(urlsplit(url).query)["page"][0]
            self.assertEqual(parse_qs(urlsplit(url).query)["per_page"], ["10"])
            return json_result(pages.get(page, []))

        http = FakeHTTP(responder)
        result = run(defn(pagination={"type": "page", "param": "page", "start": 1, "sizeParam": "per_page",
                                      "size": 10, "maxPages": 5}), http=http, profile=profile())
        self.assertEqual([r["fields"]["episode.title"]["de"] for r in result["records"]], ["A", "B"])
        self.assertEqual(result["pages"], 3)

    def test_offset_mode_stops_on_short_page(self):
        def responder(url, call):
            offset = int(parse_qs(urlsplit(url).query)["offset"][0])
            data = {0: [{"name": "a"}, {"name": "b"}], 2: [{"name": "c"}]}
            return json_result(data.get(offset, []))

        http = FakeHTTP(responder)
        result = run(defn(pagination={"type": "offset", "param": "offset", "size": 2, "maxPages": 5}),
                     http=http, profile=profile())
        self.assertEqual(len(result["records"]), 3)
        self.assertEqual(result["pages"], 2)

    def test_cursor_follows_json_path_and_stops_on_repeated_cursor(self):
        cursors = {None: ("c1", [{"name": "A"}]), "c1": ("c1", [{"name": "B"}])}

        def responder(url, call):
            cursor = parse_qs(urlsplit(url).query).get("cursor", [None])[0]
            nxt, items = cursors[cursor]
            return json_result({"items": items, "next": nxt})

        http = FakeHTTP(responder)
        result = run(defn(records="$.items[*]", pagination={"type": "cursor", "param": "cursor",
                                                              "nextPath": "$.next", "maxPages": 9}),
                     http=http, profile=profile())
        self.assertEqual(len(result["records"]), 2)
        self.assertEqual(result["pages"], 2)

    def test_next_url_same_origin_is_followed(self):
        def responder(url, call):
            if "p=2" in url:
                return json_result({"items": [{"name": "B"}], "next": None})
            return json_result({"items": [{"name": "A"}], "next": "https://api.example.test/list?p=2"})

        http = FakeHTTP(responder)
        result = run(defn(records="$.items[*]", pagination={"type": "next-url", "nextPath": "$.next",
                                                              "maxPages": 5}),
                     http=http, profile=profile())
        self.assertEqual(len(result["records"]), 2)

    def test_next_url_to_other_origin_is_refused(self):
        def responder(url, call):
            return json_result({"items": [{"name": "A"}], "next": "https://evil.example.test/steal"})

        http = FakeHTTP(responder)
        with self.assertRaises(DeclarativeError):
            run(defn(records="$.items[*]", pagination={"type": "next-url", "nextPath": "$.next", "maxPages": 5}),
                http=http, profile=profile())
        self.assertEqual(len(http.calls), 1)

    def test_link_header_relation_next_is_followed(self):
        def responder(url, call):
            if "p=2" in url:
                return json_result([{"name": "B"}])
            return FakeResult(200, {"Content-Type": "application/json",
                                    "Link": '<https://api.example.test/list?p=2>; rel="next"'},
                              b'[{"name": "A"}]')

        http = FakeHTTP(responder)
        result = run(defn(pagination={"type": "link-header", "maxPages": 5}), http=http, profile=profile())
        self.assertEqual(len(result["records"]), 2)

    def test_max_pages_caps_endless_pagination(self):
        http = FakeHTTP(lambda url, call: json_result([{"name": "x"}]))
        result = run(defn(pagination={"type": "page", "param": "page", "start": 1, "size": 5, "maxPages": 2}),
                     http=http, profile=profile())
        self.assertEqual(result["pages"], 2)
        self.assertEqual(len(http.calls), 2)

    def test_total_record_cap_adds_warning(self):
        http = FakeHTTP(lambda url, call: json_result([{"name": str(i)} for i in range(5)]))
        with patch.object(engine, "MAX_TOTAL_RECORDS", 3):
            result = run(defn(), http=http, profile=profile())
        self.assertEqual(len(result["records"]), 3)
        self.assertTrue(result["warnings"])


class AuthAndRedirectTests(unittest.TestCase):
    def test_bearer_header_goes_to_base_origin_only(self):
        http = FakeHTTP(lambda url, call: json_result([{"name": "A"}]))
        run(defn(auth={"type": "bearer"}), http=http, profile=profile(), secret=SECRET)
        self.assertEqual(http.calls[0]["headers"]["Authorization"], "Bearer " + SECRET)

    def test_query_auth_is_appended_and_basic_is_encoded(self):
        http = FakeHTTP(lambda url, call: json_result([{"name": "A"}]))
        run(defn(auth={"type": "query", "name": "api_key"}), http=http, profile=profile(), secret=SECRET)
        self.assertEqual(parse_qs(urlsplit(http.calls[0]["url"]).query)["api_key"], [SECRET])
        http = FakeHTTP(lambda url, call: json_result([{"name": "A"}]))
        run(defn(auth={"type": "basic", "username": "nutzer"}), http=http, profile=profile(), secret=SECRET)
        self.assertTrue(http.calls[0]["headers"]["Authorization"].startswith("Basic "))

    def test_missing_secret_is_reported_without_sending(self):
        http = FakeHTTP(lambda url, call: json_result([]))
        with self.assertRaises(DeclarativeError) as ctx:
            run(defn(auth={"type": "bearer"}), http=http, profile=profile(), secret="")
        self.assertIn("Zugangsdaten", str(ctx.exception))
        self.assertEqual(http.calls, [])

    def test_cross_origin_redirect_drops_auth_header_and_query_key(self):
        def responder(url, call):
            if urlsplit(url).netloc == "api.example.test":
                return FakeResult(302, {"Location": "https://cdn.example.test/data?x=1"}, b"")
            return json_result([{"name": "B"}])

        http = FakeHTTP(responder)
        run(defn(auth={"type": "query", "name": "api_key"}), http=http, profile=profile(granted=(
            "api.example.test", "cdn.example.test")), secret=SECRET)
        second = http.calls[1]
        self.assertNotIn("api_key", second["url"])
        self.assertNotIn(SECRET, second["url"])
        self.assertNotIn("Authorization", second["headers"])
        self.assertTrue(all(call["follow_redirects"] is False for call in http.calls))

    def test_redirect_loop_stops_after_three_hops(self):
        http = FakeHTTP(lambda url, call: FakeResult(302, {"Location": url + "x"}, b""))
        with self.assertRaises(DeclarativeError):
            run(defn(), http=http, profile=profile())
        self.assertEqual(len(http.calls), 4)

    def test_303_turns_post_into_get_without_body(self):
        def responder(url, call):
            if call["method"] == "POST":
                return FakeResult(303, {"Location": "https://api.example.test/ergebnis"}, b"")
            return json_result([{"name": "A"}])

        http = FakeHTTP(responder)
        run(defn(method="POST", body={"type": "json", "content": '{"q": "x"}'}),
            http=http, profile=profile())
        self.assertEqual(http.calls[1]["method"], "GET")
        self.assertIsNone(http.calls[1]["body"])

    def test_redirect_without_location_is_an_error(self):
        http = FakeHTTP(lambda url, call: FakeResult(301, {}, b""))
        with self.assertRaises(DeclarativeError):
            run(defn(), http=http, profile=profile())

    def test_status_errors_are_mapped_without_url_or_secret(self):
        cases = {401: "zugangsdaten", 404: "nicht gefunden", 429: "begrenzt", 500: "HTTP 500"}
        for status, needle in cases.items():
            with self.subTest(status=status):
                http = FakeHTTP(lambda url, call, s=status: FakeResult(s, {}, b"geheim-antwort"))
                with self.assertRaises(DeclarativeError) as ctx:
                    run(defn(auth={"type": "bearer"}), http=http, profile=profile(), secret=SECRET)
                message = str(ctx.exception).lower()
                self.assertIn(needle.lower(), message)
                self.assertNotIn(SECRET.lower(), message)
                self.assertNotIn("api.example.test", message)
                self.assertNotIn("geheim-antwort", message)


class LocalServer:
    """Echo-Server auf 127.0.0.1. Antwortet mit dem Authorization-Header als Namen, damit der Test prüft, was ankommt."""

    def __init__(self, routes):
        self.hits = []
        hits, table = self.hits, routes

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                hits.append({"path": self.path, "auth": self.headers.get("Authorization")})
                route = table.get(urlsplit(self.path).path, table["*"])
                route(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def send(handler, status, body=b"", headers=None):
    handler.send_response(status)
    for key, value in (headers or {}).items():
        handler.send_header(key, value)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    try:
        handler.wfile.write(body)
    except OSError:
        pass  # Der Client bricht bei zu großen Antworten bewusst ab.


def echo(handler):
    auth = handler.headers.get("Authorization") or "none"
    send(handler, 200, json.dumps([{"name": auth}]).encode("utf-8"), {"Content-Type": "application/json"})


class LocalServerEngineTests(unittest.TestCase):
    def setUp(self):
        from net.http_client import SafeHTTPClient as _Client
        self.client = _Client()
        self.echo_server = LocalServer({"*": echo})
        self.addCleanup(self.echo_server.close)

    def local_profile(self, source_id="decl-local", **kw):
        base = {"granted_hosts": ("127.0.0.1",), "allow_private": True, "min_interval_seconds": 0,
                "timeout_seconds": 5}
        base.update(kw)
        return NetworkProfile(source_id=source_id, **base)

    def test_bearer_reaches_the_base_origin(self):
        url = f"http://127.0.0.1:{self.echo_server.port}/list"
        result = run(defn(url=url, auth={"type": "bearer"}), http=self.client,
                     profile=self.local_profile(source_id="decl-l1"), secret=SECRET)
        self.assertEqual(result["records"][0]["fields"]["episode.title"]["de"], "Bearer " + SECRET)

    def test_cross_origin_redirect_on_real_client_drops_secret(self):
        target = LocalServer({"*": echo})
        self.addCleanup(target.close)
        start = LocalServer({"*": lambda h: send(h, 302, b"", {"Location": f"http://127.0.0.1:{target.port}/x"})})
        self.addCleanup(start.close)
        url = f"http://127.0.0.1:{start.port}/start?api_key=nicht"
        result = run(defn(url=url, auth={"type": "bearer"}), http=self.client,
                     profile=self.local_profile(source_id="decl-l2"), secret=SECRET)
        self.assertEqual(result["records"][0]["fields"]["episode.title"]["de"], "none")
        self.assertIsNone(target.hits[0]["auth"])

    def test_redirect_to_non_granted_host_is_refused(self):
        start = LocalServer({"*": lambda h: send(h, 302, b"", {"Location": f"http://localhost:{self.echo_server.port}/x"})})
        self.addCleanup(start.close)
        url = f"http://127.0.0.1:{start.port}/start"
        with self.assertRaises(DeclarativeError):
            run(defn(url=url), http=self.client, profile=self.local_profile(source_id="decl-l3"))
        self.assertEqual(self.echo_server.hits, [])

    def test_slow_response_hits_timeout(self):
        def slow(handler):
            time.sleep(3)
            try:
                send(handler, 200, b"[]", {"Content-Type": "application/json"})
            except OSError:
                pass

        server = LocalServer({"*": slow})
        self.addCleanup(server.close)
        url = f"http://127.0.0.1:{server.port}/langsam"
        started = time.monotonic()
        with self.assertRaises(DeclarativeError):
            run(defn(url=url, limits={"timeoutSeconds": 1}), http=self.client,
                profile=self.local_profile(source_id="decl-l4"), timeout_seconds=1)
        self.assertLess(time.monotonic() - started, 2.9)

    def test_oversized_response_is_refused(self):
        big = b"[" + b'{"name": "x"},' * 200000 + b'{"name": "y"}]'
        server = LocalServer({"*": lambda h: send(h, 200, big, {"Content-Type": "application/json"})})
        self.addCleanup(server.close)
        url = f"http://127.0.0.1:{server.port}/gross"
        with self.assertRaises(DeclarativeError) as ctx:
            run(defn(url=url, limits={"maxBytes": 10_000}), http=self.client,
                profile=self.local_profile(source_id="decl-l5", max_bytes=10_000))
        self.assertIn("Quellenlimit", str(ctx.exception))
        self.assertNotIn(url, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
