"""Document comparison on disk, including how selections map back to bytes."""

import codecs
import csv
import io
import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from analysis import worker
from structured_diff import FIELDS, MAX_BYTES, MAX_CHANGES, diff_structured
from text_diff import diff_text


class DocumentTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def compare(self, first, second, ext="json", other=None, key=""):
        self.left = self.root / ("было." + ext)
        self.right = self.root / ("стало." + (other or ext))
        for path, data in [(self.left, first), (self.right, second)]:
            path.write_bytes(data.encode() if isinstance(data, str) else data)
        result = diff_structured(self.left, self.right, key)
        if result:
            self.assertEqual(sum(result[k] for k in ("changed", "added", "removed")), result["total"])
            self.assertEqual(len(result["rows"]), min(result["total"], MAX_CHANGES))
            self.assertTrue(all(len(r) == len(FIELDS) for r in result["rows"]))
            json.dumps(result, ensure_ascii=False).encode("utf8")
        return result

    def test_object_order_and_decimal_equivalence(self):
        result = self.compare(
            '{"a":1e1000,"b":[1, 2.0],"s":"É"}', r'{"s":"\u00c9","b":[1.0,2],"a":10e999}'
        )
        self.assertTrue(result["available"])
        self.assertEqual(result["total"], 0)
        self.assertTrue(diff_text(self.left, self.right)["rows"])

    def test_precision_types_order_and_special_paths(self):
        result = self.compare(
            '{"a.b":[1.00000000000000000001,1,true,"null"],"a":{"b":[3]}}',
            '{"a.b":[1.00000000000000000002,true,1,null],"a":{"b":[3]}}',
        )
        self.assertEqual(result["changed"], 4)
        self.assertEqual([r[1] for r in result["rows"]], [f'$["a.b"][{i}]' for i in range(4)])
        self.assertEqual(result["rows"][3][2:4], ('"null"', "null"))

    def test_nested_and_empty_containers(self):
        result = self.compare('{"a":{},"b":[1],"c":[]}', '{"a":{"x":1},"b":[],"c":{}}')
        self.assertEqual({r[1] for r in result["rows"]}, {"$.a.x", "$.b[0]", "$.c"})
        self.assertEqual((result["added"], result["removed"], result["changed"]), (1, 1, 1))

    def test_jsonl_line_numbers_and_offsets(self):
        data = '{"город":"Казань"}\r\n\r\n{"x":"🚲"}'
        after = data.replace("🚲", "метро")
        result = self.compare(data.encode("utf-16"), after.encode("utf-32"), "JSONL", "ndjson")
        [(_, path, _, _, a, n, b, m)] = result["rows"]
        self.assertEqual(path, "[3].x")
        self.assertEqual(self.left.read_bytes()[a : a + n].decode("utf-16-le"), '"🚲"')
        self.assertEqual(self.right.read_bytes()[b : b + m].decode("utf-32-le"), '"метро"')

    def test_reject_invalid_and_ambiguous_json(self):
        for old in [
            r'{"a":0,"\u0061":1}',
            "true false",
            "[NaN]",
            '"\\ud800"',
            "[",
            "1e99999999999999999999999",
            "[" * 80 + "]" * 80,
        ]:
            with self.subTest(old=old):
                result = self.compare(old, old)
                self.assertFalse(result["available"])
                self.assertTrue(result["warning"])
        self.assertFalse(self.compare("[]", "{}", key="id")["available"])
        self.assertFalse(self.compare("{}\n{", "{}", "jsonl")["available"])

    def test_clipped_value_shows_edit_in_middle(self):
        before = '"' + "ю" * 600 + "A" + "ю" * 600 + '"'
        result = self.compare(before, before.replace("A", "B"))
        self.assertTrue(result["preview"])
        self.assertFalse(result["truncated"])
        [row] = result["rows"]
        self.assertIn("A", row[2])
        self.assertIn("B", row[3])
        self.assertEqual(row[5], len(before.encode()))
        self.assertLessEqual(len(row[3]), 512)

    def test_quoted_cell_is_exact_in_both_files(self):
        old = 'id;описание;шт\r\n1;"старая; ""а""\r\n🚲";3\r\n2;нет;0'
        new = "шт\tописание\tid\n0\tнет\t2\n3\tновая\t1"
        result = self.compare(codecs.BOM_UTF16_BE + old.encode("utf-16-be"), new, "csv", "tsv")
        [(_, path, x, y, a, n, b, m)] = result["rows"]
        self.assertEqual((path, x, y), ('id="1" · описание', 'старая; "а"\r\n🚲', "новая"))
        self.assertEqual(self.left.read_bytes()[a : a + n].decode("utf-16-be"), '"старая; ""а""\r\n🚲"')
        self.assertEqual(self.right.read_bytes()[b : b + m].decode(), "новая")

    def test_empty_cell_and_missing_record_are_distinct(self):
        result = self.compare("id,x\n1,\n2,b", "id,x\n3,c\n1,b", "csv")
        change, removed, added = result["rows"]
        self.assertEqual(change[2:6], ("", "b", 7, 0))
        self.assertEqual(removed[6:], (-1, 0))
        self.assertEqual(added[4:6], (-1, 0))
        self.assertEqual(json.loads(added[3]), {"id": "3", "x": "c"})

    def test_headers_even_with_no_records(self):
        result = self.compare("id,price", "currency,id", "csv")
        self.assertEqual([row[1] for row in result["rows"]], ["Столбец · price", "Столбец · currency"])
        self.assertEqual(self.compare("id,x\n1,2", "id,x,y\n1,2,", "csv")["added"], 2)

    def test_duplicate_key_diagnostic_and_manual_retry(self):
        old, new = "id,item\n1,a\n1,b", "item,id\nb,1\na,1"
        result = self.compare(old, new, "csv", key="id")
        self.assertFalse(result["available"])
        self.assertEqual(result["columns"], ["id", "item"])
        self.assertIn("Повторяется", result["warning"])
        positional = diff_structured(self.left, self.right)
        self.assertIn("порядку", positional["warning"])
        self.assertEqual(positional["changed"], 2)
        self.assertEqual(diff_structured(self.left, self.right, key="item")["total"], 0)
        self.assertFalse(self.compare("id,x\n,2", "id,x\n1,2", "csv", key="id")["available"])

    def test_secondary_unique_key(self):
        result = self.compare("ID,SKU\n1,01\n1,1", "SKU,ID\n1,1\n01,1", "csv")
        self.assertEqual((result["key"], result["total"]), ("SKU", 0))

    def test_invalid_tables(self):
        for data in [
            "a,a\n1,2",
            "a,\n1,2",
            'a,b\n"broken',
            "a,b\n1",
            "\n",
            "x" * 129,
            ",".join(map(str, range(65))),
        ]:
            with self.subTest(body=data):
                result = self.compare(data, "x,y", "csv")
                self.assertFalse(result["available"])
                self.assertTrue(result["warning"])

    def test_unsupported_too_large_or_unreadable(self):
        self.assertEqual(self.compare("{}", "{}", "txt"), {})
        self.assertEqual(self.compare("{}", "{}", "json", "jsonl"), {})
        for data in [b"0" * (MAX_BYTES + 1), b"", b"\x89PNG"]:
            self.assertFalse(self.compare(data, "{}")["available"])
        self.right.unlink()
        self.left.write_bytes(b"{}")
        self.assertFalse(diff_structured(self.left, self.right)["available"])

    def test_limit_input_with_no_partial_equality(self):
        with patch("structured_diff.MAX_CELLS", 3):
            self.assertFalse(self.compare("a,b\n1,2\n3,4", "a,b\n1,2", "csv")["available"])
        with patch("structured_diff.MAX_NODES", 2):
            self.assertFalse(self.compare("[1,2]", "[1,2]")["available"])

    def test_truncation_preserves_totals(self):
        count = MAX_CHANGES + 4
        result = self.compare(json.dumps([0] * count), json.dumps([1] * count))
        self.assertEqual(result["changed"], count)
        self.assertTrue(result["truncated"])
        self.assertTrue(result["warning"])

    def test_randomized_permutations_and_cell_roundtrip(self):
        rng = random.Random(42)
        for delimiter in ",;|\t":
            rows = [(i, rng.choice(['a"b', "a,b", "в\nг", "a;b|", "🚲", "x\ty"])) for i in range(1, 80)]
            a, b = io.StringIO(newline=""), io.StringIO(newline="")
            csv.writer(a, delimiter=delimiter).writerows([("id", "field"), *rows])
            rng.shuffle(rows)
            csv.writer(b, delimiter=delimiter).writerows(
                [("field", "id"), *((v + "!", i) for i, v in rows)]
            )
            result = self.compare(a.getvalue(), b.getvalue(), "csv")
            self.assertEqual(result["changed"], len(rows))
            for _, _, old, new, pos, width, pos2, width2 in result["rows"]:
                for doc, expected, start, size in ((a, old, pos, width), (b, new, pos2, width2)):
                    raw = doc.getvalue().encode()[start : start + size].decode()
                    self.assertEqual(next(csv.reader([raw], delimiter=delimiter)), [expected])

    def test_worker_independent_of_line_mode(self):
        old = json.dumps({"title": "a" * 9000, "value": 123})
        result = self.compare(old, old.replace("123", "456"))
        spec = self.root / "request.json"
        spec.write_text(
            json.dumps({"mode": "compare", "file": str(self.left), "other": str(self.right)}),
            encoding="ascii",
        )
        worker(spec)
        reply = json.loads((self.root / "result.json").read_bytes())["value"]
        self.assertNotIn("text", reply)
        self.assertEqual(reply["structured"], json.loads(json.dumps(result)))
        self.assertEqual(reply["structured"]["rows"][0][1], "$.value")
