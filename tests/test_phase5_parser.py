"""Phase 5: Parser (JSON, XML ohne DTD, HTML), Schema Version 1, Platzhalter und Transformationen. Ohne Netz."""
import copy
import unittest

from plugins.declarative import match_rows
from plugins.declarative_parse import (ParseError, css_values, html_hints, json_select, parse_css_expr,
                                       parse_html, parse_json_path, parse_xml, split_alternatives, xml_field_values,
                                       xml_records, link_next)
from plugins.declarative_schema import (DefinitionError, apply_transforms, normalize_definition, placeholder_values,
                                        render)


def definition(**overrides):
    base = {
        "schemaVersion": 1, "name": "Prüfquelle", "languages": ["de"],
        "request": {"method": "GET", "url": "https://api.example.test/search",
                    "query": [{"name": "q", "value": "{{series.title}}"}], "headers": [],
                    "body": {"type": "none", "content": ""}},
        "auth": {"type": "none"}, "pagination": {"type": "none"},
        "parse": {"format": "json", "records": "$.results[*]"},
        "mapping": [{"field": "episode.title", "language": "de", "from": "$.name", "transform": ["trim"]},
                    {"field": "match.season", "from": "$.s"}, {"field": "match.episode", "from": "$.e"},
                    {"field": "match.airDate", "from": "$.d"}],
        "match": {"by": ["seasonEpisode", "airDate"]}, "limits": {},
    }
    base.update(overrides)
    return base


class JsonPathTests(unittest.TestCase):
    def test_paths_select_keys_indexes_and_wildcards(self):
        data = {"a": {"b": [{"c": "eins"}, {"c": "zwei"}]}, "items": [1, 2, 3]}
        self.assertEqual(json_select(data, parse_json_path("$.a.b[0].c")), ["eins"])
        self.assertEqual(json_select(data, parse_json_path("$.a.b[*].c")), ["eins", "zwei"])
        self.assertEqual(json_select(data, parse_json_path("$.items[*]")), [1, 2, 3])
        self.assertEqual(json_select(data, parse_json_path("$.fehlt.x")), [])

    def test_invalid_json_paths_are_rejected(self):
        for expr in ("a.b", "$..x", "$.a[?(@.b)]", "$.a[", "$[x]", "", "$." + "a" * 5 + "[0]" * 20):
            with self.subTest(expr=expr), self.assertRaises(ParseError):
                parse_json_path(expr)


class XmlTests(unittest.TestCase):
    def test_doctype_and_entities_are_rejected(self):
        bombs = [
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>',
            b'<!DOCTYPE x><x/>',
            b'<x><!ENTITY e "y"></x>',
        ]
        for raw in bombs:
            with self.subTest(raw=raw[:30]), self.assertRaises(ParseError):
                parse_xml(raw)

    def test_namespaces_are_addressed_by_local_name_and_attributes_work(self):
        raw = (b'<rss xmlns:m="urn:media"><channel>'
               b'<item id="7"><title>Eins</title><m:info>Text</m:info><link href="https://x.test/1"/></item>'
               b'<item id="8"><title>Zwei</title></item></channel></rss>')
        root = parse_xml(raw)
        records = xml_records(root, "//item")
        self.assertEqual(len(records), 2)
        self.assertEqual(xml_field_values(records[0], "title"), ["Eins"])
        self.assertEqual(xml_field_values(records[0], "info"), ["Text"])
        self.assertEqual(xml_field_values(records[0], "@id"), ["7"])
        self.assertEqual(xml_field_values(records[0], "link/@href"), ["https://x.test/1"])
        self.assertEqual(len(xml_records(root, "/rss/channel/item")), 2)

    def test_attribute_in_record_path_is_rejected(self):
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(parse={"format": "xml", "records": "//item/@id"},
                                            mapping=[{"field": "episode.title", "language": "de", "from": "title"}]))


class HtmlTests(unittest.TestCase):
    PAGE = b"""<html><head><script>alert('x')</script><style>.t{}</style></head><body>
    <table class="episodes">
      <tr><td class="title">  Pilot   Folge </td><td><a href="/ep/1">Link</a></td><img src="a.png" alt="Bild"></tr>
      <tr><td class="title">Zweite</td><td><a href="https://ext.test/2">Mehr</a></td></tr>
    </table></body></html>"""

    def test_selectors_extract_text_href_and_attributes(self):
        soup = parse_html(self.PAGE)
        rows = soup.select("table.episodes tr")
        selector, extract = parse_css_expr("css:td.title@text")
        # Engine behält Leerzeichen; collapseWhitespace ist eine Transformation.
        self.assertEqual(css_values(rows[0], selector, extract), ["Pilot   Folge"])
        selector, extract = parse_css_expr("css:a@href")
        self.assertEqual(css_values(rows[0], selector, extract), ["/ep/1"])
        selector, extract = parse_css_expr("css:img@attr:alt")
        self.assertEqual(css_values(rows[0], selector, extract), ["Bild"])

    def test_script_and_style_text_is_not_extracted(self):
        soup = parse_html(self.PAGE)
        self.assertNotIn("alert", soup.get_text())
        self.assertNotIn(".t{}", soup.get_text())

    def test_record_selector_refuses_extraction_suffix_and_invalid_css(self):
        with self.assertRaises(ParseError):
            parse_css_expr("css:tr@text", allow_extract=False)
        with self.assertRaises(ParseError):
            parse_css_expr("css:td[[[", allow_extract=True)

    def test_html_hints_contain_no_values(self):
        hints = html_hints(parse_html(self.PAGE).select_one("tr"))
        self.assertTrue(any(h.startswith("css:td.title") for h in hints))
        self.assertFalse(any("Pilot" in h for h in hints))


class SchemaTests(unittest.TestCase):
    def test_valid_definition_is_normalized_and_keeps_no_network_block(self):
        normalized, warnings = normalize_definition(definition())
        self.assertEqual(normalized["schemaVersion"], 1)
        self.assertNotIn("network", normalized)
        self.assertEqual(normalized["limits"]["timeoutSeconds"], 20)
        self.assertEqual(warnings, [])

    def test_unknown_keys_at_every_level_are_rejected(self):
        bad_variants = [
            definition(extra=1),
            definition(network={"allowExternal": True}),
            definition(request={"method": "GET", "url": "https://x.test/", "bogus": 1}),
            definition(limits={"timeoutSeconds": 5, "retries": 3}),
            definition(match={"by": ["seasonEpisode"], "fuzzy": True}),
        ]
        for raw in bad_variants:
            with self.subTest(raw=sorted(raw)[-1]), self.assertRaises(DefinitionError):
                normalize_definition(raw)

    def test_only_fixed_placeholders_are_allowed(self):
        cases = [
            "https://api.example.test/{{series.title.upper}}",
            "https://api.example.test/{{ season + 1 }}",
            "https://api.example.test/{{series.title",
            "https://api.example.test/{{{series.title}}}",
        ]
        for url in cases:
            with self.subTest(url=url), self.assertRaises(DefinitionError):
                normalize_definition(definition(request={"method": "GET", "url": url}))

    def test_placeholder_in_host_is_rejected(self):
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(request={"method": "GET", "url": "https://{{series.title}}.test/"}))

    def test_body_only_with_post_and_json_body_must_be_valid(self):
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(request={"method": "GET", "url": "https://x.test/",
                                                     "body": {"type": "json", "content": "{}"}}))
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(request={"method": "POST", "url": "https://x.test/",
                                                     "body": {"type": "json", "content": "{nicht json"}}))
        normalized, _w = normalize_definition(definition(request={
            "method": "POST", "url": "https://x.test/",
            "body": {"type": "json", "content": '{"q": "{{series.title}}"}'}}))
        self.assertEqual(normalized["request"]["method"], "POST")

    def test_bare_placeholder_in_json_body_is_rejected(self):
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(request={
                "method": "POST", "url": "https://x.test/",
                "body": {"type": "json", "content": '{"season": {{season}}}'}}))

    def test_userinfo_and_forbidden_headers_are_rejected(self):
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(request={"method": "GET", "url": "https://u:p@x.test/"}))
        for name in ("Authorization", "Cookie", "Host"):
            with self.subTest(name=name), self.assertRaises(DefinitionError):
                normalize_definition(definition(request={"method": "GET", "url": "https://x.test/",
                                                         "headers": [{"name": name, "value": "x"}]}))

    def test_match_by_title_similarity_is_not_part_of_version_one(self):
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(match={"by": ["titleSimilarity"]}))

    def test_next_url_and_cursor_need_json(self):
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(
                parse={"format": "xml", "records": "//item"},
                mapping=[{"field": "episode.title", "language": "de", "from": "title"}],
                pagination={"type": "cursor", "param": "c", "nextPath": "$.next"}))

    def test_limits_are_bounded(self):
        for limits in ({"timeoutSeconds": 61}, {"maxBytes": 10_000_001}, {"minIntervalSeconds": -1}):
            with self.subTest(limits=limits), self.assertRaises(DefinitionError):
                normalize_definition(definition(limits=limits))

    def test_auth_fields_match_type(self):
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(auth={"type": "header"}))
        normalized, warnings = normalize_definition(definition(
            request={"method": "GET", "url": "https://x.test/"}, auth={"type": "query", "name": "api_key"}))
        self.assertTrue(any("URL" in w for w in warnings))
        self.assertEqual(normalized["auth"]["name"], "api_key")

    def test_mapping_fields_and_languages_are_fixed(self):
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(mapping=[{"field": "series.title", "language": "de", "from": "$.x"}]))
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(mapping=[{"field": "episode.title", "language": "fr", "from": "$.x"}]))

    def test_alternatives_with_pipe_are_split(self):
        self.assertEqual(split_alternatives("$.name | $.title"), ["$.name", "$.title"])

    def test_placeholder_rendering_encodes_per_target(self):
        values = placeholder_values({"title": "A & B / C", "year": 2020, "tvdbId": 9})
        self.assertEqual(render("/s/{{series.title}}", values, "url"), "/s/A%20%26%20B%20%2F%20C")
        self.assertEqual(render("q={{series.title}}", values, "form"), "q=A+%26+B+%2F+C")
        self.assertEqual(render('{"q": "{{series.title}}"}', values, "json"), '{"q": "A & B / C"}')
        self.assertEqual(render("{{series.year}}-{{series.tvdbId}}", values), "2020-9")

    def test_transforms_are_fixed_and_safe(self):
        self.assertEqual(apply_transforms("  x   y ", ["trim", "collapseWhitespace"]), "x y")
        self.assertEqual(apply_transforms("Folge: Titel", [{"op": "stripPrefix", "value": "Folge:"}]), "Titel")
        self.assertEqual(apply_transforms("01.02.2026", [{"op": "dateFormat", "from": "%d.%m.%Y", "to": "%Y-%m-%d"}]),
                         "2026-02-01")
        self.assertIsNone(apply_transforms("kein Datum", [{"op": "dateFormat", "from": "%d.%m.%Y", "to": "%Y-%m-%d"}]))
        with self.assertRaises(DefinitionError):
            normalize_definition(definition(mapping=[{"field": "episode.title", "language": "de", "from": "$.x",
                                                      "transform": ["regex:.*"]}]))


class LinkHeaderTests(unittest.TestCase):
    def test_next_relation_is_found_and_others_ignored(self):
        header = '<https://x.test/p3>; rel="prev", <https://x.test/p2?page=2>; rel="next last"'
        self.assertEqual(link_next(header), "https://x.test/p2?page=2")
        self.assertIsNone(link_next('<https://x.test/p1>; rel="first"'))
        self.assertIsNone(link_next(None))


class MatchingTests(unittest.TestCase):
    TBA = [{"season": 1, "episode": 1, "airDate": "2026-01-02"}, {"season": 1, "episode": 2, "airDate": "2026-01-09"},
           {"season": 2, "episode": 1, "airDate": "2026-03-01"}, {"season": 3, "episode": 1, "airDate": "2026-05-01"}]

    def record(self, index, season, episode, air, title="Titel"):
        return {"index": index, "fields": {"episode.title": {"de": title}},
                "match": {"season": str(season) if season is not None else "", "episode": str(episode) if episode is not None else "",
                          "airDate": air}}

    def test_season_episode_with_matching_date_is_high_confidence(self):
        rows = match_rows([self.record(0, 1, 1, "2026-01-02")], self.TBA, source_id="decl-x", source_name="X",
                          link="https://x.test/", match_by=["seasonEpisode", "airDate"])
        self.assertEqual((rows[0]["season"], rows[0]["episode"], rows[0]["level"]), (1, 1, "hoch"))

    def test_mismatching_date_is_not_assigned_by_season_episode(self):
        rows = match_rows([self.record(0, 1, 1, "2030-01-01")], self.TBA, source_id="decl-x", source_name="X",
                          link="u", match_by=["seasonEpisode", "airDate"])
        self.assertEqual(rows, [])

    def test_unique_air_date_assigns_medium_confidence(self):
        rows = match_rows([self.record(0, None, None, "2026-03-01")], self.TBA, source_id="decl-x", source_name="X",
                          link="u", match_by=["seasonEpisode", "airDate"])
        self.assertEqual((rows[0]["season"], rows[0]["episode"], rows[0]["level"]), (2, 1, "mittel"))

    def test_records_without_title_or_match_are_dropped(self):
        rows = match_rows([self.record(0, 1, 2, "2026-01-09", title="")], self.TBA, source_id="decl-x",
                          source_name="X", link="u", match_by=["seasonEpisode"])
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
