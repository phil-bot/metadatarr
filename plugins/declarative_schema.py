"""Schema Version 1 deklarativer Quellen: strenge Prüfung, feste Platzhalter, feste Transformationen (F.5).

Unbekannte Schlüssel werden überall abgelehnt. Platzhalter sind nur aus fester Liste erlaubt, Ausdrücke
gibt es nicht. Netzwerkfreigaben gehören nicht in die Definition, sondern werden je Quelle beim Aktivieren erteilt.
"""
import base64
import json
import re
from datetime import datetime
from urllib.parse import quote, quote_plus, urlsplit

from plugins.declarative_parse import (ParseError, _xml_tokens, parse_css_expr, parse_json_path,
                                       split_alternatives)

SCHEMA_VERSION = 1
PLACEHOLDERS = ("series.title", "series.year", "series.tvdbId", "season", "episode", "airDate", "language")
MAPPING_FIELDS = ("episode.title", "episode.overview", "match.season", "match.episode", "match.airDate")
MATCH_BY = ("seasonEpisode", "airDate")
AUTH_TYPES = ("none", "header", "bearer", "basic", "query")
PAGINATION_TYPES = ("none", "page", "offset", "next-url", "link-header", "cursor")
PARSE_FORMATS = ("json", "xml", "html")
BODY_TYPES = ("none", "json", "form", "text")
METHODS = ("GET", "POST")
LANGUAGES = ("de", "en")
SIMPLE_TRANSFORMS = ("trim", "collapseWhitespace")
PARAM_TRANSFORMS = ("stripPrefix", "stripSuffix", "dateFormat")
FORBIDDEN_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "proxy-connection",
                     "authorization", "proxy-authorization", "cookie", "set-cookie"}
MAX_PAGES_HARD = 10
MAX_RECORDS_PER_PAGE = 200
MAX_TOTAL_RECORDS = 500
PREVIEW_RECORDS = 5
MAX_URL_LENGTH = 2000
MAX_TEXT = 4000
DEFAULT_LIMITS = {"timeoutSeconds": 20, "maxBytes": 2_000_000, "minIntervalSeconds": 1}
LIMIT_BOUNDS = {"timeoutSeconds": (1, 60), "maxBytes": (1, 10_000_000), "minIntervalSeconds": (0, 60)}
TOP_KEYS = ("schemaVersion", "name", "description", "languages", "request", "auth", "pagination",
            "parse", "mapping", "match", "limits")

_PLACEHOLDER = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_TOKEN = re.compile(r"[A-Za-z0-9_.\-]{1,64}")
_DATE_FORMAT = re.compile(r"[%A-Za-z0-9 .:/_\-,]{2,32}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_HOST_OK = re.compile(r"[A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\]")


class DefinitionError(ValueError):
    """Ablehnung einer Definition. Die Meldung enthält keine Werte aus der Eingabe."""


def _fail(message):
    raise DefinitionError(message)


def _expect_object(value, where, allowed):
    if not isinstance(value, dict):
        _fail(f"{where} muss ein Objekt sein.")
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        _fail(f"{where} enthält unbekannte Schlüssel (nicht erlaubt).")
    return value


def _text(value, where, maximum=MAX_TEXT, minimum=0):
    if not isinstance(value, str):
        _fail(f"{where} muss Text sein.")
    if len(value) < minimum or len(value) > maximum or _CONTROL.search(value):
        _fail(f"{where} ist leer, zu lang oder enthält Steuerzeichen.")
    return value


def _token(value, where):
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        _fail(f"{where} ist kein gültiger Name (Buchstaben, Ziffern, _ . -; max. 64 Zeichen).")
    return value


def _int(value, where, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        _fail(f"{where} muss eine ganze Zahl von {low} bis {high} sein.")
    return value


def _bool(value, where):
    if not isinstance(value, bool):
        _fail(f"{where} muss true oder false sein.")
    return value


def check_template(text, where):
    """Nur feste Platzhalter; alles andere mit doppelten geschweiften Klammern wird abgelehnt."""
    _text(text, where, MAX_TEXT, 0)
    for match in _PLACEHOLDER.finditer(text):
        if match.group(1).strip() not in PLACEHOLDERS:
            _fail(f"Unbekannter Platzhalter in {where}. Erlaubt sind nur: {', '.join(PLACEHOLDERS)}.")
    leftover = _PLACEHOLDER.sub("", text)
    if "{{" in leftover or "}}" in leftover:
        _fail(f"Ungültige Platzhalter-Schreibweise in {where} (erlaubt: {{{{feldname}}}}, keine Ausdrücke).")
    return text


def _has_placeholder(text):
    return bool(_PLACEHOLDER.search(text or ""))


def _normalize_transforms(items, where):
    if not isinstance(items, list) or len(items) > 8:
        _fail(f"{where}: transform muss eine Liste mit höchstens 8 Einträgen sein.")
    result = []
    for item in items:
        if isinstance(item, str):
            if item not in SIMPLE_TRANSFORMS:
                _fail(f"{where}: unbekannte Transformation (erlaubt: {', '.join(SIMPLE_TRANSFORMS)} "
                      f"oder op-Objekte).")
            result.append(item)
            continue
        if not isinstance(item, dict) or "op" not in item:
            _fail(f"{where}: Transformation braucht ein op-Feld.")
        op = item.get("op")
        if op in ("stripPrefix", "stripSuffix"):
            _expect_object(item, f"{where}.transform", ("op", "value"))
            result.append({"op": op, "value": _text(item.get("value"), f"{where}.value", 100, 1)})
        elif op == "dateFormat":
            _expect_object(item, f"{where}.transform", ("op", "from", "to"))
            fmt_from = item.get("from")
            fmt_to = item.get("to")
            for label, fmt in (("from", fmt_from), ("to", fmt_to)):
                if not isinstance(fmt, str) or not _DATE_FORMAT.fullmatch(fmt) or "%" not in fmt:
                    _fail(f"{where}: dateFormat.{label} ist kein gültiges Datumsformat.")
            result.append({"op": op, "from": fmt_from, "to": fmt_to})
        else:
            _fail(f"{where}: unbekannte Transformation (erlaubt: {', '.join(PARAM_TRANSFORMS)}).")
    return result


def _validate_url(url):
    _text(url, "request.url", MAX_URL_LENGTH, 8)
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https"):
        _fail("request.url muss mit http:// oder https:// beginnen.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        _fail("Benutzerinfo in der Adresse ist nicht erlaubt (Zugangsdaten gehören in den Authentifizierungsblock).")
    host = parts.hostname or ""
    if not host or not _HOST_OK.fullmatch(host):
        _fail("request.url enthält keinen gültigen Host.")
    try:
        parts.port
    except ValueError:
        _fail("request.url enthält einen ungültigen Port.")
    if "{{" in parts.netloc or "}}" in parts.netloc:
        _fail("Platzhalter sind im Host der Adresse nicht erlaubt.")
    return parts


def _validate_expression(expr, fmt, where, *, records):
    if fmt == "json":
        if not isinstance(expr, str) or not expr.startswith("$"):
            _fail(f"{where}: JSON-Ausdruck muss mit $ beginnen.")
        try:
            parse_json_path(expr)
        except ParseError as cause:
            _fail(f"{where}: {cause}")
    elif fmt == "xml":
        try:
            tokens, absolute = _xml_tokens(expr)
        except ParseError as cause:
            _fail(f"{where}: {cause}")
        if records and any(kind == "attr" for kind, _ in tokens):
            _fail(f"{where}: Datensatz-Pfad darf kein Attribut liefern.")
        if records and not absolute and not expr.startswith("//"):
            _fail(f"{where}: XML-Datensatzpfad muss mit / oder // beginnen.")
    else:
        try:
            parse_css_expr(expr, allow_extract=not records)
        except ParseError as cause:
            _fail(f"{where}: {cause}")


def normalize_definition(raw):
    """Prüft eine Definition vollständig. Liefert (normalisierte Definition, Warnungen)."""
    _expect_object(raw, "Definition", TOP_KEYS)
    warnings = []
    if raw.get("schemaVersion") != SCHEMA_VERSION or isinstance(raw.get("schemaVersion"), bool):
        _fail("schemaVersion muss 1 sein.")
    for required in ("name", "languages", "request", "auth", "pagination", "parse", "mapping", "match"):
        if required not in raw:
            _fail(f"Pflichtfeld fehlt: {required}.")
    name = _text(raw["name"], "name", 80, 1)
    description = _text(raw.get("description", ""), "description", 500, 0)
    languages = raw["languages"]
    if not isinstance(languages, list) or not 1 <= len(languages) <= 2 or any(l not in LANGUAGES for l in languages) \
            or len(set(languages)) != len(languages):
        _fail("languages: nur de und/oder en, je einmal.")

    # Anfrage
    req = _expect_object(raw["request"], "request", ("method", "url", "query", "headers", "body"))
    method = req.get("method", "GET")
    if method not in METHODS:
        _fail("request.method muss GET oder POST sein.")
    url = _text(req.get("url"), "request.url", MAX_URL_LENGTH, 8)
    parts = _validate_url(url)
    check_template(url, "request.url")
    query = []
    for item in req.get("query", []) or []:
        _expect_object(item, "request.query[]", ("name", "value"))
        query.append({"name": _token(item.get("name"), "request.query.name"),
                      "value": check_template(_text(item.get("value", ""), "request.query.value", MAX_TEXT, 0),
                                              "request.query.value")})
    if len(query) > 20:
        _fail("request.query: höchstens 20 Einträge.")
    headers = []
    for item in req.get("headers", []) or []:
        _expect_object(item, "request.headers[]", ("name", "value"))
        header_name = _token(item.get("name"), "request.headers.name")
        if header_name.lower() in FORBIDDEN_HEADERS:
            _fail(f"Der Header {header_name} ist nicht erlaubt (Zugangsdaten nur über den Authentifizierungsblock).")
        headers.append({"name": header_name,
                        "value": check_template(_text(item.get("value", ""), "request.headers.value", 500, 0),
                                                "request.headers.value")})
    if len(headers) > 20:
        _fail("request.headers: höchstens 20 Einträge.")
    body = _expect_object(req.get("body", {"type": "none", "content": ""}), "request.body", ("type", "content"))
    body_type = body.get("type", "none")
    if body_type not in BODY_TYPES:
        _fail("request.body.type muss none, json, form oder text sein.")
    body_content = check_template(_text(body.get("content", ""), "request.body.content", MAX_TEXT, 0),
                                  "request.body.content")
    if method == "GET" and body_type != "none":
        _fail("Ein Body ist nur bei POST erlaubt.")
    if method == "POST" and body_type == "none" and body_content:
        _fail("request.body.content ist ohne Typ nicht erlaubt.")
    if body_type == "json" and body_content:
        # Platzhalter werden wie beim Senden eingesetzt; bare Platzhalter ergeben kein gültiges JSON.
        probe_values = {name: "x" for name in PLACEHOLDERS}
        try:
            json.loads(render(body_content, probe_values, "json"))
        except ValueError:
            _fail("request.body.content ist bei Typ json kein gültiges JSON (Platzhalter nur innerhalb von Strings).")

    # Authentifizierung (Geheimnis selbst steht nie in der Definition)
    auth = _expect_object(raw["auth"], "auth", ("type", "name", "username"))
    auth_type = auth.get("type", "none")
    if auth_type not in AUTH_TYPES:
        _fail("auth.type muss none, header, bearer, basic oder query sein.")
    auth_name = ""
    auth_user = ""
    if auth_type in ("header", "query"):
        auth_name = _token(auth.get("name"), "auth.name")
    elif auth.get("name"):
        _fail(f"auth.name ist bei {auth_type} nicht zulässig.")
    if auth_type == "basic":
        auth_user = _text(auth.get("username", ""), "auth.username", 128, 1)
    elif auth.get("username"):
        _fail(f"auth.username ist bei {auth_type} nicht zulässig.")
    if auth_type == "query":
        warnings.append("Schlüssel in der URL: höheres Offenlegungsrisiko (Proxy-Logs, Verlauf des Anbieters). "
                        "Eine Header-Authentifizierung ist vorzuziehen.")
    auth_norm = {"type": auth_type, "name": auth_name, "username": auth_user}

    # Parser
    parse = _expect_object(raw["parse"], "parse", ("format", "records"))
    fmt = parse.get("format")
    if fmt not in PARSE_FORMATS:
        _fail("parse.format muss json, xml oder html sein.")
    records_expr = parse.get("records")
    _validate_expression(records_expr, fmt, "parse.records", records=True)
    if fmt == "html":
        records_expr = records_expr.strip()

    # Paginierung
    pag = _expect_object(raw["pagination"], "pagination",
                         ("type", "param", "start", "sizeParam", "size", "nextPath", "maxPages"))
    pag_type = pag.get("type", "none")
    if pag_type not in PAGINATION_TYPES:
        _fail("pagination.type ist nicht zulässig.")
    pagination = {"type": pag_type, "param": "", "start": 1, "sizeParam": "", "size": 50,
                  "nextPath": "", "maxPages": 5}
    if pag_type in ("page", "offset", "cursor"):
        pagination["param"] = _token(pag.get("param") or pag_type, "pagination.param")
    if pag_type == "page":
        pagination["start"] = _int(pag.get("start", 1), "pagination.start", 0, 100000)
    if pag_type in ("page", "offset"):
        if pag_type == "offset":
            pagination["sizeParam"] = _token(pag.get("sizeParam") or "limit", "pagination.sizeParam")
        elif pag.get("sizeParam"):
            pagination["sizeParam"] = _token(pag["sizeParam"], "pagination.sizeParam")
        if "size" in pag:
            pagination["size"] = _int(pag["size"], "pagination.size", 1, MAX_RECORDS_PER_PAGE)
    if pag_type in ("next-url", "cursor"):
        if fmt != "json":
            _fail("next-url und cursor brauchen das Format json (nextPath ist ein JSON-Pfad).")
        pagination["nextPath"] = pag.get("nextPath", "")
        _validate_expression(pagination["nextPath"], "json", "pagination.nextPath", records=False)
    if pag_type != "none":
        pagination["maxPages"] = _int(pag.get("maxPages", 5), "pagination.maxPages", 1, MAX_PAGES_HARD)
    if pag_type == "none" and any(pag.get(k) not in (None, "") for k in ("param", "nextPath", "sizeParam")):
        _fail("pagination.type none verträgt keine Parameter.")

    # Zuordnung
    mapping_raw = raw["mapping"]
    if not isinstance(mapping_raw, list) or not 1 <= len(mapping_raw) <= 20:
        _fail("mapping: 1 bis 20 Einträge.")
    mapping = []
    for index, item in enumerate(mapping_raw):
        where = f"mapping[{index}]"
        _expect_object(item, where, ("field", "language", "from", "transform"))
        field = item.get("field")
        if field not in MAPPING_FIELDS:
            _fail(f"{where}.field ist kein zulässiges Zielfeld.")
        language = item.get("language")
        if field.startswith("episode."):
            if language not in languages:
                _fail(f"{where}.language muss eine der Quellsprachen sein.")
        elif language is not None:
            _fail(f"{where}.language ist für match-Felder nicht zulässig.")
        source = _text(item.get("from"), f"{where}.from", 600, 1)
        alternatives = split_alternatives(source)
        if not alternatives or len(alternatives) > 4:
            _fail(f"{where}.from: 1 bis 4 Alternativen mit „ | “.")
        for alt in alternatives:
            _validate_expression(alt, fmt, f"{where}.from", records=False)
        mapping.append({"field": field, "language": language,
                        "from": " | ".join(alternatives),
                        "transform": _normalize_transforms(item.get("transform", []), where)})
    if not any(m["field"] == "episode.title" for m in mapping):
        warnings.append("Kein Zielfeld episode.title zugeordnet: Die Quelle liefert nur Beschreibungen.")

    # Zuordnung zu Folgen
    match = _expect_object(raw["match"], "match", ("by",))
    by = match.get("by")
    if not isinstance(by, list) or not by or any(item not in MATCH_BY for item in by) or len(set(by)) != len(by):
        _fail(f"match.by: eine Auswahl aus {', '.join(MATCH_BY)} (titleSimilarity ist in Version 1 nicht umgesetzt).")
    if "seasonEpisode" in by and not any(m["field"] == "match.season" for m in mapping):
        warnings.append("seasonEpisode ohne Zuordnung match.season: Es wird keine Folge zugeordnet.")
    if "airDate" in by and not any(m["field"] == "match.airDate" for m in mapping):
        warnings.append("airDate ohne Zuordnung match.airDate: Es wird nach Sendedatum nicht zugeordnet.")

    # Grenzen
    limits_raw = _expect_object(raw.get("limits", {}), "limits", tuple(DEFAULT_LIMITS))
    limits = dict(DEFAULT_LIMITS)
    for key, value in limits_raw.items():
        low, high = LIMIT_BOUNDS[key]
        limits[key] = _int(value, f"limits.{key}", low, high)

    normalized = {
        "schemaVersion": SCHEMA_VERSION,
        "name": name,
        "description": description,
        "languages": list(languages),
        "request": {"method": method, "url": url, "query": query, "headers": headers,
                    "body": {"type": body_type, "content": body_content}},
        "auth": auth_norm,
        "pagination": pagination,
        "parse": {"format": fmt, "records": records_expr},
        "mapping": mapping,
        "match": {"by": list(by)},
        "limits": limits,
    }
    if parts.scheme.lower() == "http":
        warnings.append("Die Adresse nutzt unverschlüsseltes http." + (" Zugangsdaten würden unverschlüsselt übertragen." if auth_type != "none" else ""))
    return normalized, warnings


def request_host(definition):
    """Host der Anfrage (ohne Platzhalter; in der Definition ausgeschlossen)."""
    return (urlsplit(definition["request"]["url"]).hostname or "").lower()


def placeholder_values(series, season=None, episode=None, air_date=None, language=""):
    series = series or {}
    return {
        "series.title": str(series.get("title") or ""),
        "series.year": "" if series.get("year") in (None, "") else str(series.get("year")),
        "series.tvdbId": "" if series.get("tvdbId") in (None, "") else str(series.get("tvdbId")),
        "season": "" if season is None else str(season),
        "episode": "" if episode is None else str(episode),
        "airDate": str(air_date or ""),
        "language": str(language or ""),
    }


def render(template, values, mode="plain"):
    """Setzt Platzhalter je nach Zielort ein: URL-Pfad, Formularwert, JSON-Text oder unverändert."""
    def substitute(match):
        raw = values.get(match.group(1).strip(), "")
        if mode == "url":
            return quote(raw, safe="")
        if mode == "form":
            return quote_plus(raw)
        if mode == "json":
            return json.dumps(raw, ensure_ascii=False)[1:-1]
        return raw
    return _PLACEHOLDER.sub(substitute, template)


def apply_transforms(value, transforms):
    current = value
    for item in transforms:
        if current is None:
            return None
        if item == "trim":
            current = current.strip()
        elif item == "collapseWhitespace":
            current = " ".join(current.split())
        elif item["op"] == "stripPrefix":
            if current.startswith(item["value"]):
                current = current[len(item["value"]):].strip()
        elif item["op"] == "stripSuffix":
            if current.endswith(item["value"]):
                current = current[: -len(item["value"])].strip()
        elif item["op"] == "dateFormat":
            try:
                current = datetime.strptime(current.strip(), item["from"]).strftime(item["to"])
            except ValueError:
                return None
    return current or None


def basic_credentials(username, password):
    return "Basic " + base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
