"""Phase 5: Netzwerkschutz des geschützten Klienten für deklarative Quellen.
Auflösung über Stub-Resolver (kein echtes DNS). Der Rebinding-Test nutzt einen lokalen Server auf 127.0.0.1."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from net.http_client import NetworkPolicyError, NetworkProfile, SafeHTTPClient


def stub_resolver(mapping, calls):
    """Liefert je Host die gesetzten Adressen. Mehrere Adressen pro Host sind eine Liste."""
    def resolve(host, port, type=None):
        calls.append(host)
        addresses = mapping[host]
        if not isinstance(addresses, list):
            addresses = [addresses]
        return [(2 if ":" not in a else 10, 1, 6, "", (a, port)) for a in addresses]
    return resolve


def profile(**kw):
    base = {"source_id": "decl-net", "granted_hosts": ("api.example.test",)}
    base.update(kw)
    return NetworkProfile(**base)


class TargetPolicyTests(unittest.TestCase):
    def check(self, address, expect_ok, **kw):
        calls = []
        client = SafeHTTPClient(resolver=stub_resolver({"api.example.test": address}, calls))
        url = "https://api.example.test/x"
        if expect_ok:
            parsed, host, port, addresses = client._validate(url, profile(**kw))
            self.assertTrue(addresses)
        else:
            with self.assertRaises(NetworkPolicyError):
                client._validate(url, profile(**kw))

    def test_public_target_needs_allow_external(self):
        self.check("8.8.8.8", expect_ok=False)
        self.check("8.8.8.8", expect_ok=True, allow_external=True)

    def test_private_and_loopback_need_allow_private(self):
        for address in ("10.0.0.5", "192.168.1.9", "172.16.4.4", "127.0.0.1"):
            with self.subTest(address=address):
                self.check(address, expect_ok=False, allow_external=True)
                self.check(address, expect_ok=True, allow_private=True)

    def test_metadata_endpoint_is_always_blocked(self):
        self.check("169.254.169.254", expect_ok=False, allow_external=True, allow_private=True)

    def test_link_local_and_reserved_are_always_blocked(self):
        for address in ("169.254.10.10", "fe80::1", "0.0.0.0", "224.0.0.1"):
            with self.subTest(address=address):
                self.check(address, expect_ok=False, allow_external=True, allow_private=True)

    def test_ipv6_private_needs_allow_private(self):
        self.check("fd00::1", expect_ok=False, allow_external=True)
        self.check("fd00::1", expect_ok=True, allow_private=True)

    def test_ipv4_mapped_ipv6_is_unwrapped(self):
        self.check("::ffff:10.0.0.5", expect_ok=False, allow_external=True)
        self.check("::ffff:169.254.169.254", expect_ok=False, allow_external=True, allow_private=True)

    def test_nat64_and_6to4_embedded_targets_are_checked(self):
        self.check("64:ff9b::a00:5", expect_ok=False, allow_external=True)
        self.check("64:ff9b::a9fe:a9fe", expect_ok=False, allow_external=True, allow_private=True)
        self.check("2002:a9fe:a9fe::1", expect_ok=False, allow_external=True, allow_private=True)

    def test_one_forbidden_address_blocks_the_whole_host(self):
        calls = []
        client = SafeHTTPClient(resolver=stub_resolver({"api.example.test": ["8.8.8.8", "10.0.0.5"]}, calls))
        with self.assertRaises(NetworkPolicyError):
            client._validate("https://api.example.test/x", profile(allow_external=True))

    def test_host_not_in_grant_is_refused_before_resolution(self):
        calls = []
        client = SafeHTTPClient(resolver=stub_resolver({"evil.example": "8.8.8.8"}, calls))
        with self.assertRaises(NetworkPolicyError):
            client._validate("https://evil.example/x", profile(allow_external=True))
        self.assertEqual(calls, [])

    def test_profile_without_source_id_is_refused(self):
        client = SafeHTTPClient(resolver=stub_resolver({"api.example.test": "8.8.8.8"}, []))
        with self.assertRaises(NetworkPolicyError):
            client._validate("https://api.example.test/x", NetworkProfile(source_id="", granted_hosts=("api.example.test",),
                                                                         allow_external=True))


class RebindingTests(unittest.TestCase):
    def setUp(self):
        self.hits = []
        hits = self.hits

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                hits.append(self.path)
                if self.path == "/erst":
                    self.send_response(302)
                    self.send_header("Location", f"http://rebind.test:{self.server.server_address[1]}/zweit")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self._close)

    def _close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_address_is_resolved_once_and_connection_is_pinned(self):
        calls = []
        # Erste Auflösung: lokaler Testserver. Jede weitere Auflösung würde Metadaten liefern.
        answers = iter([["127.0.0.1"], ["169.254.169.254"], ["169.254.169.254"]])

        def resolver(host, port, type=None):
            calls.append(host)
            return [(2, 1, 6, "", (a, port)) for a in next(answers)]

        client = SafeHTTPClient(resolver=resolver)
        prof = NetworkProfile(source_id="decl-rebind", granted_hosts=("rebind.test",), allow_private=True,
                              min_interval_seconds=0, timeout_seconds=5)
        result = client.request(f"http://rebind.test:{self.port}/direkt", profile=prof)
        self.assertEqual(result.status, 200)
        self.assertEqual(calls, ["rebind.test"])
        self.assertEqual(self.hits, ["/direkt"])

    def test_redirect_hop_is_validated_again_and_rebinding_is_blocked(self):
        calls = []
        answers = iter([["127.0.0.1"], ["169.254.169.254"]])

        def resolver(host, port, type=None):
            calls.append(host)
            return [(2, 1, 6, "", (a, port)) for a in next(answers)]

        client = SafeHTTPClient(resolver=resolver)
        prof = NetworkProfile(source_id="decl-rebind2", granted_hosts=("rebind.test",), allow_private=True,
                              min_interval_seconds=0, timeout_seconds=5)
        with self.assertRaises(NetworkPolicyError):
            client.request(f"http://rebind.test:{self.port}/erst", profile=prof)
        self.assertEqual(self.hits, ["/erst"])
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
