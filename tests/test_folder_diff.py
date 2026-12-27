"""Local tree comparisons, including incomplete reads and the CLI export contract."""

import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import project_cli
import project_core
from folder_diff import PARTIAL_WARNING, compare_folders


class FolderDiffTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Saka папки ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.left = self.root / "Версия 1"
        self.right = self.root / "Версия 10"
        for folder in (self.left, self.right):
            (folder / "данные").mkdir(parents=True)

    def command(self, output, code=0, *folders):
        arguments = [str(p) for p in folders or (self.left, self.right)]
        with redirect_stderr(io.StringIO()) as log:
            status = project_cli.main(["folders", *arguments, "-o", str(output)])
        self.assertEqual(status, code, log.getvalue())
        self.assertNotIn(str(self.root), log.getvalue())
        return log.getvalue()

    def test_relative_paths_counts_and_all_changes(self):
        nested = Path("данные") / "список.txt"
        for folder in (self.left, self.right):
            (folder / "список.txt").write_bytes(b"same")
        (self.left / nested).write_bytes(b"one")
        (self.right / nested).write_bytes(b"two")
        (self.left / "gone").write_bytes(b"-")
        (self.right / "added").write_bytes(b"++")
        (self.left / "before").write_bytes(b"file")
        (self.right / "данные" / "after").write_bytes(b"file")
        progress = []
        result = compare_folders(self.left, self.right, lambda count, size: progress.append((count, size)))
        self.assertTrue(progress)
        self.assertEqual(progress, sorted(progress))
        self.assertFalse(result["partial"])
        self.assertEqual(result["errors"], [])
        self.assertEqual((result["left_count"], result["right_count"], result["unchanged"]), (4, 4, 1))
        self.assertEqual((result["left_bytes"], result["right_bytes"]), (12, 13))
        self.assertNotIn(self.root.name, json.dumps(result, ensure_ascii=False))
        self.assertEqual(len(result["changes"]), 4)
        by_status = {row["status"]: row for row in result["changes"]}
        self.assertEqual(by_status["added"]["path"], "added")
        self.assertEqual(by_status["added"]["old_path"], "")
        self.assertEqual(by_status["removed"]["path"], "gone")
        self.assertEqual(by_status["removed"]["old_path"], "gone")
        self.assertEqual(by_status["renamed"]["old_path"], "before")
        self.assertEqual(by_status["renamed"]["path"], str(Path("данные") / "after"))
        pair = by_status["changed"]
        self.assertEqual(pair["old_path"], str(nested))
        self.assertEqual(pair["path"], str(nested))
        self.assertEqual((self.left / pair["old_path"]).read_bytes(), b"one")
        self.assertEqual((self.right / pair["path"]).read_bytes(), b"two")

    def test_empty_overlapping_and_identical_folders(self):
        self.assertEqual(compare_folders(self.left, self.right)["changes"], [])
        nested = self.left / "данные"
        (nested / "один").touch()
        result = compare_folders(self.left, self.left)
        self.assertEqual(result["unchanged"], 1)
        self.assertEqual(result["changes"], [])
        result = compare_folders(self.left, nested)
        self.assertEqual(result["left_count"], 1)
        self.assertEqual(result["right_count"], 1)
        self.assertEqual(result["changes"][0]["old_path"], str(Path("данные") / "один"))
        self.assertEqual(result["changes"][0]["path"], "один")

    def test_ambiguous_copies_are_not_renames(self):
        for name in ("one", "two"):
            (self.left / name).touch()
        (self.right / "three").touch()
        result = compare_folders(self.left, self.right)
        self.assertCountEqual([row["status"] for row in result["changes"]], ["added", "removed", "removed"])

    def test_partial_tree_keeps_only_confirmed_pairs(self):
        (self.left / "data").write_bytes(b"a")
        (self.right / "data").write_bytes(b"b")
        (self.left / "old").touch()
        (self.right / "new").touch()
        (self.right / "extra").write_bytes(b"x")
        (self.left / "large").write_bytes(b"12345")
        result = self.root / "разница.json"
        table = self.root / "итог.csv"
        with patch.object(project_core, "MAX_BYTES", 3):
            summary = compare_folders(self.left, self.right)
            self.assertTrue(summary["partial"])
            self.assertTrue(summary["errors"])
            self.assertEqual([r["status"] for r in summary["changes"]], ["changed"])
            self.assertIn(PARTIAL_WARNING, self.command(result, 3))
            self.assertIn(PARTIAL_WARNING, self.command(table, 3))
        document = json.loads(result.read_bytes())
        self.assertTrue(document["partial"])
        self.assertGreater(document["error_count"], 0)
        self.assertEqual(document["warning"], PARTIAL_WARNING)
        self.assertEqual(document["changes"], summary["changes"])
        self.assertNotIn("errors", document)
        self.assertNotIn(self.root.name, result.read_text(encoding="utf8"))
        with table.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual([r["status"] for r in csv.DictReader(stream, delimiter=";")], ["changed"])

    def test_both_trees_share_read_limits(self):
        for folder in (self.left, self.right):
            (folder / "x").write_bytes(b"abc")
        for limit, cap in [("MAX_FILES", 1), ("MAX_BYTES", 5), ("MAX_ENTRIES", 2)]:
            with self.subTest(limit=limit), patch.object(project_core, limit, cap):
                report = compare_folders(self.left, self.right)
                self.assertTrue(report["partial"])
                self.assertEqual(report["changes"], [])
                self.assertLessEqual(report["left_count"] + report["right_count"], 1)

    def test_link_is_not_treated_as_an_empty_folder(self):
        link = self.right / "link"
        (self.left / "x").touch()
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(self.left), str(link))
        else:
            link.symlink_to(self.left, target_is_directory=True)
        with self.assertRaises(ValueError):
            compare_folders(self.left, link)
        result = compare_folders(self.left, self.right)
        self.assertTrue(result["partial"])
        self.assertEqual(result["changes"], [])

    def test_output_is_relative_and_does_not_overwrite(self):
        (self.right / "=1+1.txt").touch()
        result = self.root / "разница.json"
        table = self.root / "итог.csv"
        self.command(result)
        contents = result.read_bytes()
        doc = json.loads(contents)
        self.assertFalse(doc["partial"])
        self.assertEqual(doc["error_count"], 0)
        self.assertEqual(doc["changes"][0]["path"], "=1+1.txt")
        self.command(table)
        with table.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter=";"))
        self.assertEqual(rows[0]["path"], "'=1+1.txt")
        self.command(result, 1, self.right, self.left)
        self.assertEqual(contents, result.read_bytes())

    def test_invalid_inputs_do_not_leave_an_output(self):
        result = self.root / "итог.json"
        file = self.root / "файл"
        file.touch()
        self.command(result, 1, self.left, file)
        self.command(result, 1, self.root / "missing", self.right)
        self.command(result, 2, self.left)
        self.command(result.with_suffix(".saka"), 2)
        self.assertFalse(result.exists())
        self.assertFalse(result.with_suffix(".saka").exists())

    def test_existing_files_in_both_trees_remain_intact(self):
        for folder, name in ((self.left, "данные.json"), (self.right, "таблица.csv")):
            source = folder / "данные" / name
            source.write_bytes(b"original")
            self.command(source, 1)
            self.assertEqual(source.read_bytes(), b"original")

    def test_partial_snapshot_diff_does_not_infer_renames_from_matching_bytes(self):
        before = self.root / "до.saka"
        after = self.root / "после.saka"
        original = self.left / "старое имя"
        original.write_bytes(b"unchanged content")
        with redirect_stderr(io.StringIO()):
            arguments = [str(self.left), str(self.left / "нет")]
            self.assertEqual(project_cli.main(["scan", *arguments, "-o", str(before)]), 3)
            original.rename(self.left / "новое имя")
            self.assertEqual(project_cli.main(["scan", str(self.left), "-o", str(after)]), 0)
        for old, new, suffix in ((before, after, "json"), (after, before, "csv")):
            output = self.root / ("diff." + suffix)
            with redirect_stderr(io.StringIO()) as errors:
                status = project_cli.main(["diff", str(old), str(new), "-o", str(output)])
            self.assertEqual(status, 3)
            self.assertIn(project_cli.SNAPSHOT_DIFF_WARNING, errors.getvalue())
            if suffix == "json":
                document = json.loads(output.read_bytes())
                self.assertTrue(document["partial"])
                rows = document["changes"]
            else:
                with output.open(encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.DictReader(stream, delimiter=";"))
            self.assertCountEqual([row["status"] for row in rows], ["added", "removed"])

    def test_windowless_entrypoint_with_relative_arguments(self):
        (self.left / "before").write_bytes(b"data")
        (self.right / "after").write_bytes(b"data")
        app = Path(project_cli.__file__).with_name("main.py")
        args = ["--project-cli", "folders", self.left.name, self.right.name, "-o", "разница.json"]
        process = subprocess.run(
            [sys.executable, "-X", "utf8", str(app), *args],
            cwd=self.root,
            check=False,
            capture_output=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout + process.stderr, b"")
        changes = json.loads((self.root / "разница.json").read_bytes())["changes"]
        self.assertEqual([row["status"] for row in changes], ["renamed"])
