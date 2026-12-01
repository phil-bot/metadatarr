"""Phase 7.3: Smoke-Test des schlanken Servers. Kein Sonarr-Zugriff, kein Netz ausser localhost."""
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import server


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ServerSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"
        cls.opener = urllib.request.build_opener(NoRedirect)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def call(self, path, method="GET", body=None):
        request = urllib.request.Request(self.base + path, method=method, data=body)
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def test_health_endpoints_answer(self):
        status, _, body = self.call("/health")
        self.assertEqual((status, body), (200, b"ok"))
        status, _, body = self.call("/api/v1/health")
        self.assertEqual(status, 200)
        self.assertIn(b'"apiVersion":"v1"', body)

    def test_old_html_addresses_are_gone_without_redirect(self):
        for path in ("/", "/serien", "/tickets", "/einstellungen", "/diagnose", "/series/1",
                     "/series/1/staffel/1", "/ticket/1", "/series/1/staffel/1/bericht.csv"):
            with self.subTest(path=path):
                status, headers, _ = self.call(path)
                self.assertEqual(status, 404)
                self.assertNotIn("Location", headers)

    def test_html_form_posts_are_not_handled(self):
        status, headers, _ = self.call("/series/1/suche/mediathek", method="POST", body=b"csrf=x")
        self.assertEqual(status, 404)
        self.assertNotIn("Location", headers)

    def test_other_methods_are_refused_outside_the_api(self):
        status, headers, _ = self.call("/health", method="PUT", body=b"{}")
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("Allow"), "GET, POST")

    def test_poster_without_sonarr_config_makes_no_request(self):
        with patch.object(server, "SHOW_POSTERS", True), patch.object(server, "SONARR_URL", ""), \
                patch.object(server, "fetch_poster") as fetch:
            status, headers, _ = self.call("/poster/1")
        self.assertEqual(status, 503)
        self.assertEqual(headers.get("X-Poster-Reason"), "not-configured")
        fetch.assert_not_called()

    def test_frontend_path_is_served_or_reports_missing_build(self):
        status, _, _ = self.call("/app/")
        self.assertIn(status, (200, 503))


if __name__ == "__main__":
    unittest.main()
