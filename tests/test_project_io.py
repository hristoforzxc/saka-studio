"""Snapshot tests use local temporary files only; members can be offline."""

import codecs
import csv
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import project_io as snapshots
from project_core import scan


class ProjectIOTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="SakaProject-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = self.root / "Мои данные"
        self.project = self.root / "Сохранённый проект.json"

    def record(self, name="пример.txt", data=b"sample", mtime=123):
        return {
            "path": str(self.source / name),
            "size": len(data),
            "mtime_ns": mtime,
            "kind": "Текст UTF-8",
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    def test_scan_roundtrip_when_offline(self):
        self.source.mkdir()
        file = self.source / "текст.txt"
        file.write_text("содержимое не экспортируется", encoding="utf-8")
        files = scan([str(self.source)])["files"]
        self.assertEqual(len(files), 1)
        data = snapshots.dump_project([self.source, self.source], files)
        self.assertNotIn("содержимое", data.decode())
        self.assertEqual(json.loads(data)["version"], 1)
        self.project.write_bytes(codecs.BOM_UTF8 + data)
        file.unlink()
        self.source.rmdir()
        with patch("project_io.checked_path", return_value=self.project) as checked:
            loaded = snapshots.load_project(str(self.project))
            checked.assert_called_once_with(str(self.project))
        self.assertEqual(loaded, {"paths": [str(self.source)], "files": files})
        self.assertEqual(snapshots.dump_project(**loaded), data)

    def test_partial_snapshot_roundtrip_and_compatibility(self):
        original = {"paths": [str(self.source)], "files": [self.record()]}
        full = snapshots.dump_project(**original)
        self.assertEqual(full, snapshots.dump_project(**original, partial=False))
        self.assertNotIn("partial", json.loads(full))
        partial = snapshots.dump_project(**original, partial=True)
        self.assertIs(json.loads(partial)["partial"], True)
        self.project.write_bytes(partial)
        loaded = snapshots.load_project(self.project)
        self.assertEqual(loaded, {**original, "partial": True})
        self.assertEqual(snapshots.dump_project(**loaded), partial)
        document = {**json.loads(full), "partial": False}
        self.project.write_text(json.dumps(document), encoding="utf-8")
        self.assertEqual(snapshots.load_project(self.project), original)

    def test_partial_snapshot_requires_boolean(self):
        paths, files = [self.source], []
        document = json.loads(snapshots.dump_project(paths, files))
        for bad in (0, 1, "true", "false", None, [], {}):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    snapshots.dump_project(paths, files, partial=bad)
                self.project.write_text(json.dumps({**document, "partial": bad}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    snapshots.load_project(self.project)

    def test_sources_may_be_files_or_empty_folders(self):
        sample = self.record(mtime=-100)
        paths = [sample["path"], str(self.root / "Пусто")]
        self.project.write_bytes(snapshots.dump_project(paths, [sample]))
        self.assertEqual(snapshots.load_project(self.project), {"paths": paths, "files": [sample]})
        snapshots.dump_project([self.source], [])
        for path in [self.root / "другой", self.root / "Мои данные 2" / "файл"]:
            with self.assertRaises(ValueError):
                snapshots.dump_project([self.source], [{**sample, "path": str(path)}])

    def test_invalid_schema_and_encoding(self):
        document = json.loads(snapshots.dump_project([self.source], [self.record()]))
        for key, value in [
            ("schema", "other"),
            ("version", True),
            ("version", 2),
            ("files", {}),
            ("paths", ""),
            ("extra", 0),
        ]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.project.write_text(json.dumps({**document, key: value}), encoding="utf-8")
                snapshots.load_project(self.project)
        for data in (
            b"{}",
            b"\xff",
            b"not JSON",
            b"[" * 2000 + b"]" * 2000,
            b'{"version": 2,' + json.dumps(document).encode()[1:],
        ):
            with self.assertRaises(ValueError):
                self.project.write_bytes(data)
                snapshots.load_project(self.project)

    def test_invalid_records(self):
        row = self.record()
        for field, value in (
            ("size", -1),
            ("size", False),
            ("size", 2**63),
            ("mtime_ns", 0.1),
            ("sha256", "F" * 63),
            ("sha256", "Z" * 64),
            ("kind", "X" * 129),
            ("kind", "text\n"),
            ("kind", ""),
            ("content", "secret"),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                snapshots.dump_project([self.source], [{**row, field: value}])
        with self.assertRaises(ValueError):
            snapshots.dump_project([self.source], [row, row])
        with self.assertRaises(ValueError):
            snapshots.dump_project([self.source], [{}])

    def test_invalid_paths_never_reach_members(self):
        document = json.loads(snapshots.dump_project([self.source], [self.record()]))
        paths = ["relative", "", str(self.source / ".." / "text"), str(self.source) + "\0"]
        if os.name == "nt":
            paths.extend(
                [
                    r"\\server\share\x",
                    "//server/share/x",
                    r"\\.\PhysicalDrive0",
                    r"\\?\C:\x",
                    r"C:\Temp\NUL.txt",
                    r"C:\Temp\x:stream",
                    r"C:relative",
                ]
            )
        for path in paths:
            document["paths"] = [path]
            document["files"][0]["path"] = path
            self.project.write_text(json.dumps(document), encoding="utf-8")
            with self.subTest(path=path), self.assertRaises(ValueError):
                snapshots.load_project(self.project)

    def test_size_and_count_limits(self):
        sample = self.record()
        data = snapshots.dump_project([self.source], [sample])
        self.project.write_bytes(data)
        with patch.object(snapshots, "MAX_SNAPSHOT_BYTES", len(data) - 1):
            with self.assertRaises(ValueError):
                snapshots.load_project(self.project)
            with self.assertRaises(ValueError):
                snapshots.dump_project([self.source], [sample])
        with self.assertRaises(ValueError):
            snapshots.dump_project([self.source] * (snapshots.MAX_SOURCES + 1), [])
        with self.assertRaises(ValueError):
            snapshots.dump_project([self.source], [sample] * (snapshots.MAX_FILES + 1))

    def test_compare_by_path_then_content(self):
        old = [self.record("a", b""), self.record("b", b"1"), self.record("c", b"2"), self.record("d", b"3")]
        new = [
            self.record("a", b"", 456),
            self.record("b", b"3"),
            self.record("e", b"2"),
            self.record("f", b"4"),
        ]
        result = snapshots.changes(old, new)
        self.assertEqual(
            [r["status"] for r in result], ["unchanged", "changed", "renamed", "added", "removed"]
        )
        self.assertEqual(result[0]["old_size"], 0)
        self.assertEqual(result[1]["sha256"], new[1]["sha256"])
        self.assertEqual(result[2]["old_path"], old[2]["path"])
        self.assertEqual(result[2]["path"], new[2]["path"])
        self.assertIsNone(result[3]["old_size"])
        self.assertEqual(result[4]["path"], old[3]["path"])
        self.assertIsNone(result[4]["size"])
        self.assertEqual(snapshots.changes([], []), [])

    def test_ambiguous_duplicates(self):
        old = [self.record(name) for name in ("a", "b", "c")]
        new = [self.record(name) for name in ("a", "d", "e")]
        for before, after in ((old, new), (old[:2], new), (old, new[:2])):
            result = snapshots.changes(before, after)
            self.assertEqual(len(result), len(before) + len(after) - 1)
            self.assertNotIn("renamed", [row["status"] for row in result])
        result = snapshots.changes(old[:2], new[:2])
        self.assertEqual([row["status"] for row in result], ["unchanged", "renamed"])

    def test_csv_excel(self):
        expressions = ["=1", " +x", "-1", "@SUM", "\t=1", "\r\n =2", "\ufeff=1", "＝1"]
        text = 'данные; "строка"\nещё'
        rows = [{"value": val, "count": -1} for val in expressions] + [{"value": text, "count": None}]
        data = snapshots.csv_bytes(rows, [("count", "Число"), ("value", "=Текст")])
        self.assertTrue(data.startswith(codecs.BOM_UTF8))
        csv_rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), delimiter=";"))
        self.assertEqual(csv_rows[0], ["Число", "'=Текст"])
        self.assertEqual(csv_rows[1:-1], [["-1", "'" + val] for val in expressions])
        self.assertEqual(csv_rows[-1], ["", text])
