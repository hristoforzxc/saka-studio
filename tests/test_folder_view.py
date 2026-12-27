"""Exercise the folder comparison widget without opening dialogs or spawning workers."""

import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

import project_core
from folder_diff import PARTIAL_WARNING, compare_folders
from folder_view import FolderView


class FolderViewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(cls.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="Saka сравнение ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.left, self.right = self.root / "До", self.root / "После"
        for folder in (self.left, self.right):
            (folder / "Раздел").mkdir(parents=True)
        self.host = Mock()
        self.host.job.process = None
        self.host.project.write.side_effect = lambda path, payload: path.write_bytes(payload)
        self.view = FolderView(self.host)
        self.addCleanup(self.view.deleteLater)
        self.view.set_paths(self.left, self.right)

    def start(self):
        self.view.run_btn.click()
        _, request, callback, _ = self.host.job.start.call_args.args
        self.assertEqual(request, {"mode": "project_folders", "left": self.left, "right": self.right})
        return callback

    def finish(self):
        callback = self.start()
        callback(compare_folders(self.left, self.right))
        self.assertTrue(self.view.export_btn.isEnabled())

    def test_partial_json_omits_local_diagnostics_and_rejects_csv(self):
        (self.left / "отчёт.txt").write_bytes(b"1")
        (self.right / "отчёт.txt").write_bytes(b"2")
        (self.right / "пропущен.txt").write_bytes(b"large")
        with patch.object(project_core, "MAX_BYTES", 2):
            self.finish()
        self.assertEqual(self.view.message.text(), PARTIAL_WARNING)
        self.assertFalse(self.view.issues.isHidden())
        self.view.issues.click()
        self.assertIn("пропущен.txt", self.host.alert.call_args.args[0])
        report = self.root / "неполный.json"
        self.view.save(report)
        raw = report.read_text(encoding="utf8")
        self.assertNotIn(self.root.name, raw)
        self.assertNotIn("пропущен.txt", raw)
        document = json.loads(raw)
        self.assertNotIn("errors", document)
        self.assertEqual(document["error_count"], 1)
        self.assertTrue(document["partial"])
        self.assertEqual(document["warning"], PARTIAL_WARNING)
        self.assertEqual([r["path"] for r in document["changes"]], ["отчёт.txt"])
        self.assertTrue(self.view.result["errors"])
        csv_target = self.root / "неполный.csv"
        with self.assertRaisesRegex(ValueError, "JSON"):
            self.view.save(csv_target)
        self.assertFalse(csv_target.exists())
        self.host.project.write.assert_called_once()

    def test_editing_paths_discards_old_rows_and_late_reply(self):
        (self.left / "старый").touch()
        self.finish()
        self.assertEqual(self.view.table.grid.rowCount(), 1)
        pending = self.start()
        stale = compare_folders(self.left, self.right)
        self.view.swap()
        self.assertEqual(self.view.left.text(), str(self.right))
        self.assertEqual(self.view.right.text(), str(self.left))
        pending(stale)
        self.assertIsNone(self.view.result)
        self.assertIsNone(self.view.roots)
        self.assertFalse(self.view.export_btn.isEnabled())
        self.assertEqual(self.view.table.grid.rowCount(), 0)
        with self.assertRaises(ValueError):
            self.view.save(self.root / "stale.json")
        self.host.project.write.assert_not_called()

    def test_export_honors_change_type_pending_filter_and_numeric_sort(self):
        for name, size in (("a.txt", 2), ("b.txt", 11), ("c.log", 20)):
            (self.left / "Раздел" / name).write_bytes(b"-")
            (self.right / "Раздел" / name).write_bytes(b"+" * size)
        (self.right / "Раздел" / "new.txt").touch()
        self.finish()
        self.view.kind.setCurrentText("Изменённые")
        self.view.table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        self.view.listing.search.setText("РАЗДЕЛ/ .txt")
        self.assertTrue(self.view.listing.timer.isActive())
        expected = [str(Path("Раздел") / name) for name in ("b.txt", "a.txt")]
        report = self.root / "изменения.json"
        self.view.save(report)
        self.assertFalse(self.view.listing.timer.isActive())
        document = json.loads(report.read_bytes())
        self.assertEqual(document["total_changes"], 4)
        self.assertEqual([r["path"] for r in document["changes"]], expected)
        self.assertEqual([r["size"] for r in document["changes"]], [11, 2])
        table = self.root / "изменения.csv"
        self.view.save(table)
        with table.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual([r["path"] for r in csv.DictReader(stream, delimiter=";")], expected)

    def test_moved_row_opens_both_files_with_their_expected_digests(self):
        old, new = self.left / "Раздел" / "первый.log", self.right / "второй.txt"
        contents = b"identical content"
        digest = hashlib.sha256(contents).hexdigest()
        old.write_bytes(contents)
        new.write_bytes(contents)
        self.finish()
        self.view.listing.search.setText("раздел/первый")
        self.view.listing.apply_filter()
        self.assertEqual(self.view.table.grid.rowCount(), 1)
        self.view.table.activated.emit(self.view.table.grid.index(0, 1))
        self.host.open_path.assert_called_once_with(
            old, compare_with=new, expected_hash=digest, expected_other_hash=digest
        )
        self.host.alert.assert_not_called()

    def test_modified_pair_uses_distinct_digests_and_missing_file_is_reported(self):
        old, new = self.left / "настройки", self.right / "настройки"
        old.write_bytes(b"first")
        new.write_bytes(b"second")
        self.finish()
        item = self.view.table.grid.raw(0)
        self.view.open_row(item)
        self.host.open_path.assert_called_once_with(
            old,
            compare_with=new,
            expected_hash=hashlib.sha256(b"first").hexdigest(),
            expected_other_hash=hashlib.sha256(b"second").hexdigest(),
        )
        new.unlink()
        self.view.open_row(item)
        self.host.alert.assert_called_once()
        self.host.open_path.assert_called_once()

    def test_output_cannot_be_saved_in_either_tree(self):
        self.finish()
        for root in (self.left, self.right):
            for target in (root / "отчёт.json", root / "Раздел" / "файлы.csv"):
                with self.subTest(target=target), self.assertRaisesRegex(ValueError, "за пределами"):
                    self.view.save(target)
                self.assertFalse(target.exists())
        self.host.project.write.assert_not_called()
        sibling = self.root / "После сравнения"
        sibling.mkdir()
        target = sibling / "отчёт.json"
        self.view.save(target)
        self.assertEqual(json.loads(target.read_bytes())["changes"], [])
