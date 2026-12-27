"""Inventory, traversal and streaming search against temporary, generated files."""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import project_core as core


class ProjectCoreTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Saka Project-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "пример.bin"

    def test_directory_mixed_sources_and_duplicate_contents(self):
        nested = self.root / "подпапка"
        nested.mkdir()
        data = "Текстовые данные".encode()
        self.path.write_bytes(data)
        copy = nested / "копия.txt"
        copy.write_bytes(data)
        empty = nested / "ноль"
        empty.touch()
        result = core.scan([self.root, self.path, nested, self.path, self.root])
        self.assertFalse(result["truncated"])
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["files"]), 3)
        files = {item["path"]: item for item in result["files"]}
        for path in (copy, self.path):
            item = files[str(path)]
            self.assertEqual(item["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(item["size"], len(data))
            self.assertEqual(item["mtime_ns"], path.stat().st_mtime_ns)
            self.assertEqual(item["kind"], "Текст UTF-8")
        self.assertEqual(files[str(empty)]["kind"], "Пустой файл")
        self.assertEqual(files[str(empty)]["sha256"], hashlib.sha256(b"").hexdigest())

    def test_format_signatures_and_extensions(self):
        cases = {
            "file.json": (b"%PDF-1.7", "PDF"),
            "data.bin": (b"\x89PNG\r\n\x1a\n", "PNG"),
            "data.csv": (b"a,b\n1,2", "CSV"),
            "data.zip": (b"PK\x03\x04", "ZIP"),
            "test.foo": (b"SQLite format 3\0", "SQLite"),
            "data.wav": (b"RIFF\0\0\0\0WAVE", "WAVE"),
        }
        for name, (data, _) in cases.items():
            (self.root / name).write_bytes(data)
        result = core.scan([str(self.root)])
        self.assertEqual(
            {Path(r["path"]).name: r["kind"] for r in result["files"]},
            {name: expected for name, (_, expected) in cases.items()},
        )

    def test_link_and_linked_parent_are_skipped(self):
        real = self.root / "real"
        real.mkdir()
        (real / "x").write_bytes(b"test")
        link = self.root / "alias"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(real), str(link))
        else:
            link.symlink_to(real, target_is_directory=True)
        nested = core.scan([link / "x", link])
        self.assertEqual(nested["files"], [])
        self.assertEqual(len(nested["errors"]), 2)
        with self.assertRaises(ValueError):
            core.checked_path(link / "x")
        walked = core.scan([self.root])
        self.assertEqual([r["path"] for r in walked["files"]], [str(real / "x")])
        self.assertTrue(walked["errors"])

    def test_invalid_paths_and_missing_sources_are_reported(self):
        self.path.touch()
        invalid = ["", "bad\x00path", "a" * (core.MAX_PATH_CHARS + 1)]
        if os.name == "nt":
            invalid.extend([r"\\example\share\file", r"\\.\NUL", r"C:\folder\file.txt:other", r"C:\aux.txt"])
            invalid.extend([str(self.path) + ".", str(self.path) + " "])
        for value in invalid:
            with self.assertRaises(ValueError):
                core.local_path(value)
        result = core.scan([*invalid, self.root / "отсутствует", self.path])
        self.assertEqual(len(result["errors"]), len(invalid) + 1)
        self.assertEqual(len(result["files"]), 1)

    def test_streaming_text_across_boundaries(self):
        text = "ёж 🐈"
        for mode, encoding in core.ENCODINGS.items():
            with self.subTest(mode=mode), patch.object(core, "BLOCK_SIZE", 5):
                encoded = text.encode(encoding)
                self.path.write_bytes(b"x" * 3 + encoded + b"---" + encoded)
                files = core.scan([self.path])["files"]
                result = core.search(files * 2, text, mode)
                self.assertEqual(result["errors"], [])
                self.assertEqual([r["offset"] for r in result["hits"]], [3, 6 + len(encoded)])
                for hit in result["hits"]:
                    self.assertEqual(hit["length"], len(encoded))
                    self.assertIn(text, hit["preview"])
                    self.assertEqual(hit["path"], str(self.path))

    def test_hex_overlap_across_multiple_files(self):
        other = self.root / "второй.dat"
        self.path.write_bytes(b"ababa")
        other.write_bytes(b"0aba")
        files = core.scan([self.path, other])["files"]
        with patch.object(core, "BLOCK_SIZE", 2):
            hits = core.search(files, r"\x61 0x62,61", "HEX")["hits"]
        self.assertEqual(
            [(r["path"], r["offset"]) for r in hits],
            [(str(self.path), 0), (str(self.path), 2), (str(other), 1)],
        )
        self.assertTrue(all("61 62 61" in r["preview"] for r in hits))

    def test_invalid_queries(self):
        for query, mode in (
            ("", "UTF-8"),
            (" ", "HEX"),
            ("f", "HEX"),
            ("XX", "HEX"),
            ("A", "unknown"),
            ("x" * (core.MAX_QUERY + 1), "UTF-8"),
        ):
            with self.assertRaises(ValueError):
                core.search([], query, mode)
        self.assertEqual(core.search_bytes(" ", "UTF-8"), b" ")

    def test_changed_file_is_excluded_even_if_size_and_time_match(self):
        self.path.write_bytes(b"initial")
        files = core.scan([self.path])["files"]
        saved = files[0]["mtime_ns"]
        self.path.write_bytes(b"altered")
        os.utime(self.path, ns=(saved, saved))
        self.assertEqual(self.path.stat().st_mtime_ns, saved)
        for query in ("altered", "initial"):
            found = core.search(files, query, "UTF-8")
            self.assertTrue(found["errors"])
            self.assertEqual(found["hits"], [])
        self.path.unlink()
        self.assertTrue(core.search(files, "initial", "UTF-8")["errors"])

    def test_limits_mark_only_incomplete_results(self):
        self.path.write_bytes(b"aaa")
        other = self.root / "other"
        other.write_bytes(b"bbb")
        with patch.object(core, "MAX_FILES", 1):
            limited = core.scan([self.path, other])
            self.assertTrue(limited["truncated"])
            self.assertEqual(len(limited["files"]), 1)
            self.assertFalse(core.scan([self.path])["truncated"])
        with patch.object(core, "MAX_BYTES", 3):
            self.assertTrue(core.scan([self.root])["truncated"])
            self.assertFalse(core.scan([other])["truncated"])
            oversize = self.root / "big"
            oversize.write_bytes(b"1234")
            result = core.scan([oversize, other])
            self.assertTrue(result["truncated"])
            self.assertEqual([item["path"] for item in result["files"]], [str(other)])
        with patch.object(core, "MAX_HITS", 2), patch.object(core, "BLOCK_SIZE", 1):
            files = core.scan([self.root])["files"]
            result = core.search(files, "a", "UTF-8")
            self.assertTrue(result["truncated"])
            self.assertEqual([r["offset"] for r in result["hits"]], [0, 1])
            self.assertFalse(core.search(files, "aa", "UTF-8")["truncated"])
        with patch.object(core, "MAX_ERRORS", 1):
            bad = core.scan([self.root / "missing", self.root / "missing2"])
            self.assertTrue(bad["truncated"])
            self.assertEqual(len(bad["errors"]), 1)


if __name__ == "__main__":
    unittest.main()
