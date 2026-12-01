"""tba-tickets – HTTP-Handler nach der HTML-Entfernung (Phase 7, Schritt 7.3).

Bedient nur noch: /api/v1/* (api.router), /health, /app/ (React-Build) und /poster/{id}.
Alte HTML-Adressen liefern 404 ohne Weiterleitung. Die Oberfläche liegt unter /app/.
"""
import json
import mimetypes
import re
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from api.router import dispatch as dispatch_api
from config import SHOW_POSTERS, SONARR_API_KEY, SONARR_URL
from core.poster_service import PosterFetchError
from sonarr import fetch_poster, get_data

TEXT = "text/plain; charset=utf-8"
NOT_FOUND = "Nicht gefunden. Die Oberfläche liegt unter /app/."


class Handler(BaseHTTPRequestHandler):
    server_version = "Metadatarr/0.1.0"

    def _send(self, status, body, ctype=TEXT, headers=None):
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, status, raw, ctype="application/octet-stream", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-cache")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def _send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return self._send(status, body, "application/json; charset=utf-8", {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'self'",
        })

    def _redirect(self, location):
        # Nur für /app ohne Schrägstrich. Keine HTML-Weiterleitung.
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _serve_frontend(self, request_path):
        if request_path == "/app":
            return self._redirect("/app/")
        static_root = (Path(__file__).resolve().parent / "static").resolve()
        relative = urllib.parse.unquote(request_path[len("/app/"):])
        try:
            target = (static_root / relative).resolve()
            target.relative_to(static_root)
        except (OSError, RuntimeError, ValueError):
            return self._send(404, "not found", TEXT)
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            if relative.startswith(("assets/", "brand/")):
                return self._send(404, "not found", TEXT)
            target = static_root / "index.html"
        if not target.is_file():
            return self._send(503, "frontend build not available", TEXT)
        try:
            raw = target.read_bytes()
        except OSError:
            return self._send(500, "static file could not be read", TEXT)
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        return self._send_bytes(200, raw, content_type, {"X-Content-Type-Options": "nosniff"})

    def _send_image(self, raw, ctype, headers=None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def _safe_data(self, force=False):
        try:
            return get_data(force), None
        except urllib.error.HTTPError as exc:
            return None, f"Sonarr antwortet mit HTTP {exc.code} ({exc.reason}). API-Key prüfen."
        except Exception as exc:  # noqa: BLE001 - Fehler soll sichtbar, aber ohne Geheimnisse sein
            return None, f"{type(exc).__name__}: {exc}"

    def _poster(self, sid):
        if not SHOW_POSTERS:
            return self._send(404, "kein Poster", TEXT, {"X-Poster-Reason": "disabled"})
        if not SONARR_URL or not SONARR_API_KEY:
            return self._send(503, "Sonarr ist nicht konfiguriert.", TEXT, {"X-Poster-Reason": "not-configured"})
        _, data_error = self._safe_data()
        if data_error:
            status = 504 if "Zeitlimit" in data_error else 502
            reason = "timeout" if status == 504 else "upstream-error"
            match_status = re.search(r"HTTP (\d+)", data_error)
            if match_status and int(match_status.group(1)) in (401, 403):
                reason = "auth"
            return self._send(status, "Posterquelle derzeit nicht erreichbar.", TEXT, {"X-Poster-Reason": reason})
        try:
            img = fetch_poster(sid)
        except PosterFetchError as exc:
            return self._send(exc.status, str(exc), TEXT, {"X-Poster-Reason": exc.reason})
        if img is None:
            return self._send(404, "kein Poster", TEXT, {"X-Poster-Reason": "missing"})
        return self._send_image(*img, headers={"X-Poster-Reason": "ok"})

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if dispatch_api(self, "GET", parsed.path):
            return
        if parsed.path == "/api/v1/health":
            return self._send_json(200, {"status": "ok", "service": "metadatarr", "apiVersion": "v1"})
        if parsed.path == "/health":
            return self._send(200, "ok", TEXT)
        if parsed.path == "/app" or parsed.path.startswith("/app/"):
            return self._serve_frontend(parsed.path)
        match = re.fullmatch(r"/poster/(\d+)", parsed.path)
        if match:
            return self._poster(int(match.group(1)))
        return self._send(404, NOT_FOUND, TEXT)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if dispatch_api(self, "POST", parsed.path):
            return
        return self._send(404, NOT_FOUND, TEXT)

    def _unsupported_method(self, method):
        parsed = urllib.parse.urlparse(self.path)
        if dispatch_api(self, method, parsed.path):
            return
        return self._send(405, "Methode nicht erlaubt", TEXT, {"Allow": "GET, POST"})

    def do_PUT(self):
        return self._unsupported_method("PUT")

    def do_PATCH(self):
        return self._unsupported_method("PATCH")

    def do_DELETE(self):
        return self._unsupported_method("DELETE")

    def do_OPTIONS(self):
        return self._unsupported_method("OPTIONS")
