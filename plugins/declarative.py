"""Deklarative Quelle (Schema Version 1): Abruf über den geschützten Client, Paginierung, Feldextraktion,
Zuordnung zu Folgen. Speichert nichts; Schreibaktionen gibt es nicht (F.1, F.5).
"""
import dataclasses
import json
import time
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit

from net.http_client import HTTPClientError, NetworkProfile
from plugins.declarative_parse import (ParseError, css_values, html_hints, json_hints, json_scalar_text,
                                       json_select, link_next, parse_css_expr, parse_html, parse_json_path,
                                       parse_xml, xml_field_values, xml_hints, xml_records)
from plugins.declarative_schema import (MAX_RECORDS_PER_PAGE, MAX_TOTAL_RECORDS, DefinitionError,
                                        apply_transforms, basic_credentials, normalize_definition,
                                        placeholder_values, render)
from plugins.registry import SourcePlugin


class DeclarativeError(RuntimeError):
    """Meldung ohne Adresse, ohne Zugangsdaten und ohne Antwortinhalt."""


MAX_REDIRECTS = 3
REDIRECT_STATUS = (301, 302, 303, 307, 308)
_BODY_CONTENT_TYPES = {"json": "application/json", "form": "application/x-www-form-urlencoded",
                       "text": "text/plain; charset=utf-8"}
_RESPONSE_HEADERS = ("content-type", "content-length", "date", "server", "cache-control", "last-modified")


def origin_of(url):
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        raise DeclarativeError("Ungültige Adresse.") from None
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), port or (443 if scheme == "https" else 80)


def _with_query(url, pairs):
    if not pairs:
        return url
    parts = urlsplit(url)
    extra = urlencode(pairs)
    query = f"{parts.query}&{extra}" if parts.query else extra
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def _header(headers, name):
    lower = name.lower()
    return next((value for key, value in (headers or {}).items() if key.lower() == lower), None)


def _status_message(status):
    if status in (401, 403):
        return f"Die Quelle lehnt die Zugangsdaten ab (HTTP {status})."
    if status == 404:
        return "Die Adresse wurde bei der Quelle nicht gefunden (HTTP 404)."
    if status == 429:
        return "Die Quelle begrenzt die Anfragen (HTTP 429). Später erneut versuchen."
    return f"Die Quelle antwortete mit HTTP {status}."


def _send(http, profile, deadline, base_origin, url, *, method, headers, body, auth_headers, auth_query):
    """Ein Abruf mit kontrollierten Weiterleitungen. Zugangsdaten gehen nur an den Ursprung der Quelle."""
    hops = 0
    current, current_method, current_body, current_headers = url, method, body, dict(headers)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DeclarativeError("Das Zeitlimit der Quelle ist überschritten.")
        same_origin = origin_of(current) == base_origin
        send_url = _with_query(current, auth_query) if same_origin else current
        send_headers = dict(current_headers)
        if same_origin:
            send_headers.update(auth_headers)
        step_profile = dataclasses.replace(profile, timeout_seconds=max(remaining, 0.1))
        try:
            result = http.request(send_url, profile=step_profile, method=current_method, headers=send_headers,
                                  body=current_body, follow_redirects=False)
        except HTTPClientError as cause:
            raise DeclarativeError(str(cause)) from None
        location = _header(result.headers, "location")
        if result.status in REDIRECT_STATUS:
            if not location:
                raise DeclarativeError("Die Quelle sendete eine Weiterleitung ohne Ziel.")
            hops += 1
            if hops > MAX_REDIRECTS:
                raise DeclarativeError("Zu viele Weiterleitungen.")
            if result.status == 303 or (result.status in (301, 302) and current_method == "POST"):
                current_method, current_body = "GET", None
                current_headers = {k: v for k, v in current_headers.items() if k.lower() != "content-type"}
            current = urljoin(current, location)
            continue
        return result


def _parse_document(fmt, body):
    try:
        if fmt == "json":
            return json.loads(body.decode("utf-8"))
        if fmt == "xml":
            return parse_xml(body)
        return parse_html(body)
    except (ValueError, ParseError):
        raise DeclarativeError(f"Die Antwort ist kein gültiges {fmt.upper()}-Dokument.") from None


def _items(fmt, doc, records_expr):
    if fmt == "json":
        nodes = json_select(doc, parse_json_path(records_expr))
        flat = []
        for node in nodes:
            flat.extend(node) if isinstance(node, list) else flat.append(node)
        return flat[:MAX_RECORDS_PER_PAGE]
    if fmt == "xml":
        return xml_records(doc, records_expr)[:MAX_RECORDS_PER_PAGE]
    selector, _extract = parse_css_expr(records_expr, allow_extract=False)
    return doc.select(selector)[:MAX_RECORDS_PER_PAGE]


def _compile_mapping(fmt, definition):
    compiled = []
    for entry in definition["mapping"]:
        alternatives = []
        for expr in entry["from"].split(" | "):
            if fmt == "json":
                alternatives.append(("json", parse_json_path(expr)))
            elif fmt == "xml":
                alternatives.append(("xml", expr))
            else:
                alternatives.append(("css", parse_css_expr(expr, allow_extract=True)))
        compiled.append((entry, alternatives))
    return compiled


def _extract(fmt, node, compiled):
    kind, value = compiled
    if kind == "json":
        return [text for text in (json_scalar_text(v) for v in json_select(node, value)) if text]
    if kind == "xml":
        return xml_field_values(node, value)
    selector, extract = value
    return css_values(node, selector, extract)


def _record(fmt, index, item, mapping):
    fields, match = {}, {}
    for entry, alternatives in mapping:
        value = None
        for compiled in alternatives:
            found = next((v for v in _extract(fmt, item, compiled) if v.strip()), None)
            if found is not None:
                value = found
                break
        value = apply_transforms(value, entry["transform"]) if value is not None else None
        if not value:
            continue
        if entry["field"].startswith("match."):
            match[entry["field"][len("match."):]] = value
        else:
            fields.setdefault(entry["field"], {})[entry["language"]] = value
    return {"index": index, "fields": fields, "match": match}


def _next_value(fmt, doc, expr):
    if fmt != "json" or not expr:
        return None
    values = [json_scalar_text(v) for v in json_select(doc, parse_json_path(expr))]
    return next((v for v in values if v), None)


def run(definition, *, http, profile, secret="", values=None, timeout_seconds=None):
    """Abruf, Paginierung und Feldextraktion. Liefert Datensätze und redigierte Metadaten, speichert nichts."""
    definition, _warnings = normalize_definition(definition)
    req, auth, pag = definition["request"], definition["auth"], definition["pagination"]
    fmt = definition["parse"]["format"]
    if auth["type"] != "none" and not secret:
        raise DeclarativeError("Für diese Quelle fehlen die Zugangsdaten.")
    values = values if values is not None else placeholder_values({})
    started = time.monotonic()
    deadline = started + float(timeout_seconds or definition["limits"]["timeoutSeconds"])

    base_url = render(req["url"], values, "url")
    base_origin = origin_of(base_url)
    base_params = [(q["name"], render(q["value"], values)) for q in req["query"]]
    headers = {h["name"]: render(h["value"], values) for h in req["headers"]}
    body = None
    if req["method"] == "POST" and req["body"]["type"] != "none":
        kind = req["body"]["type"]
        mode = {"json": "json", "form": "form", "text": "plain"}[kind]
        body = render(req["body"]["content"], values, mode).encode("utf-8")
        headers["Content-Type"] = _BODY_CONTENT_TYPES[kind]

    auth_headers, auth_query = {}, []
    if auth["type"] == "header":
        auth_headers[auth["name"]] = secret
    elif auth["type"] == "bearer":
        auth_headers["Authorization"] = "Bearer " + secret
    elif auth["type"] == "basic":
        auth_headers["Authorization"] = basic_credentials(auth["username"], secret)
    elif auth["type"] == "query":
        auth_query = [(auth["name"], secret)]

    compiled_mapping = _compile_mapping(fmt, definition)
    records, warnings, hints = [], [], []
    seen_cursors, pages, total_bytes, page_no = set(), 0, 0, 0
    direct, cursor = None, None
    status, response_headers = None, {}
    limit = definition["pagination"]["size"]

    while True:
        if direct is not None:
            url = direct
        else:
            extra = []
            if pag["type"] == "page":
                extra.append((pag["param"], str(pag["start"] + page_no)))
            elif pag["type"] == "offset":
                extra.append((pag["param"], str(page_no * limit)))
            elif pag["type"] == "cursor" and cursor is not None:
                extra.append((pag["param"], cursor))
            if pag["type"] in ("page", "offset") and pag["sizeParam"]:
                extra.append((pag["sizeParam"], str(limit)))
            url = _with_query(base_url, base_params + extra)
        result = _send(http, profile, deadline, base_origin, url, method=req["method"], headers=headers,
                       body=body, auth_headers=auth_headers, auth_query=auth_query)
        status, response_headers = result.status, result.headers
        if not 200 <= result.status < 300:
            raise DeclarativeError(_status_message(result.status))
        pages += 1
        total_bytes += len(result.body)
        doc = _parse_document(fmt, result.body)
        items = _items(fmt, doc, definition["parse"]["records"])
        if not hints and items:
            hints = {"json": json_hints, "xml": xml_hints, "html": html_hints}[fmt](items[0])
        for item in items:
            if len(records) >= MAX_TOTAL_RECORDS:
                warnings.append(f"Auf {MAX_TOTAL_RECORDS} Datensätze begrenzt.")
                break
            records.append(_record(fmt, len(records), item, compiled_mapping))
        if len(records) >= MAX_TOTAL_RECORDS or pag["type"] == "none" or pages >= pag["maxPages"] or not items:
            break
        if pag["type"] == "page":
            page_no += 1
        elif pag["type"] == "offset":
            if len(items) < limit:
                break
            page_no += 1
        elif pag["type"] == "cursor":
            nxt = _next_value(fmt, doc, pag["nextPath"])
            if not nxt or nxt in seen_cursors:
                break
            seen_cursors.add(nxt)
            cursor = nxt
            page_no += 1
        else:
            if pag["type"] == "next-url":
                nxt = _next_value(fmt, doc, pag["nextPath"])
            else:
                nxt = link_next(_header(result.headers, "link"))
            if not nxt:
                break
            nxt = urljoin(url, nxt)
            if origin_of(nxt) != base_origin:
                raise DeclarativeError("Die nächste Seite liegt auf einem anderen Ursprung und wird nicht abgerufen.")
            direct = nxt

    return {
        "status": status,
        "bytes": total_bytes,
        "pages": pages,
        "durationMs": int((time.monotonic() - started) * 1000),
        "headers": {k: v for k, v in (response_headers or {}).items() if k.lower() in _RESPONSE_HEADERS},
        "records": records,
        "warnings": warnings,
        "fieldHints": hints,
    }


def _to_int(text):
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return None


def match_rows(records, episodes, *, source_id, source_name, link, match_by):
    """Ordnet Datensätze den TBA-Folgen zu: Staffel/Folge (mit Sendedatum) oder eindeutiges Sendedatum."""
    by_number, by_date = {}, {}
    for ep in episodes:
        by_number[(int(ep["season"]), int(ep["episode"]))] = ep
        by_date.setdefault(ep.get("airDate"), []).append(ep)
    rows = []
    for record in records:
        match, fields = record["match"], record["fields"]
        season, number, air = _to_int(match.get("season")), _to_int(match.get("episode")), match.get("airDate")
        episode, level, how = None, None, ""
        if "seasonEpisode" in match_by and season is not None and number is not None and (season, number) in by_number:
            candidate = by_number[(season, number)]
            if not air or air == candidate.get("airDate"):
                episode, level, how = candidate, ("hoch" if air else "mittel"), "Staffel und Folge"
        if episode is None and "airDate" in match_by and air and len(by_date.get(air, [])) == 1:
            episode, level, how = by_date[air][0], "mittel", "Sendedatum"
        if episode is None:
            continue
        title_de = fields.get("episode.title", {}).get("de", "")
        title_en = fields.get("episode.title", {}).get("en", "")
        overview = fields.get("episode.overview", {})
        description = overview.get("de") or overview.get("en") or ""
        if not (title_de or title_en or description):
            continue
        rows.append({
            "season": int(episode["season"]), "episode": int(episode["episode"]), "source": source_id,
            "source_key": f"{source_id}:{record['index']}", "title_de": title_de, "title_en": title_en,
            "description": description, "channel": "", "air_date": episode.get("airDate") or "",
            "link": link, "hint": f"{source_name}: Zuordnung über {how}", "level": level,
        })
    return rows


class DeclarativeSourcePlugin(SourcePlugin):
    """Lese-Plugin je Definition. Nicht in der globalen Quellen-Registry: deren Schlüssel sind die Builtin-Quellen.
    Es erhält nur den geschützten Client und die eigenen Geheimnisse, keinen Schreibzugriff."""
    key = "declarative"
    label = "Deklarative Quelle"
    languages = ("de", "en")
    fields = ("episode.title", "episode.overview")
    nightly_capable = False

    def fetch(self, ctx, query):
        definition = query["definition"]
        secret = ctx.secrets.get("auth") if definition["auth"]["type"] != "none" else ""
        values = placeholder_values(query["series"], season=query.get("season"),
                                    language=definition["languages"][0])
        result = run(definition, http=ctx.http, profile=query["profile"], secret=secret, values=values)
        return match_rows(result["records"], query["episodes"], source_id=query["source_id"],
                          source_name=query["name"], link=query["link"], match_by=definition["match"]["by"])


def link_for(definition):
    parts = urlsplit(definition["request"]["url"])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def declarative_query(source_id, series, episodes, season=None):
    """Lädt Definition und Netzwerkprofil aus der Datenbank. Nur aktivierte Quellen mit Freigabe."""
    import speicher
    rows = speicher.db_exec("SELECT * FROM source_config WHERE id=? AND kind='declarative'", (source_id,), fetch=True)
    if not rows:
        raise DeclarativeError("Die deklarative Quelle ist nicht vorhanden.")
    row = rows[0]
    try:
        definition, _warnings = normalize_definition(json.loads(row["definition_json"]))
    except (DefinitionError, ValueError):
        raise DeclarativeError("Die gespeicherte Definition ist ungültig und wird nicht ausgeführt.") from None
    host = (urlsplit(definition["request"]["url"]).hostname or "").lower()
    granted = tuple(json.loads(row["granted_hosts_json"] or "[]"))
    if host not in granted:
        raise DeclarativeError("Die Quelle hat keine Netzfreigabe für ihren Host.")
    profile = NetworkProfile(
        source_id=source_id, granted_hosts=granted,
        allow_external=bool(row["allow_external"]), allow_private=bool(row["allow_private"]),
        timeout_seconds=float(definition["limits"]["timeoutSeconds"]),
        max_bytes=int(definition["limits"]["maxBytes"]),
        min_interval_seconds=float(definition["limits"]["minIntervalSeconds"]),
    )
    return {"source_id": source_id, "name": row["name"], "definition": definition, "profile": profile,
            "series": series, "episodes": episodes, "season": season, "link": link_for(definition)}
