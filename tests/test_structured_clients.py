"""Structured comparison through the command line and the read-only MCP server."""

import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import project_cli
from mcp_workspace import Workspace
from saka_mcp import HANDSHAKES, Server
from structured_diff import diff_structured


class Documents(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Сравнение ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.left = self.root / "до.csv"
        self.right = self.root / "после.tsv"
        self.left.write_bytes("Артикул,Цена\nA,10\nB,20\n".encode())
        self.right.write_bytes("Цена\tАртикул\n21\tB\n10\tA\n".encode("utf-16"))

    def prices(self):
        self.left = self.left.with_suffix(".json")
        self.right = self.right.with_suffix(".json")
        self.left.write_bytes(b'{"price":10}')
        self.right.write_bytes(b'{"price":12}')

    def compare_then_change(self, *args, **options):
        data = diff_structured(*args, **options)
        self.right.write_bytes(b"new contents")
        return data


class CompareCommand(Documents):
    def command(self, output, *options, code=0):
        errors = io.StringIO()
        with redirect_stderr(errors):
            status = project_cli.main(
                ["compare", str(self.left), str(self.right), *options, "-o", str(output)]
            )
        self.assertEqual(status, code, errors.getvalue())
        self.assertNotIn(str(self.root), errors.getvalue())
        if code:
            self.assertTrue(errors.getvalue())

    def test_json_example_and_no_overwrite(self):
        self.prices()
        output = self.root / "result.json"
        self.command(output)
        saved = output.read_bytes()
        report = json.loads(saved)
        self.assertEqual(report["total"], 1)
        self.assertEqual(
            report["changes"],
            [
                {
                    "status": "Изменено",
                    "path": "$.price",
                    "before": "10",
                    "after": "12",
                    "offset_a": 9,
                    "width_a": 2,
                    "offset_b": 9,
                    "width_b": 2,
                }
            ],
        )
        self.assertNotIn("rows", report)
        self.right.write_bytes(b"{}")
        self.command(output, code=1)
        self.assertEqual(output.read_bytes(), saved)

    def test_csv_and_tsv_named_key(self):
        output = self.root / "changes.json"
        self.command(output, "--key", "Артикул")
        report = json.loads(output.read_bytes())
        self.assertEqual(report["key"], "Артикул")
        self.assertEqual(report["changed"], 1)
        [row] = report["changes"]
        self.assertEqual((row["before"], row["after"]), ("20", "21"))
        self.assertEqual(row["offset_b"], self.right.read_bytes().index("21".encode("utf-16-le")))

    def test_csv_preserves_literal_values(self):
        self.right.write_bytes("Цена\tАртикул\n=1+1\tB\n10\tA\n".encode())
        output = self.root / "changes.csv"
        self.command(output, "--key", "Артикул")
        with output.open(encoding="utf-8-sig", newline="") as stream:
            [row] = csv.DictReader(stream, delimiter=";")
        self.assertEqual(row["after"], "'=1+1")
        self.assertEqual(row["before"], "20")

    def test_unavailable_comparison_is_not_an_empty_report(self):
        output = self.root / "changes.json"
        self.command(output, "--key", "unknown", code=1)
        self.assertFalse(output.exists())
        self.left = self.left.with_suffix(".txt")
        self.left.write_bytes(b"text")
        self.command(output, code=2)
        self.assertFalse(output.exists())
        self.prices()
        self.right.write_bytes(b'{"price":')
        self.command(output, code=1)
        self.assertFalse(output.exists())

    def test_long_values_mark_partial_for_both_formats(self):
        self.prices()
        self.right.write_text(json.dumps({"price": "a" * 2000}), encoding="utf8")
        output = self.root / "changes.json"
        self.command(output, code=3)
        report = json.loads(output.read_bytes())
        self.assertTrue(report["partial"] and report["preview"])
        self.command(output.with_suffix(".csv"), code=3)
        self.assertTrue(output.with_suffix(".csv").is_file())

    def test_changed_source_leaves_no_report(self):
        output = self.root / "result.json"
        with patch("project_cli.diff_structured", self.compare_then_change):
            self.command(output, code=1)
        self.assertFalse(output.exists())


class CompareMcp(Documents):
    def setUp(self):
        super().setUp()
        self.server = Server(Workspace(self.root))

    def arguments(self, **options):
        return {"left": self.left.name, "right": self.right.name, **options}

    def compare(self, **options):
        reply = self.server.call("compare_files", self.arguments(**options))
        self.assertFalse(reply["isError"], reply["content"])
        return json.loads(reply["content"][0]["text"])

    def test_retains_line_changes_for_all_handshakes(self):
        self.prices()
        for version in HANDSHAKES:
            with self.subTest(version=version):
                server = Server(Workspace(self.root))
                server.dispatch(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": version},
                    }
                )
                server.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"})
                response = server.dispatch(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "compare_files", "arguments": self.arguments()},
                    }
                )
                reply = response["result"]
                self.assertEqual("structuredContent" in reply, version >= "2025-06-18")
                data = json.loads(reply["content"][0]["text"])
                self.assertEqual(data["items"][0][3:5], ['{"price":10}', '{"price":12}'])
                self.assertEqual(data["structured"]["items"][0][1:4], ["$.price", "10", "12"])

    def test_data_only_with_explicit_key(self):
        with patch("mcp_workspace.diff_text", side_effect=AssertionError):
            data = self.compare(data_only=True, key="Артикул")
        self.assertNotIn("items", data)
        self.assertFalse(data["identical"])
        values = data["structured"]
        self.assertEqual(values["total"], 1)
        self.assertEqual(values["key"], "Артикул")
        self.assertEqual(dict(zip(values["fields"], values["items"][0], strict=True))["after"], "21")

    def test_structure_and_lines_page_independently(self):
        self.prices()
        self.left.write_bytes(b"[1,2,3]")
        self.right.write_bytes(b"[4,5,6]")
        data = self.compare(limit=2)
        self.assertIsNone(data["next_start"])
        first = data["structured"]
        self.assertEqual((first["next_start"], first["total"]), (2, 3))
        self.assertNotIn("rows", first)
        last = self.compare(limit=2, start=first["next_start"])["structured"]
        self.assertEqual(last["items"][0][1], "$[2]")
        self.assertIsNone(last["next_start"])

    def test_paging_stops_at_cache_limit_but_keeps_full_count(self):
        self.prices()
        self.left.write_text(json.dumps([0] * 10_001), encoding="utf8")
        self.right.write_text(json.dumps([1] * 10_001), encoding="utf8")
        data = self.compare(start=9_999, data_only=True)["structured"]
        self.assertEqual(data["total"], 10_001)
        self.assertTrue(data["truncated"])
        self.assertEqual(len(data["items"]), 1)
        self.assertIsNone(data["next_start"])

    def test_unchanged_data_but_different_hashes_outside_line_limit(self):
        self.prices()
        self.right.write_bytes(b" " * (1 << 20) + self.left.read_bytes())
        data = self.compare()
        self.assertFalse(data["identical"])
        self.assertTrue(data["structured"]["available"])
        self.assertEqual(data["structured"]["total"], 0)
        self.assertEqual(data["items"], [])
        with self.assertRaises(ValueError):
            self.server.workspace.read_text(self.right.name)

    def test_unavailable_key_retains_diagnostics(self):
        data = self.compare(key="unknown")["structured"]
        self.assertFalse(data["available"])
        self.assertTrue(data["warning"])
        self.assertIn("Артикул", data["columns"])

    def test_scope_and_argument_limits(self):
        (self.root / "secret.csv").write_bytes(self.left.read_bytes())
        for options in [
            {"left": "secret.csv"},
            {"right": "../other.csv"},
            {"key": "x" * 129},
            {"limit": 101},
            {"data_only": 1},
        ]:
            result = self.server.call("compare_files", self.arguments(**options))
            self.assertTrue(result["isError"], options)
            self.assertNotIn(str(self.root), result["content"][0]["text"])

    def test_changed_source_invalidates_comparison(self):
        with patch("mcp_workspace.diff_structured", self.compare_then_change):
            response = self.server.call("compare_files", self.arguments(data_only=True))
        self.assertTrue(response["isError"])
        self.assertIn("изменился", response["content"][0]["text"])
