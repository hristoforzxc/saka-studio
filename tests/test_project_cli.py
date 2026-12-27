"""End-to-end CLI output and non-overwrite checks, including a windowless runtime."""

import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import project_cli
from project_io import load_project


class ProjectCliTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Saka CLI-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / "Папка с данными"
        self.src.mkdir()
        self.one = self.src / "один.txt"
        self.one.write_text("Привет, мир", encoding="utf8")
        self.two = self.src / "два.bin"
        self.two.write_bytes("Привет".encode("utf-16-be"))
        self.before = self.root / "до.saka"

    def command(self, *args, code=0):
        errors = io.StringIO()
        with redirect_stderr(errors):
            status = project_cli.main([str(value) for value in args])
        self.assertEqual(status, code, errors.getvalue())
        return errors.getvalue()

    def test_search_json_and_csv(self):
        self.command("scan", self.one, self.two, "-o", self.before)
        self.assertEqual(len(load_project(self.before)["files"]), 2)
        output = self.root / "итог.json"
        self.command("search", self.before, "мир", "-o", output)
        doc = json.loads(output.read_bytes())
        self.assertEqual(doc["error_count"], 0)
        self.assertFalse(doc["truncated"])
        self.assertEqual(len(doc["hits"]), 1)
        self.assertEqual(doc["hits"][0]["offset"], len("Привет, ".encode()))
        self.assertEqual(doc["hits"][0]["length"], 6)
        table = self.root / "результат.csv"
        self.command("search", self.before, "Привет", "--mode", "UTF-16 BE", "-o", table)
        with table.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter=";"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["path"], str(self.two))
        self.assertEqual(rows[0]["length"], "12")

    def test_diff_ignores_unchanged_without_accessing_originals(self):
        self.command("scan", self.src, "-o", self.before)
        self.one.write_text("новая версия", encoding="utf8")
        after = self.root / "после.saka"
        self.command("scan", self.src, "-o", after)
        self.one.unlink()
        self.two.unlink()
        result = self.root / "delta.json"
        self.command("diff", self.before, after, "-o", result)
        delta = json.loads(result.read_bytes())["changes"]
        self.assertEqual([row["status"] for row in delta], ["changed"])
        self.assertEqual(delta[0]["path"], str(self.one))
        self.assertNotEqual(delta[0]["old_sha256"], delta[0]["sha256"])
        empty = self.root / "empty.csv"
        self.command("diff", after, after, "-o", empty)
        self.assertEqual(len(empty.read_text(encoding="utf-8-sig").splitlines()), 1)

    def test_partial_results_and_missing_sources(self):
        missing = self.src / "нет"
        self.command("scan", missing, "-o", self.before, code=1)
        self.assertFalse(self.before.exists())
        self.command("scan", self.src, missing, "-o", self.before, code=3)
        self.assertTrue(load_project(self.before)["partial"])
        self.two.unlink()
        result = self.root / "hits.json"
        self.command("search", self.before, "Привет", "-o", result, code=3)
        document = json.loads(result.read_bytes())
        self.assertEqual(document["error_count"], 1)
        self.assertEqual([row["path"] for row in document["hits"]], [str(self.one)])

    def test_incomplete_snapshot_propagates_to_search_and_both_sides_of_diff(self):
        self.command("scan", self.src, self.src / "нет", "-o", self.before, code=3)
        full = self.root / "full.saka"
        self.command("scan", self.src, "-o", full)
        output = self.root / "partial.json"
        message = self.command("search", self.before, "Привет", "-o", output, code=3)
        self.assertIn("неполный", message)
        doc = json.loads(output.read_bytes())
        self.assertTrue(doc["partial"])
        self.assertEqual(doc["error_count"], 0)
        self.assertFalse(doc["truncated"])
        diff = self.root / "changes.json"
        self.command("diff", self.before, full, "-o", diff, code=3)
        self.assertEqual(json.loads(diff.read_bytes()), {"partial": True, "changes": []})
        table = self.root / "changes.csv"
        self.command("diff", full, self.before, "-o", table, code=3)
        self.assertTrue(table.is_file())

    def test_exclusive_output_including_late_creation(self):
        self.before.write_bytes(b"original")
        self.command("scan", self.src, "-o", self.before, code=1)
        self.assertEqual(self.before.read_bytes(), b"original")
        self.before.unlink()
        scan = project_cli.scan

        def concurrent(paths):
            self.before.write_bytes(b"late")
            return scan(paths)

        with patch.object(project_cli, "scan", concurrent):
            self.command("scan", self.src, "-o", self.before, code=1)
        self.assertEqual(self.before.read_bytes(), b"late")

    def test_args_and_windowless_mode(self):
        with redirect_stderr(None), redirect_stdout(None):
            self.assertEqual(project_cli.main(["--help"]), 0)
            self.assertEqual(project_cli.main(["diff"]), 2)
            self.assertEqual(project_cli.main(["scan", str(self.src), "-o", str(self.before)]), 0)
            self.assertEqual(project_cli.main(["scan", str(self.src), "-o", str(self.before)]), 1)
        secret = "query-not-for-logs"
        for mode in ("HEX", "unknown"):
            msg = self.command(
                "search", self.before, secret, "--mode", mode, "-o", self.root / "r.json", code=2
            )
            self.assertNotIn(secret, msg)
            self.assertNotIn(str(self.root), msg)
        self.assertFalse((self.root / "r.json").exists())
        self.command("scan", self.src, "-o", self.root / "invalid.xml", code=2)
        self.command("diff", self.one, self.before, "-o", self.root / "r.json", code=1)
        self.assertFalse((self.root / "r.json").exists())

    def test_python_entrypoint_with_relative_paths(self):
        script = Path(project_cli.__file__).resolve()
        result = subprocess.run(
            [sys.executable, "-X", "utf8", str(script), "scan", self.src.name, "-o", self.before.name],
            cwd=self.root,
            check=False,
            timeout=30,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout + result.stderr, b"")
        self.assertEqual(load_project(self.before)["paths"], [str(self.src)])


if __name__ == "__main__":
    unittest.main()
