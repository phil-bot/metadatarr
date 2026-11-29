"""Pfad- und Selektor-Teilmengen für deklarative Quellen (Schema Version 1, F.5).

JSON: Pfad-Teilmenge ($, .name, ['name'], [n], [*]). XML: Standardbibliothek, DOCTYPE und
Entities werden abgelehnt, Namensräume werden über den lokalen Namen angesprochen.
HTML: statisches Parsen mit html.parser, CSS-Selektoren mit @text, @href oder @attr:NAME.
"""
import json
import re
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
import soupsieve


class ParseError(ValueError):
    """Ausdruck oder Dokument ist für Schema Version 1 nicht zulässig (ohne Inhaltsauszug)."""


MAX_NODES = 5000
MAX_STEPS = 16
MAX_EXPR = 300
MAX_HINTS = 60
_JSON_KEY = re.compile(r"[A-Za-z0-9_\-]+")
_XML_NAME = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_.\-]*:)?([A-Za-z_][A-Za-z0-9_.\-]*|\*)")
_XML_DECLARATION = re.compile(rb"<!(?!--|\[CDATA\[)", re.IGNORECASE)
_HTML_SUFFIX = re.compile(r"@(text|href|attr:[A-Za-z_][A-Za-z0-9_.:\-]{0,63})$")
_LINK_ENTRY = re.compile(r"<([^>]{1,2000})>([^<]*)")
SKIPPED_HTML_TAGS = ("script", "style", "noscript", "template", "iframe", "object", "embed")


def split_alternatives(expr):
    """Mehrere Quellpfade werden mit „ | “ getrennt; der erste nicht leere Treffer gilt."""
    return [part.strip() for part in str(expr or "").split(" | ") if part.strip()]


# ---------- JSON ----------

def parse_json_path(expr):
    if not isinstance(expr, str) or not expr or len(expr) > MAX_EXPR or not expr.startswith("$"):
        raise ParseError("JSON-Pfad muss mit $ beginnen und darf höchstens 300 Zeichen lang sein.")
    steps, i, n = [], 1, len(expr)
    while i < n:
        char = expr[i]
        if char == ".":
            match = _JSON_KEY.match(expr, i + 1)
            if not match:
                raise ParseError("Im JSON-Pfad fehlt ein Schlüsselname nach dem Punkt.")
            steps.append(("key", match.group(0)))
            i = match.end()
        elif char == "[":
            end = expr.find("]", i)
            if end == -1:
                raise ParseError("Im JSON-Pfad ist eine eckige Klammer nicht geschlossen.")
            inner = expr[i + 1:end].strip()
            if inner == "*":
                steps.append(("wild", None))
            elif inner.isdigit() and len(inner) <= 6:
                steps.append(("index", int(inner)))
            elif len(inner) >= 3 and inner[0] == inner[-1] == "'" and _JSON_KEY.fullmatch(inner[1:-1]):
                steps.append(("key", inner[1:-1]))
            else:
                raise ParseError("Ungültiger Klammerausdruck im JSON-Pfad (erlaubt: [n], [*], ['name']).")
            i = end + 1
        else:
            raise ParseError("Ungültiges Zeichen im JSON-Pfad.")
        if len(steps) > MAX_STEPS:
            raise ParseError("JSON-Pfad hat zu viele Schritte.")
    return tuple(steps)


def json_select(data, steps):
    nodes = [data]
    for kind, value in steps:
        following = []
        for node in nodes:
            if kind == "key" and isinstance(node, dict) and value in node:
                following.append(node[value])
            elif kind == "index" and isinstance(node, list) and value < len(node):
                following.append(node[value])
            elif kind == "wild":
                if isinstance(node, list):
                    following.extend(node)
                elif isinstance(node, dict):
                    following.extend(node.values())
            if len(following) > MAX_NODES:
                raise ParseError("Der JSON-Pfad liefert zu viele Treffer.")
        nodes = following
    return nodes


def json_scalar_text(value):
    """Skalare JSON-Werte als Text; Objekte und Listen werden nicht als Feldwert übernommen."""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float, str)):
        return str(value)
    return ""


def json_hints(data, limit=MAX_HINTS):
    """Pfadvorschläge aus einem Datensatz (nur Pfade, keine Werte)."""
    hints = []

    def walk(node, path, depth):
        if len(hints) >= limit or depth > 4:
            return
        if isinstance(node, dict):
            for key, child in node.items():
                if _JSON_KEY.fullmatch(str(key)):
                    child_path = f"{path}.{key}"
                    if not isinstance(child, (dict, list)):
                        hints.append(child_path)
                    walk(child, child_path, depth + 1)
        elif isinstance(node, list) and node:
            walk(node[0], f"{path}[0]", depth + 1)

    walk(data, "$", 0)
    return hints[:limit]


# ---------- XML ----------

def parse_xml(raw):
    if _XML_DECLARATION.search(raw):
        raise ParseError("XML mit DOCTYPE, ENTITY oder anderen Deklarationen wird abgelehnt.")
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        raise ParseError("XML ist nicht lesbar.") from None


def _xml_tokens(expr):
    """Zerlegt „//a/b“ oder „/a/b“ bzw. relative Pfade „a/b/@attr“ in (achse, name)-Schritte."""
    if not isinstance(expr, str) or not expr or len(expr) > MAX_EXPR:
        raise ParseError("XML-Pfad fehlt oder ist zu lang.")
    tokens, pos = [], 0
    absolute = expr.startswith("/")
    while pos < len(expr):
        axis = "child"
        if expr.startswith("//", pos):
            axis, pos = "desc", pos + 2
        elif expr[pos] == "/":
            pos += 1
        elif tokens or absolute:
            raise ParseError("Ungültiger XML-Pfad.")
        if expr.startswith("@", pos):
            match = re.compile(r"@([A-Za-z_][A-Za-z0-9_.\-]*)").match(expr, pos)
            if not match or match.end() != len(expr):
                raise ParseError("Attribut muss am Pfadende stehen (@name).")
            tokens.append(("attr", match.group(1)))
            pos = match.end()
            break
        match = _XML_NAME.match(expr, pos)
        if not match:
            raise ParseError("Ungültiger Elementname im XML-Pfad.")
        tokens.append((axis, match.group(1)))
        pos = match.end()
        if len(tokens) > MAX_STEPS:
            raise ParseError("XML-Pfad hat zu viele Schritte.")
    if not tokens:
        raise ParseError("XML-Pfad ist leer.")
    return tuple(tokens), absolute


def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _name_matches(element, name):
    return name == "*" or _local(element.tag) == name


def xml_records(root, expr):
    tokens, absolute = _xml_tokens(expr)
    if any(kind == "attr" for kind, _ in tokens):
        raise ParseError("Datensatz-Pfad darf kein Attribut liefern.")
    current = None
    for index, (axis, name) in enumerate(tokens):
        if index == 0:
            if absolute and axis == "child":
                current = [root] if _name_matches(root, name) else []
            else:
                current = [el for el in root.iter() if _name_matches(el, name)]
        else:
            following = []
            for node in current:
                pool = node.iter() if axis == "desc" else list(node)
                following.extend(el for el in pool if el is not node and _name_matches(el, name))
            current = following
        if len(current) > MAX_NODES:
            raise ParseError("Der XML-Pfad liefert zu viele Treffer.")
    return current


def xml_field_values(element, expr):
    """Werte relativ zu einem Datensatz: Elementtext oder @attribut."""
    tokens, _absolute = _xml_tokens(expr)
    nodes = [element]
    for kind, name in tokens:
        if kind == "attr":
            return [node.get(name) for node in nodes if node.get(name)]
        following = []
        for node in nodes:
            pool = node.iter() if kind == "desc" else list(node)
            following.extend(el for el in pool if el is not node and _name_matches(el, name))
        nodes = following
    return ["".join(node.itertext()).strip() for node in nodes if "".join(node.itertext()).strip()]


def compile_xml_field(expr):
    _xml_tokens(expr)
    return expr


def xml_hints(element, limit=MAX_HINTS):
    hints = []

    def walk(node, prefix, depth):
        if len(hints) >= limit or depth > 4:
            return
        for attr in node.attrib:
            if _JSON_KEY.fullmatch(attr):
                hints.append(f"{prefix}@{attr}" if prefix else f"@{attr}")
        for child in node:
            name = _local(child.tag)
            if not _JSON_KEY.fullmatch(name):
                continue
            path = f"{prefix}/{name}" if prefix else name
            if len(child) == 0:
                hints.append(path)
            walk(child, path, depth + 1)

    walk(element, "", 0)
    return hints[:limit]


# ---------- HTML ----------

def parse_html(raw):
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(list(SKIPPED_HTML_TAGS)):
        tag.decompose()
    return soup


def compile_css(body):
    try:
        soupsieve.compile(body)
    except Exception:
        raise ParseError("CSS-Selektor ist ungültig.") from None
    return body


def parse_css_expr(expr, *, allow_extract=True):
    """„css:selektor[@text|@href|@attr:NAME]“. Liefert (selektor, extraktion)."""
    if not isinstance(expr, str) or not expr.startswith("css:") or len(expr) > MAX_EXPR:
        raise ParseError("HTML-Ausdruck muss mit css: beginnen (max. 300 Zeichen).")
    body = expr[4:].strip()
    extract = "text"
    match = _HTML_SUFFIX.search(body)
    if match:
        if not allow_extract:
            raise ParseError("Datensatz-Selektor darf keine @-Auswahl enthalten.")
        extract = match.group(1)
        body = body[:match.start()].strip()
    if not body:
        raise ParseError("CSS-Selektor fehlt.")
    if extract == "href":
        extract = "attr:href"
    return compile_css(body), extract


def css_values(node, selector, extract):
    found = node if selector is None else node.select_one(selector)
    if found is None:
        return []
    if extract == "text":
        text = found.get_text(" ", strip=True)
        return [text] if text else []
    value = found.get(extract.split(":", 1)[1])
    if isinstance(value, list):
        value = " ".join(value)
    return [value] if value else []


def html_hints(element, limit=MAX_HINTS):
    hints = []
    for node in element.find_all(True, limit=400):
        classes = node.get("class") or []
        selector = node.name + "".join("." + c for c in classes[:2] if re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", c))
        if selector not in hints and len(hints) < limit:
            hints.append(f"css:{selector}")
        if node.name == "a" and len(hints) < limit:
            hints.append(f"css:{selector}@attr:href")
    return hints[:limit]


# ---------- Links ----------

def link_next(value):
    """Liest rel=\"next\" aus einem Link-Header (RFC 8288, vereinfacht)."""
    if not value:
        return None
    for url, params in _LINK_ENTRY.findall(value):
        rel = re.search(r'rel\s*=\s*"([^"]*)"|rel\s*=\s*([^;,\s]+)', params, re.IGNORECASE)
        if rel:
            tokens = (rel.group(1) or rel.group(2) or "").lower().split()
            if "next" in tokens:
                return url.strip()
    return None
