"""Quellen-Editor und Verwaltung deklarativer Quellen (F.5, F.2, G.1).

Test und Vorschau speichern nichts und lösen keine Aktion aus. Netzfreigaben entstehen nur beim Aktivieren
und sind je Quelle getrennt. Geheimnisse liegen nur im SecretStore; die API meldet nur configured true/false.
"""
import json
import re
import secrets as pysecrets
import time

import speicher
from core import audit
from net.http_client import HTTPClientError, NetworkProfile
from net.redaction import REDACTOR
from net.secrets import SecretStore, SecretStoreError
from plugins.declarative import DeclarativeError, link_for, run
from plugins.declarative_parse import ParseError
from plugins.declarative_schema import (AUTH_TYPES, BODY_TYPES, DEFAULT_LIMITS, LANGUAGES, LIMIT_BOUNDS,
                                        MAPPING_FIELDS, MATCH_BY, MAX_PAGES_HARD, MAX_RECORDS_PER_PAGE,
                                        MAX_TOTAL_RECORDS, METHODS, PAGINATION_TYPES, PARAM_TRANSFORMS,
                                        PARSE_FORMATS, PLACEHOLDERS, PREVIEW_RECORDS, SCHEMA_VERSION,
                                        SIMPLE_TRANSFORMS, DefinitionError, normalize_definition,
                                        placeholder_values, request_host)

_ID = r"(decl-[a-z0-9-]{5,64})"
EXPORT_FORMAT = "metadatarr-source"
MAX_DEFINITION_CHARS = 64_000
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class _Bad(Exception):
    def __init__(self, status, code, detail):
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


def _reply(handler, status, payload):
    from api import phase3
    return phase3._reply(handler, status, payload)  # gleicher Header-Satz und Redaktion wie die übrige API


def _store():
    return SecretStore(db_path=speicher.DB_PATH)


def _row(source_id):
    rows = speicher.db_exec("SELECT * FROM source_config WHERE id=? AND kind='declarative'", (source_id,), fetch=True)
    if not rows:
        raise _Bad(404, "source_not_found", "Deklarative Quelle nicht gefunden.")
    return rows[0]


def credentials_ok(source_id):
    """true, wenn keine Zugangsdaten nötig sind oder der Geheimnisspeicher sie enthält."""
    try:
        definition, _w = normalize_definition(json.loads(speicher.db_exec(
            "SELECT definition_json FROM source_config WHERE id=?", (source_id,), fetch=True)[0]["definition_json"]))
    except (IndexError, ValueError, DefinitionError):
        return False
    return definition["auth"]["type"] == "none" or secret_configured(source_id)


def secret_configured(source_id):
    """Nur true/false. Der Wert verlässt den SecretStore nie."""
    try:
        return _store().configured("source", source_id, "auth")
    except Exception:
        return False


def is_declarative(source_id):
    rows = speicher.db_exec("SELECT kind FROM source_config WHERE id=?", (source_id,), fetch=True)
    return bool(rows and rows[0]["kind"] == "declarative")


def _definition_of(body, key="definition"):
    if not isinstance(body, dict) or key not in body:
        raise _Bad(400, "invalid_request", "Erwartet wird ein Feld definition mit der Quellendefinition.")
    raw = body[key]
    if len(json.dumps(raw, ensure_ascii=False)) > MAX_DEFINITION_CHARS:
        raise _Bad(413, "definition_too_large", "Die Definition ist zu groß (Grenze 64 000 Zeichen).")
    try:
        return normalize_definition(raw)
    except DefinitionError as cause:
        raise _Bad(400, "definition_invalid", str(cause)) from None


def _new_id(name):
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:24].strip("-") or "quelle"
    return f"decl-{slug}-{pysecrets.token_hex(3)}"


def _summary(definition):
    return {"name": definition["name"], "host": request_host(definition),
            "format": definition["parse"]["format"], "authType": definition["auth"]["type"]}


def _editor_view(source_id):
    row = _row(source_id)
    definition, warnings = normalize_definition(json.loads(row["definition_json"]))
    granted = json.loads(row["granted_hosts_json"] or "[]")
    return {
        "id": source_id,
        "name": row["name"],
        "enabled": bool(row["enabled"]),
        "definition": definition,
        "warnings": warnings,
        "grants": {"allowExternal": bool(row["allow_external"]), "allowPrivate": bool(row["allow_private"]),
                   "hosts": granted, "host": request_host(definition)},
        # Schlüssel heißt bewusst nicht "secret": der Redaktor würde dessen Wert sonst maskieren.
        "secretStatus": {"slot": "auth", "required": definition["auth"]["type"] != "none",
                         "configured": secret_configured(source_id)},
        "writesExternal": False,
    }


def _sample(raw):
    raw = raw if isinstance(raw, dict) else {}
    series = raw.get("series") if isinstance(raw.get("series"), dict) else {}
    title = series.get("title", "Beispielserie")
    if not isinstance(title, str) or len(title) > 200 or _CONTROL.search(title):
        raise _Bad(400, "invalid_sample", "Serientitel im Beispiel ist ungültig.")
    for key in ("year", "tvdbId", "season", "episode"):
        value = series.get(key) if key in ("year", "tvdbId") else raw.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise _Bad(400, "invalid_sample", f"{key} im Beispiel muss eine nichtnegative Ganzzahl oder leer sein.")
    air = raw.get("airDate") or ""
    if not isinstance(air, str) or (air and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", air)):
        raise _Bad(400, "invalid_sample", "airDate im Beispiel muss YYYY-MM-DD sein.")
    language = raw.get("language") or LANGUAGES[0]
    if language not in LANGUAGES:
        raise _Bad(400, "invalid_sample", "language im Beispiel muss de oder en sein.")
    return placeholder_values({"title": title, "year": series.get("year"), "tvdbId": series.get("tvdbId")},
                              season=raw.get("season"), episode=raw.get("episode"), air_date=air,
                              language=language)


def _clean(value, limit=300):
    text = _CONTROL.sub("", str(value))
    return REDACTOR.redact_text(text[:limit])


def _resolve_secret(definition, body, source_id):
    if definition["auth"]["type"] == "none":
        return ""
    draft = body.get("secret")
    if isinstance(draft, str) and draft:
        REDACTOR.register(draft)
        return draft
    if source_id:
        try:
            stored = _store().get("source", source_id, "auth")
        except SecretStoreError:
            raise _Bad(409, "secret_store_locked", "Der Geheimnisspeicher ist gesperrt; der Test kann nicht laufen.") from None
        if stored:
            return stored
    raise _Bad(409, "credentials_missing", "Für den Test fehlen die Zugangsdaten.")


def _probe(body, mode):
    if not isinstance(body, dict):
        raise _Bad(400, "invalid_request", "JSON-Objekt erwartet.")
    allowed = {"definition", "sourceId", "secret", "confirmHost", "allowExternal", "allowPrivate", "sample"}
    if set(body) - allowed:
        raise _Bad(400, "invalid_request", "Unbekannte Felder im Testaufruf.")
    definition, warnings = _definition_of(body)
    host = request_host(definition)
    if body.get("confirmHost") != host:
        raise _Bad(400, "confirm_host_required", f"Bitte den Host der Anfrage bestätigen: {host}.")
    for key in ("allowExternal", "allowPrivate"):
        if body.get(key) not in (None, True, False):
            raise _Bad(400, "invalid_request", f"{key} muss true oder false sein.")
    source_id = body.get("sourceId")
    if source_id is not None:
        if not isinstance(source_id, str) or not re.fullmatch(_ID, source_id):
            raise _Bad(400, "invalid_request", "sourceId ist ungültig.")
        _row(source_id)
    secret = _resolve_secret(definition, body, source_id)
    values = _sample(body.get("sample"))
    limits = definition["limits"]
    profile = NetworkProfile(
        source_id="probe", granted_hosts=(host,), allow_external=bool(body.get("allowExternal")),
        allow_private=bool(body.get("allowPrivate")), timeout_seconds=float(limits["timeoutSeconds"]),
        max_bytes=int(limits["maxBytes"]), min_interval_seconds=float(limits["minIntervalSeconds"]),
    )
    from plugins.sources import _SOURCE_HTTP
    try:
        result = run(definition, http=_SOURCE_HTTP, profile=profile, secret=secret, values=values)
    except (DeclarativeError, HTTPClientError, ParseError) as cause:
        return {"ok": False, "message": _clean(cause), "warnings": warnings, "writesExternal": False}
    base = {"ok": True, "writesExternal": False, "warnings": warnings + result["warnings"]}
    if mode == "test":
        return {**base, "httpStatus": result["status"], "durationMs": result["durationMs"],
                "bytes": result["bytes"], "pages": result["pages"],
                "headers": {k: _clean(v, 200) for k, v in list(result["headers"].items())[:12]}}
    mapped = {}
    for record in result["records"]:
        for field, langs in record["fields"].items():
            for lang in langs:
                key = f"{field}/{lang}"
                mapped[key] = mapped.get(key, 0) + 1
    return {**base, "recordsFound": len(result["records"]), "previewLimit": PREVIEW_RECORDS,
            "records": [{"index": r["index"],
                         "fields": {f: {lg: _clean(v) for lg, v in langs.items()} for f, langs in r["fields"].items()},
                         "match": {k: _clean(v, 40) for k, v in r["match"].items()}}
                        for r in result["records"][:PREVIEW_RECORDS]],
            "fieldHints": [_clean(h, 120) for h in result["fieldHints"]],
            "fieldsMapped": mapped}


def _validate(body):
    try:
        definition, warnings = _definition_of(body)
        return {"valid": True, "warnings": warnings, "summary": _summary(definition)}
    except _Bad as cause:
        return {"valid": False, "message": cause.detail}


def _create(body, *, source="create"):
    definition, warnings = _definition_of(body)
    source_id = _new_id(definition["name"])
    now = time.time()
    speicher.db_exec(
        "INSERT INTO source_config(id,plugin_key,kind,name,description,languages_json,definition_json,enabled,"
        "allow_external,allow_private,granted_hosts_json,include_in_nightly,created_at,updated_at) "
        "VALUES(?,?,'declarative',?,?,?,?,0,0,0,'[]',0,?,?)",
        (source_id, source_id, definition["name"], definition["description"],
         json.dumps(definition["languages"]), json.dumps(definition), now, now),
    )
    audit.record(f"source.{source}", "source", source_id, after=_summary(definition), db_path=speicher.DB_PATH)
    return {"item": _editor_view(source_id), "warnings": warnings}


def _update(source_id, body):
    row = _row(source_id)
    definition, warnings = _definition_of(body)
    old, _w = normalize_definition(json.loads(row["definition_json"]))
    host_changed = request_host(old) != request_host(definition)
    auth_changed = old["auth"]["type"] != definition["auth"]["type"]
    if host_changed or auth_changed:
        # Ein neuer Host oder eine neue Anmeldeart braucht eine neue Freigabe und neue Zugangsdaten.
        granted, allow_ext, allow_priv, enabled = "[]", 0, 0, 0
    else:
        granted, allow_ext, allow_priv = row["granted_hosts_json"], row["allow_external"], row["allow_private"]
        enabled = row["enabled"]
    if definition["auth"]["type"] == "none" or auth_changed:
        _store().delete("source", source_id, "auth")
    speicher.db_exec(
        "UPDATE source_config SET name=?,description=?,languages_json=?,definition_json=?,enabled=?,"
        "allow_external=?,allow_private=?,granted_hosts_json=?,updated_at=? WHERE id=?",
        (definition["name"], definition["description"], json.dumps(definition["languages"]),
         json.dumps(definition), enabled, allow_ext, allow_priv, granted, time.time(), source_id),
    )
    audit.record("source.update", "source", source_id, before=_summary(old), after=_summary(definition),
                 db_path=speicher.DB_PATH)
    return {"item": _editor_view(source_id), "warnings": warnings,
            "grantsReset": host_changed or auth_changed, "secretCleared": auth_changed or definition["auth"]["type"] == "none"}


def _put_secret(source_id, body):
    row = _row(source_id)
    if not isinstance(body, dict) or set(body) != {"slot", "value"} or body["slot"] != "auth" \
            or not isinstance(body["value"], str) or not 1 <= len(body["value"]) <= 4096:
        raise _Bad(400, "invalid_secret_request", "Erwartet wird {slot: \"auth\", value: Text}.")
    definition, _w = normalize_definition(json.loads(row["definition_json"]))
    if definition["auth"]["type"] == "none":
        raise _Bad(409, "credentials_not_needed", "Diese Quelle braucht keine Zugangsdaten.")
    try:
        _store().set("source", source_id, "auth", body["value"])
    except SecretStoreError:
        raise _Bad(409, "secret_store_locked",
                    "Der Geheimnisspeicher ist gesperrt: METADATARR_SECRET_KEY fehlt oder ist zu kurz.") from None
    audit.record("source.secret.set", "source", source_id, after={"slot": "auth", "configured": True},
                 db_path=speicher.DB_PATH)
    return {"id": source_id, "slot": "auth", "configured": True}


def _delete_secret(source_id):
    _row(source_id)
    _store().delete("source", source_id, "auth")
    audit.record("source.secret.delete", "source", source_id, after={"slot": "auth", "configured": False},
                 db_path=speicher.DB_PATH)
    return {"id": source_id, "slot": "auth", "configured": secret_configured(source_id)}


def _put_grants(source_id, body):
    row = _row(source_id)
    if not isinstance(body, dict) or set(body) - {"enabled", "allowExternal", "allowPrivate", "grantedHosts", "confirm"}:
        raise _Bad(400, "invalid_request", "Unbekannte oder fehlende Felder im Freigabeaufruf.")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise _Bad(400, "invalid_request", "enabled muss true oder false sein.")
    definition, _w = normalize_definition(json.loads(row["definition_json"]))
    host = request_host(definition)
    if not enabled:
        speicher.db_exec("UPDATE source_config SET enabled=0,updated_at=? WHERE id=?", (time.time(), source_id))
        audit.record("source.disable", "source", source_id, after={"enabled": False}, db_path=speicher.DB_PATH)
        return {"item": _editor_view(source_id)}
    if body.get("confirm") is not True:
        raise _Bad(400, "confirmation_required", f"Der Zugriff auf {host} muss ausdrücklich bestätigt werden.")
    hosts = body.get("grantedHosts")
    if not isinstance(hosts, list) or [str(h).lower() for h in hosts] != [host]:
        raise _Bad(400, "grant_host_mismatch", f"Freigegeben werden kann nur der Host der Anfrage: {host}.")
    for key in ("allowExternal", "allowPrivate"):
        if not isinstance(body.get(key, False), bool):
            raise _Bad(400, "invalid_request", f"{key} muss true oder false sein.")
    if definition["auth"]["type"] != "none" and not secret_configured(source_id):
        raise _Bad(409, "credentials_missing", "Vor dem Aktivieren müssen die Zugangsdaten gespeichert sein.")
    allow_ext = bool(body.get("allowExternal", False))
    allow_priv = bool(body.get("allowPrivate", False))
    speicher.db_exec(
        "UPDATE source_config SET enabled=1,allow_external=?,allow_private=?,granted_hosts_json=?,updated_at=? WHERE id=?",
        (int(allow_ext), int(allow_priv), json.dumps([host]), time.time(), source_id),
    )
    audit.record("source.enable", "source", source_id,
                 after={"enabled": True, "allowExternal": allow_ext, "allowPrivate": allow_priv, "host": host},
                 db_path=speicher.DB_PATH)
    return {"item": _editor_view(source_id)}


def _put_enabled(source_id, body):
    if not isinstance(body, dict) or set(body) != {"enabled"} or not isinstance(body["enabled"], bool):
        raise _Bad(400, "invalid_request", "Erwartet wird {enabled: boolean}.")
    if body["enabled"]:
        raise _Bad(409, "grant_required", "Aktivieren ist nur mit ausdrücklicher Netzfreigabe möglich.")
    return _put_grants(source_id, {"enabled": False})


def _delete(source_id):
    row = _row(source_id)
    candidates = speicher.db_exec("SELECT COUNT(*) AS n FROM candidate_value WHERE source_id=?", (source_id,),
                                  fetch=True)[0]["n"]
    speicher.db_exec("DELETE FROM secret WHERE owner_kind='source' AND owner_id=?", (source_id,))
    speicher.db_exec("DELETE FROM source_config WHERE id=? AND kind='declarative'", (source_id,))
    audit.record("source.delete", "source", source_id, before={"name": row["name"]},
                 after={"candidatesKept": candidates}, db_path=speicher.DB_PATH)
    return {"deleted": True, "id": source_id, "candidatesKept": candidates, "label": "Quelle gelöscht"}


def _export(source_id):
    _row(source_id)
    definition, _w = normalize_definition(json.loads(speicher.db_exec(
        "SELECT definition_json FROM source_config WHERE id=?", (source_id,), fetch=True)[0]["definition_json"]))
    # Die Datei enthält nur das Format, die Version und die Definition. Der Hinweis auf fehlende
    # Zugangsdaten entsteht beim Import; so lässt sich jede Exportdatei unverändert wieder importieren.
    return {"format": EXPORT_FORMAT, "schemaVersion": SCHEMA_VERSION, "definition": definition}


def _import(body):
    if not isinstance(body, dict) or set(body) - {"format", "schemaVersion", "definition"}:
        raise _Bad(400, "invalid_import", "Die Exportdatei enthält unbekannte Felder.")
    if body.get("format") != EXPORT_FORMAT or body.get("schemaVersion") != SCHEMA_VERSION:
        raise _Bad(400, "invalid_import", "Format oder schemaVersion passen nicht zu dieser Version.")
    created = _create({"definition": body.get("definition")}, source="import")
    secrets_required = [{"slot": "auth", "hinweis": "Zugangsdaten einzeln eingeben, bevor die Quelle aktiviert wird."}] \
        if created["item"]["definition"]["auth"]["type"] != "none" else []
    return {**created, "secretsRequired": secrets_required}


def _orphans():
    rows = speicher.db_exec(
        "SELECT source_id, COUNT(*) AS n FROM candidate_value WHERE source_id LIKE 'decl-%' "
        "AND source_id NOT IN (SELECT id FROM source_config) GROUP BY source_id ORDER BY source_id", fetch=True)
    return {"items": [{"sourceId": r["source_id"], "count": r["n"], "label": "Quelle gelöscht"} for r in rows]}


def _meta():
    return {
        "schemaVersion": SCHEMA_VERSION, "placeholders": list(PLACEHOLDERS), "mappingFields": list(MAPPING_FIELDS),
        "matchBy": list(MATCH_BY), "authTypes": list(AUTH_TYPES), "paginationTypes": list(PAGINATION_TYPES),
        "parseFormats": list(PARSE_FORMATS), "bodyTypes": list(BODY_TYPES), "methods": list(METHODS),
        "languages": list(LANGUAGES), "transforms": list(SIMPLE_TRANSFORMS) + list(PARAM_TRANSFORMS),
        "limits": {key: list(bounds) for key, bounds in LIMIT_BOUNDS.items()}, "defaultLimits": DEFAULT_LIMITS,
        "maxPages": MAX_PAGES_HARD, "maxRecordsPerPage": MAX_RECORDS_PER_PAGE, "maxTotalRecords": MAX_TOTAL_RECORDS,
        "previewRecords": PREVIEW_RECORDS,
    }


def _guard(handler, action, status=200):
    from api import phase3
    try:
        payload = action()
    except _Bad as cause:
        phase3._error(handler, cause.status, cause.code, cause.detail)
        return True
    except (DeclarativeError, HTTPClientError, ParseError, SecretStoreError):
        phase3._error(handler, 502, "source_failed", "Die Quelle konnte nicht verarbeitet werden.")
        return True
    except Exception:
        phase3._error(handler, 500, "internal_error", "Interner Fehler; Details wurden nicht ausgegeben.")
        return True
    _reply(handler, status, payload)
    return True


def dispatch_sources_editor(handler, method, path, body=None):
    method = method.upper()
    if method == "GET":
        if path == "/api/v1/source-editor/meta":
            return _guard(handler, _meta)
        match = re.fullmatch(f"/api/v1/sources/{_ID}/editor", path)
        if match:
            return _guard(handler, lambda: _editor_view(match.group(1)))
        match = re.fullmatch(f"/api/v1/sources/{_ID}/export", path)
        if match:
            return _guard(handler, lambda: _export(match.group(1)))
        if path == "/api/v1/candidates/orphaned":
            return _guard(handler, _orphans)
        return False
    if method == "POST":
        if path == "/api/v1/source-editor/validate":
            return _guard(handler, lambda: _validate(body))
        if path == "/api/v1/source-editor/test":
            return _guard(handler, lambda: _probe(body, "test"))
        if path == "/api/v1/source-editor/preview":
            return _guard(handler, lambda: _probe(body, "preview"))
        if path == "/api/v1/sources":
            return _guard(handler, lambda: _create(body), status=201)
        if path == "/api/v1/sources/import":
            return _guard(handler, lambda: _import(body), status=201)
        return False
    if method == "PUT":
        match = re.fullmatch(f"/api/v1/sources/{_ID}/definition", path)
        if match:
            return _guard(handler, lambda: _update(match.group(1), body))
        match = re.fullmatch(f"/api/v1/sources/{_ID}/secret", path)
        if match:
            return _guard(handler, lambda: _put_secret(match.group(1), body))
        match = re.fullmatch(f"/api/v1/sources/{_ID}/grants", path)
        if match:
            return _guard(handler, lambda: _put_grants(match.group(1), body))
        match = re.fullmatch(f"/api/v1/sources/{_ID}/enabled", path)
        if match:
            return _guard(handler, lambda: _put_enabled(match.group(1), body))
        return False
    if method == "DELETE":
        match = re.fullmatch(f"/api/v1/sources/{_ID}/secret", path)
        if match:
            return _guard(handler, lambda: _delete_secret(match.group(1)))
        match = re.fullmatch(f"/api/v1/sources/{_ID}", path)
        if match:
            return _guard(handler, lambda: _delete(match.group(1)))
        return False
    return False
