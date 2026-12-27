"""Verify adapter errors, output bounds and cleanup without requiring third-party tools."""

import base64
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import engines


class AdapterTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="Saka тест ")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.file = self.root / "файл с пробелом.o"
        self.file.write_bytes(b"binary data")
        self.program = self.root / "tool.exe"
        self.program.write_bytes(b"fixture")
        self.enterContext(patch.object(engines, "contain_children"))

    def request(self, name, program=None):
        return {"file": self.file, "name": name, "paths": {name: program or self.program}, "offset": -1}

    def test_empty_installation_and_missing_tools(self):
        env = dict.fromkeys(("LOCALAPPDATA", "ProgramFiles", "JAVA_HOME", "PATH"), str(self.root))
        with patch.dict(os.environ, env), patch.object(Path, "home", return_value=self.root):
            paths = engines.installed_paths()
        self.assertEqual(len(engines.MODULES), 26)
        self.assertFalse(any(paths.values()))
        for name in engines.MODULES:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                engines.run_module({"name": name, "file": self.file, "paths": paths}, self.root)
        self.assertEqual(engines.recommended(paths, "PE32+ .NET"), [])

    def test_java_requirement_and_recommendations(self):
        paths = dict.fromkeys(engines.MODULES, self.program)
        self.assertFalse(engines.ready(paths, "JADX"))
        self.assertEqual(engines.recommended(paths, "PE32+ .NET")[0], "ILSpy")
        with self.assertRaisesRegex(ValueError, "java.exe"):
            engines.command("JADX", paths, self.file, self.root, 0)
        paths["Java"] = self.program
        self.assertIn("JADX", engines.recommended(paths, "Java Class"))
        self.assertEqual(engines.recommended(paths, "WebAssembly"), ["WABT"])
        with self.assertRaisesRegex(ValueError, "Неизвестный"):
            engines.run_module(self.request("Missing"), self.root)
        with self.assertRaisesRegex(ValueError, "совпадает"):
            engines.run_module(self.request("nm", self.file), self.root)

    def test_private_digest_mismatch_stops_before_launch(self):
        folder = self.root / "package"
        folder.mkdir()
        tool = folder / "tool.exe"
        expected_digest = hashlib.sha256(self.program.read_bytes()).hexdigest()
        tool.write_bytes(self.program.read_bytes())
        (self.root / "module-hashes.json").write_text(json.dumps({"package/tool.exe": expected_digest}))
        with (
            patch.object(engines, "ROOT", self.root),
            patch.object(engines, "private_modules", return_value=self.root),
            patch.object(engines, "_execute") as execute,
        ):
            engines.verify_private_module(tool)
            tool.write_bytes(b"different")
            with self.assertRaisesRegex(ValueError, "Изменился"):
                engines.run_module(self.request("size", tool), self.root)
            execute.assert_not_called()

    def test_ildasm_retries_only_rejected_switches(self):
        for flag in (b"/text", b"/nobar"):
            with self.subTest(flag=flag), patch.object(engines, "_execute") as run:
                run.side_effect = [
                    (1, b"INVALID COMMAND LINE OPTION: " + flag + b"\r\n"),
                    (0, b".class test"),
                ]
                result = engines.run_module(self.request("ILDasm"), self.root)
                self.assertEqual(result["entries"][0][3], ".class test")
                self.assertEqual(run.call_args.args[1], [str(self.program), "/utf8", str(self.file)])
                self.assertEqual(run.call_count, 2)
        with patch.object(engines, "_execute", return_value=(1, b"bad input")) as run:
            with self.assertRaisesRegex(ValueError, "bad input"):
                engines.run_module(self.request("ILDasm"), self.root)
            run.assert_called_once()

    def test_copy_cleanup_on_success_or_failure(self):
        def read_copy(name, args, work):
            self.assertEqual(args[-1], "input.bin")
            self.assertEqual((work / args[-1]).read_bytes(), self.file.read_bytes())
            return 0, b"ok"

        target = self.root / "input.bin"
        for name in ("objdump", "readelf", "nm", "size"):
            with self.subTest(name=name), patch.object(engines, "_execute", side_effect=read_copy):
                self.assertEqual(engines.run_module(self.request(name), self.root)["entries"][0][3], "ok")
                self.assertFalse(target.exists())
        with patch.object(engines, "_execute", side_effect=OSError), self.assertRaises(OSError):
            engines.run_module(self.request("size"), self.root)
        self.assertFalse(target.exists())
        with patch.object(engines, "COPY_LIMIT", 1), self.assertRaisesRegex(ValueError, "ASCII"):
            engines.run_module(self.request("size"), self.root)
        self.assertFalse(target.exists())
        target.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            engines.run_module(self.request("nm"), self.root)
        self.assertEqual(target.read_bytes(), b"keep")

    def test_copy_aborts_if_source_identity_changes(self):
        with (
            patch.object(os.path, "samestat", return_value=False),
            self.assertRaisesRegex(ValueError, "изменился"),
            engines._module_input("readelf", self.file, self.root),
        ):
            self.fail("unexpected module input")
        self.assertFalse((self.root / "input.bin").exists())

    def test_empty_partial_and_limited_output(self):
        with self.assertRaisesRegex(ValueError, "не вернул"):
            engines.parse_output("qpdf", self.root, "", 0)
        folder = self.root / "result"
        folder.mkdir()
        (folder / "a.xml").write_text("text")
        (folder / "AndroidManifest.xml").write_text("two")
        entries, notes = engines.parse_output("Apktool", self.root, "", 1)
        self.assertEqual(entries[0][0], "AndroidManifest.xml")
        self.assertIn("частичный", notes)
        with patch.object(engines, "OUTPUT_LIMIT", 4):
            entries, notes = engines.parse_output("Apktool", self.root, "", 0)
            self.assertEqual(len(entries), 1)
            self.assertIn("24 МиБ", notes)

    def test_truncated_table_and_error_message(self):
        token = base64.b64encode(b"test").decode("ascii")
        rows = f"LIMIT\n12\tff\t{token}\tERROR\t{token}\n"
        (self.root / "functions.tsv").write_text(rows, encoding="utf8")
        entries, notes = engines.parse_output("Ghidra", self.root, "", 0)
        self.assertEqual(entries[0][:3], ("test", "0xff", 12))
        self.assertIn("Ошибка", entries[0][3])
        self.assertIn("частично", notes)
        self.assertIn("600", notes)

    def test_real_child_output_boundary_and_locale(self):
        with patch.object(engines, "OUTPUT_LIMIT", 4):
            cmd = [sys.executable, "-c", "import os,sys;sys.stdout.write(os.environ['LC_ALL']*4)"]
            self.assertEqual(engines._execute("ExifTool", cmd, self.root), (0, b"CCCC"))
            cmd[-1] = "print('long output')"
            with self.assertRaisesRegex(ValueError, "превысил"):
                engines._execute("qpdf", cmd, self.root)
