"""Check release contents using private temporary fixtures and no external commands."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import package_release as release


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.dist = self.root / "готовая сборка"
        self.dist.mkdir()
        self.output = self.dist / "поставка.zip"
        for name in release.RESOURCES:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
        for name in release.EXECUTABLES:
            (self.dist / name).write_bytes(name.encode())
        self.enterContext(patch.object(release, "ROOT", self.root))

    def test_manifest_and_explicit_files_only(self):
        (self.dist / "studio.ini").write_bytes(b"private")
        (self.root / "local.saka").write_bytes(b"private")
        result = self.root / "report.json"
        result.write_bytes(b"{}")
        release.package(self.dist, self.output, validation=result)
        with ZipFile(self.output) as archive:
            self.assertIsNone(archive.testzip())
            rows = archive.read(release.MANIFEST).decode().splitlines()
            names = {line.split("  ", 1)[1] for line in rows}
            self.assertEqual(names, {*release.RESOURCES, *release.EXECUTABLES, "validation.json"})
            self.assertEqual(len(archive.namelist()), len(names) + 1)
            for row in rows:
                digest, name = row.split("  ", 1)
                self.assertEqual(hashlib.sha256(archive.read(release.PREFIX + name)).hexdigest(), digest)

    def test_repeated_packaging_preserves_existing_file(self):
        release.package(self.dist, self.output)
        original = self.output.read_bytes()
        with self.assertRaises(FileExistsError):
            release.package(self.dist, self.output)
        second = self.dist / "вторая.zip"
        release.package(self.dist, second)
        self.assertEqual(self.output.read_bytes(), original)
        self.assertEqual(second.read_bytes(), original)

    def test_missing_input_never_publishes_partial_archive(self):
        (self.dist / "SakaCLI.exe").unlink()
        with self.assertRaises(ValueError):
            release.package(self.dist, self.output)
        self.assertFalse(self.output.exists())

    def test_failed_verification_leaves_no_archive_or_temp_directory(self):
        with (
            patch.object(release, "verify_archive", side_effect=ValueError("CRC")),
            self.assertRaisesRegex(ValueError, "CRC"),
        ):
            release.package(self.dist, self.output)
        self.assertEqual({p.name for p in self.dist.iterdir()}, set(release.EXECUTABLES))
