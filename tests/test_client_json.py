"""Byte preservation and validation for additive client model updates."""

import codecs
from collections import defaultdict
import json
import unittest

from client_json import loads, render


class LoadTests(unittest.TestCase):
    def test_utf8_bom_and_json_scalars(self):
        raw = codecs.BOM_UTF8 + ' \t{"模型": [true, false, null, -1, 1.25e2]}\r\n'.encode()
        self.assertEqual(loads(raw), {"模型": [True, False, None, -1, 125.0]})

    def test_jsonc_only_in_trivia(self):
        raw = (
            b'/* preface */ {\r// comment\r"url" /* key */ : "https://example.org/a/*b*/,}",'
            b'"list": ["\\\"//", /* multi\nline */ {"x": 1,},], /* footer */ } // end'
        )
        self.assertEqual(loads(raw, jsonc=True), {
            "url": "https://example.org/a/*b*/,}", "list": ['"//', {"x": 1}],
        })
        for example in (b'// x\n{}', b'{/**/}', b'{"x":1,}', b'{"a":[0,]}'):
            with self.subTest(example=example), self.assertRaises(ValueError):
                loads(example)

    def test_invalid_in_both_modes(self):
        for raw in (
            b'', b'[]', b'null', b'"{}"', b'{}{}', b'{}\x0b', b'\xff{}', b'{"x":"\xff"}',
            codecs.BOM_UTF8 * 2 + b'{}', b'{', b'{,}', b'{x: 1}', b'{"a" 1}', b'{"a":}',
            b'{"a":00}', b'{"a":1.}', b'{"a":+2}', b'{"a":true false}', b'{"a":"a\nb"}',
            b'{"a":"\\x00"}', b'{"a":1,,}', b'{"a":[,]}', b'{"a":[1 2]}', b'{"a":[1,,2]}',
            b'{"x":1,"x":2}', b'{"a":[{"x":1,"\\u0078":1}]}', b'{"x":NaN}',
            b'{"a":[Infinity]}', b'{"a":-Infinity}', b'{"a":1e9999}', b'{"a":-1e9999}',
            b'{} /* unfinished', b'{"a":1/* x */2}', b'{"a":tr/**/ue}', b'{"a":1//}',
        ):
            for jsonc in (False, True):
                with self.subTest(raw=raw, jsonc=jsonc), self.assertRaises(ValueError):
                    loads(raw, jsonc=jsonc)


class RenderTests(unittest.TestCase):
    def test_no_op_preserves_source_order_escapes_and_number_spelling(self):
        raw = codecs.BOM_UTF8 + b'{ "\\u0061": -0, "b" : [ "\\/", 1.00e+0 ] }\r\n'
        self.assertEqual(render(raw, {"b": ["/", 1.0], "a": 0}), raw)
        jsonc = b'// file\n' + raw[3:-2] + b' // end'
        self.assertEqual(render(jsonc, loads(jsonc, jsonc=True), jsonc=True), jsonc)

    def test_scalar_edits_only_touch_corresponding_tokens(self):
        raw = codecs.BOM_UTF8 + (
            b'{\r\n\t"\\u0061"/* 1 */ : 1, "b": [true, 1, 1.0, null, "old"],\n'
            b'  "other": {"a":1,"b":"old","n":1.500E+2,},\r\n} // keep'
        )
        updated = loads(raw, jsonc=True)
        updated["a"] = 31
        updated["b"] = [1, True, 1, False, '新"\n']
        expected = raw.replace(b' : 1,', b' : 31,').replace(
            b'[true, 1, 1.0, null, "old"]', '[1, true, 1, false, "新\\"\\n"]'.encode(),
        )
        self.assertEqual(render(raw, updated, jsonc=True), expected)

    def test_append_at_multiple_levels_preserves_comments_and_trailing_commas(self):
        raw = codecs.BOM_UTF8 + (
            b'{\r\n\t"models": [\r\n\t\t{"id":"old", "opts":[1,],}, // original\r\n'
            b'\t],\r\n\t"count": 1 // keep\r\n}\r\n'
        )
        updated = {
            "models": [{"id": "old", "opts": [1, 2, 3], "ok": True}, {"id": "new"}],
            "count": 2, 'key"': {"x": []}, "last": None,
        }
        expected = codecs.BOM_UTF8 + (
            b'{\r\n\t"models": [\r\n\t\t{"id":"old", "opts":[1, 2, 3,], "ok": true,}, // original\r\n'
            b'\t\t{"id": "new"},\r\n\t],\r\n\t"count": 2, // keep\r\n'
            b'\t"key\\"": {"x": []},\r\n\t"last": null\r\n}\r\n'
        )
        result = render(raw, updated, jsonc=True)
        self.assertEqual(result, expected)
        self.assertEqual(loads(result, jsonc=True), updated)
        self.assertEqual(render(result, updated, jsonc=True), result)

    def test_append_to_empty_and_commented_containers(self):
        raw = b'{"a":{},"b":[ ],"c":{ /* keep */ },"d":[\n  // keep\n],"e":[1 /* last */]}'
        updated = {"a": {"x": 1}, "b": [2], "c": {"x": 3}, "d": [4], "e": [1, 5]}
        self.assertEqual(render(raw, updated, jsonc=True), (
            b'{"a":{"x": 1},"b":[ 2 ],"c":{ /* keep */ "x": 3 },'
            b'"d":[\n  // keep\n  4\n],"e":[1, /* last */ 5]}'
        ))

    def test_strict_json_nested_appends_and_scalar_change_at_same_end_offset(self):
        raw = b'{ "providers" : [{"models":[0]}] }\n'
        updated = {"providers": [{"models": [10, {"extra": "//"}], "name": "X"}, {}], "n": 3}
        result = render(raw, updated)
        self.assertEqual(json.loads(result), updated)
        self.assertEqual(result, (
            b'{ "providers" : [{"models":[10, {"extra": "//"}], "name": "X"}, {}], "n": 3 }\n'
        ))

    def test_reject_removals_and_container_replacements(self):
        raw = b'{"a":[{"b":1},2]}'
        for updated in (
            [], {}, {"a": []}, {"a": [{}, 2]}, {"a": [{"renamed": 1}, 2]}, {"a": {}},
            {"a": None}, {"a": [[], 2]}, {"a": [1, 2]}, {"a": [{"b": []}, 2]},
        ):
            with self.subTest(updated=updated), self.assertRaises(ValueError):
                render(raw, updated)

    def test_missing_keys_are_never_created_during_validation(self):
        updated = defaultdict(int)
        with self.assertRaises(ValueError):
            render(b'{"limit": 0}', updated)
        self.assertEqual(updated, {})

    def test_opt_in_replacement_is_limited_to_named_metadata_subtree(self):
        raw = b'{\n  "provider": {"models": {"m": {"variants": [{"id":"old"}, {"id":"stale"}], "keep": 1}}},\n  "note": 2\n}'
        updated = loads(raw, jsonc=True)
        updated["provider"]["models"]["m"]["variants"] = [{"id": "low"}]
        path = ("provider", "models", "m", "variants")
        rendered = render(raw, updated, jsonc=True, replace_paths={path})
        self.assertEqual(loads(rendered, jsonc=True), updated)
        self.assertIn(b'"keep": 1', rendered)
        self.assertIn(b'"note": 2', rendered)
        self.assertEqual(render(raw, updated, jsonc=True, replace_paths={path}), rendered)
        with self.assertRaises(ValueError):
            render(raw, updated, jsonc=True)

    def test_reject_invalid_source_or_update(self):
        for raw in (b'{"a":1,}', b'{"a":1,"a":2}', b'{"a":1e9999}', b'{"a":0}x'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                render(raw, {"a": 1})
        for invalid in (float("inf"), float("nan"), object(), (1, 2), {1: "bad key"}):
            for raw in (b'{"a":1}', b'{}'):
                with self.subTest(raw=raw, invalid=invalid), self.assertRaises(ValueError):
                    render(raw, {"a": invalid})

    def test_large_embedded_codex_template_stays_byte_identical(self):
        template = b'\\u0041\\n\\"/* }, ] // \\\\' * 50000
        raw = b'{"model_messages":{"instructions_template":"' + template + b'"},"n":1}'
        updated = loads(raw, jsonc=True)
        updated["n"] = 2
        self.assertEqual(render(raw, updated, jsonc=True), raw[:-2] + b'2}')


if __name__ == "__main__":
    unittest.main()
