"""TVDB-Lesequelle (API v4, nur lesend, Phase 6, Plan E.1).

Liest je Folge die Listen nameTranslations und overviewTranslations und leitet daraus den Status je
Zielsprache ab: vorhanden, fehlt oder nicht prüfbar. Die Quelle liefert keine Textwerte und kann nicht
schreiben. Host und Pfade stammen aus der OpenAPI-Spezifikation 4.7.10 (servers: https://api4.thetvdb.com/v4,
POST /login mit apikey, Antwort data.token, Bearer-Authentifizierung, GET /episodes/{id}/extended).
Der Schlüssel kommt aus der Umgebung (TVDB_API_KEY) und erscheint nie in Antworten, Logs oder Fehlern.
"""
import json
import threading
import time
from collections import OrderedDict

from config import USER_AGENT
from net.http_client import HTTPClientError, NetworkPolicyError, NetworkProfile, ResponseTooLarge
from net.redaction import REDACTOR
from plugins.registry import SOURCES, SourcePlugin, register_source, ACTIONS

SOURCE_ID = "tvdb"
TVDB_HOST = "api4.thetvdb.com"
TVDB_API_BASE = "https://api4.thetvdb.com/v4"
LANGUAGE_CODES = {"de": "deu", "en": "eng"}  # dreistellige TVDB-Sprachcodes
FIELD_LISTS = {"episode.title": "nameTranslations", "episode.overview": "overviewTranslations"}

PRESENT, MISSING, UNKNOWN = "present", "missing", "unknown"
LABELS = {PRESENT: "vorhanden", MISSING: "fehlt", UNKNOWN: "nicht prüfbar"}

CACHE_TTL_SECONDS = 6 * 3600
CACHE_MAX_ENTRIES = 5000
MIN_INTERVAL_SECONDS = 1.0
TIMEOUT_SECONDS = 15.0
MAX_BYTES = 512_000
FAILURE_LIMIT = 3
PAUSE_SECONDS = 120.0
TOKEN_LIFETIME_SECONDS = 25 * 24 * 3600  # Token gilt laut Spezifikation einen Monat; vorher erneuern


def status_entry(status, reason):
    return {"status": status, "label": LABELS[status], "reason": reason}


def status_from_lists(data, field_key, language):
    """Reine Abbildung der TVDB-Übersetzungslisten auf den Status (kein Netzzugriff)."""
    code = LANGUAGE_CODES.get(language)
    list_key = FIELD_LISTS.get(field_key)
    if code is None:
        return status_entry(UNKNOWN, "language-not-mapped")
    if list_key is None:
        return status_entry(UNKNOWN, "field-not-mapped")
    if not isinstance(data, dict):
        return status_entry(UNKNOWN, "malformed")
    values = data.get(list_key)
    if values is None:
        return status_entry(UNKNOWN, "missing-list")
    if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
        return status_entry(UNKNOWN, "malformed")
    # TVDB liefert gelegentlich mehrere Codes in einem Listenelement ("eng,deu,..."); jeder Teil zählt.
    listed = {part.strip() for item in values for part in item.split(",")}
    if code in listed:
        return status_entry(PRESENT, "listed")
    return status_entry(MISSING, "not-listed")


class TVDBReadError(Exception):
    """Lesefehler mit kurzem, geheimnisfreiem Grund."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _parse_object(response):
    try:
        payload = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise TVDBReadError("malformed")
    if not isinstance(payload, dict):
        raise TVDBReadError("malformed")
    return payload


class TVDBReader:
    """Serialisierter, gedrosselter und zwischengespeicherter Lesezugriff auf die TVDB-API v4."""

    def __init__(self, http, key_provider, *, clock=time.monotonic, sleep=time.sleep):
        self._http = http
        self._key_provider = key_provider
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()  # eine Anfrage gleichzeitig
        self._token = ""
        self._token_until = 0.0
        self._cache = OrderedDict()
        self._last_request = None
        self._failures = 0
        self._paused_until = 0.0

    @staticmethod
    def profile():
        return NetworkProfile(source_id=SOURCE_ID, granted_hosts=(TVDB_HOST,), allow_external=True,
                              allow_private=False, timeout_seconds=TIMEOUT_SECONDS,
                              connect_timeout_seconds=5.0, max_bytes=MAX_BYTES,
                              min_interval_seconds=MIN_INTERVAL_SECONDS, max_redirects=0)

    def _pace(self):
        if self._last_request is not None:
            wait = MIN_INTERVAL_SECONDS - (self._clock() - self._last_request)
            if wait > 0:
                self._sleep(wait)
        self._last_request = self._clock()

    def _note_failure(self):
        self._failures += 1
        if self._failures >= FAILURE_LIMIT:
            self._paused_until = self._clock() + PAUSE_SECONDS
            self._failures = 0

    def _send(self, method, path, payload=None, auth=True):
        if self._clock() < self._paused_until:
            raise TVDBReadError("paused")
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        if auth:
            headers["Authorization"] = "Bearer " + self._token
        self._pace()
        try:
            response = self._http.request(TVDB_API_BASE + path, profile=self.profile(), method=method,
                                          headers=headers, body=body, follow_redirects=False)
        except NetworkPolicyError:
            self._note_failure()
            raise TVDBReadError("policy")
        except ResponseTooLarge:
            self._note_failure()
            raise TVDBReadError("too-large")
        except TimeoutError:
            self._note_failure()
            raise TVDBReadError("timeout")
        except (HTTPClientError, OSError):
            self._note_failure()
            raise TVDBReadError("unavailable")
        if response.status >= 500 or response.status == 429:
            self._note_failure()
        else:
            self._failures = 0
        return response

    def _login(self):
        key = self._key_provider()
        if not key:
            raise TVDBReadError("no-key")
        REDACTOR.register(key)
        response = self._send("POST", "/login", {"apikey": key}, auth=False)
        if response.status != 200:
            raise TVDBReadError("login-failed")
        token = _parse_object(response).get("data", {})
        token = token.get("token") if isinstance(token, dict) else None
        if not isinstance(token, str) or not token:
            raise TVDBReadError("login-malformed")
        REDACTOR.register(token)
        self._token = token
        self._token_until = self._clock() + TOKEN_LIFETIME_SECONDS

    def _episode_lists(self, episode_id):
        if not self._token or self._clock() >= self._token_until:
            self._login()
        path = f"/episodes/{episode_id}/extended"
        response = self._send("GET", path)
        if response.status == 401:
            self._token = ""
            self._login()
            response = self._send("GET", path)
        if response.status == 404:
            raise TVDBReadError("not-found")
        if response.status != 200:
            raise TVDBReadError(f"http-{response.status}")
        data = _parse_object(response).get("data")
        if not isinstance(data, dict):
            raise TVDBReadError("malformed")
        return {key: data.get(key) for key in FIELD_LISTS.values()}

    def _cache_get(self, key):
        item = self._cache.get(key)
        if item is None:
            return None
        expires, value = item
        if self._clock() >= expires:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return value

    def _cache_put(self, key, value):
        self._cache[key] = (self._clock() + CACHE_TTL_SECONDS, value)
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_MAX_ENTRIES:
            self._cache.popitem(last=False)

    def episode_lists(self, episode_id):
        """Übersetzungslisten einer Folge. Erfolgreiche Antworten werden zwischengespeichert, Fehler nie."""
        if not isinstance(episode_id, int) or isinstance(episode_id, bool) or episode_id <= 0:
            raise TVDBReadError("invalid-id")
        if not self._key_provider():
            raise TVDBReadError("no-key")
        with self._lock:
            cached = self._cache_get(episode_id)
            if cached is not None:
                return cached
            data = self._episode_lists(episode_id)
            self._cache_put(episode_id, data)
            return data

    def statuses(self, episode_id, languages=("de", "en"), fields=tuple(FIELD_LISTS)):
        """Status je Feld und Sprache für eine Folge; Fehler werden zu „nicht prüfbar“ mit Grund."""
        try:
            data, reason = self.episode_lists(episode_id), None
        except TVDBReadError as exc:
            data, reason = None, exc.reason
        result = {}
        for field in fields:
            result[field] = {}
            for language in languages:
                if reason is not None:
                    result[field][language] = status_entry(UNKNOWN, reason)
                else:
                    result[field][language] = status_from_lists(data, field, language)
        return result


class TVDBReadSource(SourcePlugin):
    """Lesequelle ohne Kandidatenwerte: Die Suche und der Nachtlauf verwenden sie nicht."""
    key = SOURCE_ID
    label = "TVDB (lesend, API v4)"
    languages = ("de", "en")
    fields = tuple(FIELD_LISTS)
    nightly_capable = False

    def fetch(self, ctx, query):
        return []


def sync_registration(enabled, key_configured):
    """Nur registriert, wenn aktiviert UND ein Schlüssel konfiguriert ist (Plan E.1)."""
    if enabled and key_configured:
        if SOURCES.get(SOURCE_ID) is None:
            register_source(TVDBReadSource)
    elif SOURCES.get(SOURCE_ID) is not None:
        SOURCES.unregister(SOURCE_ID)


def is_registered_as_action(key):
    return ACTIONS.get(key) is not None


_READER = None
_READER_LOCK = threading.Lock()


def tvdb_key_provider():
    from plugins.sources import ScopedSourceSecrets
    return ScopedSourceSecrets(SOURCE_ID).get("api_key")


def get_reader(http=None):
    global _READER
    with _READER_LOCK:
        if _READER is None:
            from quellen import SAFE_HTTP
            _READER = TVDBReader(http or SAFE_HTTP, tvdb_key_provider)
        return _READER
