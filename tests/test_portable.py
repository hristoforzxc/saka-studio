"""Portable snapshots keep relative metadata until the user chooses a root."""

import csv
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QItemSelectionModel
from PySide6.QtWidgets import QApplication, QFileDialog

import project_cli
from project_core import scan
from project_io import dump_project, load_project, read_project
from project_view import LOCAL_FILTER, PORTABLE_FILTER, ProjectView


class SnapshotFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Saka перенос ")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.root = self.dir / "Старая папка"
        self.name = "Данные/файл 1.txt"
        self.file = self.root / self.name
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b"hello world")
        self.paths = [str(self.root)]
        self.files = scan(self.paths)["files"]
        self.before = self.dir / "до.saka"
        self.after = self.dir / "после.saka"
        self.result = self.dir / "итог.json"
        self.before.write_bytes(dump_project(self.paths, self.files, portable=True))


class PortableTest(SnapshotFixture):
    def command(self, *args, code=0):
        with redirect_stderr(io.StringIO()) as error:
            actual = project_cli.main([str(a) for a in args])
        self.assertEqual(actual, code, error.getvalue())
        self.assertNotIn(self.dir.name, error.getvalue())

    def test_relative_snapshot_does_not_modify_inventory_or_touch_members(self):
        self.assertEqual(self.files[0]["path"], str(self.file))
        raw = self.before.read_text(encoding="utf-8")
        for value in (self.root.name, self.dir.name, "hello world"):
            self.assertNotIn(value, raw)
        self.assertEqual(json.loads(raw)["version"], 2)
        self.file.unlink()
        with patch("project_io.checked_path", return_value=self.before) as check:
            data = read_project(self.before)
            check.assert_called_once_with(self.before)
            self.assertTrue(data["portable"])
            self.assertEqual(data["paths"], ["."])
            self.assertEqual(data["files"][0]["path"], self.name)
        with self.assertRaises(ValueError):
            load_project(self.before)
        self.assertEqual(load_project(self.before, root=self.root)["files"], self.files)

    def test_root_must_be_one_folder_and_snapshot_type_must_match(self):
        for paths in ([self.file], [self.root, self.file], []):
            with self.assertRaises(ValueError):
                dump_project(paths, [], portable=True)
        with self.assertRaises(ValueError):
            load_project(self.before, root=self.file)
        self.after.write_bytes(dump_project(self.paths, self.files))
        with self.assertRaises(ValueError):
            load_project(self.after, root=self.root)
        for args in (
            ("scan", self.file, "--portable", "-o", self.dir / "bad.saka"),
            ("scan", self.root, self.dir, "--portable", "-o", self.dir / "bad.saka"),
            ("search", self.before, "world", "-o", self.result),
            ("search", self.after, "world", "--root", self.root, "-o", self.result),
            ("diff", self.before, self.after, "-o", self.result),
        ):
            self.command(*args, code=2)
            self.assertFalse(args[-1].exists())

    def test_invalid_members_rejected_before_root_is_requested(self):
        raw = json.loads(self.before.read_bytes())
        for name in (
            "", None, 0, ".", "../file", "x/../../file", "./file", "x//file", "x/", "x./file",
            "/file", "//host/share", "C:/file", "C:file", r"a\b", "a:b", "file ", "AUX", "nul.txt",
            "x/CON/child", "x/\n", "x/\x00", "x/*", "x/?", "x/\ud800", "a" * 2049,
        ):
            with self.subTest(name=name):
                raw["files"][0]["path"] = name
                self.after.write_text(json.dumps(raw), encoding="utf-8")
                with self.assertRaises(ValueError):
                    read_project(self.after)
        raw["files"][0]["path"] = self.name
        for sources in ([], ["./"], [str(self.root)], [".", "."]):
            self.after.write_text(json.dumps({**raw, "paths": sources}), encoding="utf-8")
            with self.assertRaises(ValueError):
                read_project(self.after)

    def test_search_after_folder_move_uses_relative_paths_and_checks_sha256(self):
        moved = self.root.rename(self.dir / "В другом месте")
        self.command("search", self.before, "world", "--root", moved, "-o", self.result)
        doc = json.loads(self.result.read_bytes())
        self.assertEqual(doc["hits"][0]["path"], self.name)
        self.assertEqual(doc["hits"][0]["offset"], 6)
        output = self.dir / "результат.csv"
        self.command("search", self.before, "world", "--root", moved, "-o", output)
        with output.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(next(csv.DictReader(stream, delimiter=";"))["path"], self.name)
        altered = moved / self.name
        stamp = altered.stat().st_mtime_ns
        altered.write_bytes(b"other world")
        os.utime(altered, ns=(stamp, stamp))
        self.assertEqual(altered.stat().st_mtime_ns, stamp)
        stale = self.dir / "stale.json"
        self.command("search", self.before, "world", "--root", moved, "-o", stale, code=3)
        doc = json.loads(stale.read_bytes())
        self.assertEqual(doc["hits"], [])
        self.assertEqual(doc["error_count"], 1)
        self.assertTrue(doc["partial"])

    def test_diff_relocated_snapshots_offline_and_propagate_partial(self):
        other = self.dir / "Копия"
        dest = other / self.name
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"updated")
        self.command("scan", "--portable", other, "-o", self.after)
        doc = json.loads(self.after.read_bytes())
        self.assertEqual(doc["paths"], ["."])
        self.file.unlink()
        dest.unlink()
        self.command("diff", self.before, self.after, "-o", self.result)
        changes = json.loads(self.result.read_bytes())["changes"]
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["status"], "changed")
        self.assertEqual(changes[0]["path"], self.name)
        self.assertEqual(changes[0]["old_path"], self.name)
        partial = self.dir / "partial.saka"
        partial.write_bytes(dump_project(self.paths, self.files, partial=True, portable=True))
        self.assertTrue(load_project(partial, root=self.root)["partial"])
        out = self.dir / "partial.json"
        self.command("diff", partial, self.after, "-o", out, code=3)
        self.assertEqual(json.loads(out.read_bytes()), {"changes": changes, "partial": True})


class PortableViewTest(SnapshotFixture):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(cls.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def setUp(self):
        super().setUp()
        self.host = Mock(path=None, parents=[])
        self.host.diff.other = None
        self.host.job.process = None
        self.view = ProjectView(self.host)
        self.addCleanup(self.view.deleteLater)
        self.view.set_data(self.paths, self.files, [], False, None)

    def test_cancel_keeps_current_project_and_bad_metadata_never_requests_a_root(self):
        with patch.object(QFileDialog, "getExistingDirectory", return_value="") as dialog:
            self.view.load_snapshot(self.before)
            dialog.assert_called_once()
            self.assertIs(self.view.files, self.files)
            self.host.job.stop.assert_not_called()
            self.host.alert.assert_not_called()
            self.after.write_bytes(b"{}")
            self.view.load_snapshot(self.after)
            self.host.alert.assert_called_once()
            self.assertEqual(dialog.call_count, 1)
            self.assertIs(self.view.files, self.files)

    def test_save_dialog_selection_reopen_and_refresh_preserve_preference(self):
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.after), PORTABLE_FILTER)):
            self.view.save_btn.click()
        self.assertEqual(self.before.read_bytes(), self.after.read_bytes())
        moved = self.root.rename(self.dir / "Новая папка")
        self.view.reset()
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(moved)):
            self.view.load_snapshot(self.after)
        self.host.job.start.assert_not_called()
        self.assertEqual(self.view.paths, [str(moved)])
        self.assertEqual(self.view.files[0]["path"], str(moved / self.name))
        self.view.refresh()
        self.host.job.start.call_args.args[2](scan([str(moved)]))
        self.assertTrue(self.view.portable)
        local = self.dir / "local.saka"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(local), LOCAL_FILTER)) as save:
            self.view.save_dialog()
            self.assertEqual(save.call_args.args[3].split(";;")[0], PORTABLE_FILTER)
        self.assertFalse(self.view.portable)
        self.assertEqual(load_project(local)["paths"], [str(moved)])
        self.host.alert.assert_not_called()

    def test_folder_diff_uses_explicit_root_and_current_digest(self):
        moved = self.root.rename(self.dir / "Следующая версия")
        (moved / self.name).write_bytes(b"new bytes")
        files = scan([str(moved)])["files"]
        self.view.set_data([str(moved)], files, [], False, None)
        with (
            patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.before), "")),
            patch.object(QFileDialog, "getExistingDirectory", return_value=str(moved)),
        ):
            self.view.diff_dialog()
        row = self.view.delta.table.grid.rows[0]
        self.assertEqual(row[:2], ("Изменён", str(moved / self.name)))
        self.view.open_change(row)
        self.host.open_path.assert_called_once_with(moved / self.name, expected_hash=files[0]["sha256"])

    def test_comparison_passes_both_snapshot_digests(self):
        (self.root / "second.txt").write_bytes(b"another")
        self.view.set_data(self.paths, scan(self.paths)["files"], [], False, None)
        table = self.view.inventory.table
        table.selectRow(0)
        flags = QItemSelectionModel.SelectionFlag
        table.selectionModel().select(table.model().index(1, 0), flags.Select | flags.Rows)
        self.view.compare_pair()
        call = self.host.open_path.call_args
        self.assertEqual(call.kwargs["expected_hash"], self.view.index[str(call.args[0])]["sha256"])
        other = self.view.index[str(call.kwargs["compare_with"])]
        self.assertEqual(call.kwargs["expected_other_hash"], other["sha256"])
