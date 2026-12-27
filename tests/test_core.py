"""Regression checks on the embedded sample and generated, local test data."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

import neoncore
from analysis import analyze, binary, read_member, to_offset, to_va
from inspector import resolve_position, search_bytes
from reports import write_file

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo.sample"
CLI = Path(os.getenv("SAKA_CLI") or os.getenv("NEON_CLI") or ROOT / "build/dist/SakaCLI.exe").resolve()


class CoreTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="SakaTest-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.one = self.folder / "файл A.bin"
        self.two = self.folder / "файл Б.bin"

    def inspect(self, path):
        data = path.read_bytes()
        report = json.loads(neoncore.inspect(str(path), True))
        self.assertEqual(report["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(report["size"], len(data))
        self.assertEqual(sum(report["histogram"]), len(data))
        for start, encoding, length, value in report["strings"]:
            self.assertEqual(data[start : start + length].decode(encoding.replace(" ", "")), value)
        return report

    def test_entropy(self):
        for data, entropy in ((b"", 0), (b"A" * 4096, 0), (b"AB" * 4096, 1), (bytes(range(256)) * 512, 8)):
            self.one.write_bytes(data)
            self.assertEqual(self.inspect(self.one)["entropy"], entropy)

    def test_offsets_and_headers(self):
        report = self.inspect(DEMO)
        self.assertEqual(report["format"], "PE32+")
        self.assertGreater(len(report["functions"]), 0)
        for name, pos, length, *_ in report["fields"]:
            self.assertTrue(0 <= pos < pos + length <= report["size"], name)
        entry = report["entry"]
        self.assertEqual(to_offset(report, entry), report["start"])
        self.assertEqual(to_va(report, report["start"]), entry)
        self.assertEqual(resolve_position(hex(entry - report["base"]), "RVA", report), report["start"])
        with self.assertRaises(ValueError):
            resolve_position(str(report["size"]), "FILE", report)

    def test_encoding(self):
        text = "Привет, мир!"
        self.one.write_bytes(text.encode() + b"\x00" + text.encode("utf-16-le"))
        self.assertEqual(
            self.inspect(self.one)["strings"], [[0, "UTF-8", 21, text], [22, "UTF-16 LE", 24, text]]
        )
        self.one.write_bytes(b"\xfe\xff" + text.encode("utf-16-be"))
        self.assertIn([2, "UTF-16 BE", 24, text], self.inspect(self.one)["strings"])
        self.assertEqual(search_bytes(r"\x41 0x42,43", "HEX"), b"ABC")
        with self.assertRaises(ValueError):
            search_bytes("F", "HEX")

    def test_cross_block_and_wrap(self):
        n = 1 << 20
        data = b"xxababa" + b"\0" * (n - 9) + b"ababa" + b"\0" * (n + 7) + b"aba"
        self.one.write_bytes(data)
        for needle in (b"aba", b"bab", b"x", b"missing", b"\0\0a"):
            for start in (-1, 0, 1, 2, 3, n - 3, n - 2, n, n + 1, len(data), len(data) + 5):
                pivot = max(0, min(start, len(data)))
                fwd = data.find(needle, pivot)
                back = data.rfind(needle, 0, max(0, start + len(needle)))
                self.assertEqual(
                    neoncore.locate(str(self.one), needle, start, False),
                    fwd if fwd >= 0 else data.find(needle),
                )
                self.assertEqual(
                    neoncore.locate(str(self.one), needle, start, True),
                    back if back >= 0 else data.rfind(needle),
                )

    def test_comparison(self):
        n = 1 << 20
        self.one.write_bytes(b"x" * (n + 9))
        self.two.write_bytes(b"x" * (n - 3) + b"y" * 6 + b"x" * 6 + b"ab")
        result = json.loads(neoncore.compare(str(self.one), str(self.two)))
        self.assertEqual((result["changed"], result["count"]), (8, 2))
        self.assertEqual([row[:2] for row in result["regions"]], [[n - 3, 6], [n + 9, 2]])
        self.assertEqual(result["regions"][1][2], "")

    def test_archive(self):
        with zipfile.ZipFile(self.one, "w") as z:
            z.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
            z.writestr("текст.txt", "Привет")
        with binary(self.one) as (data, stamp):
            report = analyze(self.one, data, stamp)
        self.assertEqual(report["format"], "JAR")
        read_member(self.one, report["members"][1][1], self.two)
        self.assertEqual(self.two.read_text(encoding="utf8"), "Привет")

    def test_protected_export(self):
        self.one.write_bytes(b"initial")
        with self.assertRaises(ValueError):
            write_file(self.one, b"replace", [self.one])
        self.assertEqual(self.one.read_bytes(), b"initial")

    @unittest.skipUnless(CLI.is_file(), "Set SAKA_CLI to the compiled CLI path")
    def test_cli(self):
        self.one.write_bytes("Привет\nПривет".encode())
        self.two.write_bytes(self.one.read_bytes() + b"!!")

        def run(*args, code=0):
            r = subprocess.run(
                [CLI, *args],
                capture_output=True,
                check=False,  # Failure cases assert the exact exit code and diagnostic below.
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.assertEqual(r.returncode, code, r.stderr)
            return json.loads(r.stdout) if not code else r.stderr

        self.assertEqual(run("inspect", self.one), self.inspect(self.one))
        self.assertEqual(run("text", self.one, "Привет", "--back"), {"offset": 13, "length": 12})
        self.assertEqual(run("text", self.one, "Привет", "10", "--back")["offset"], 0)
        self.assertEqual(run("find", self.one, "d09f", "1")["offset"], 13)
        self.assertEqual(run("find", self.one, "FF")["offset"], -1)
        self.assertEqual(run("compare", self.one, self.two)["changed"], 2)
        self.assertTrue(run("find", self.one, "ZZ", code=2))
        self.assertTrue(run("inspect", self.folder / "нет", code=1))


if __name__ == "__main__":
    unittest.main()
