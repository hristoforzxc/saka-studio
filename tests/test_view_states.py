"""Qt states that distinguish missing input, filtered rows and incomplete results."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QPushButton

from data_rows import read_rows
from data_view import DataView
from folder_diff import PARTIAL_WARNING, compare_folders
from folder_view import FolderView
from project_core import scan
from project_view import ProjectView


class ViewStatesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(cls.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="SakaViews-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.host = Mock(report={})
        self.host.job.process = None

    def project(self):
        for name in ("зима.csv", "лето.csv", "зима.ini"):
            (self.root / name).write_text(name, encoding="utf8")
        paths = [str(self.root)]
        result = scan(paths)
        self.assertFalse(result["errors"])
        view = ProjectView(self.host)
        self.addCleanup(view.deleteLater)
        view.set_data(paths, result["files"], [], False, None)
        return view

    def test_project_total_survives_combined_filters(self):
        view = self.project()
        page = view.inventory
        self.assertTrue(page.count.isHidden())
        self.assertTrue(view.footer.isHidden())
        view.by_kind.setCurrentText("CSV")
        self.assertFalse(page.count.isHidden())
        self.assertEqual(page.count.text(), "2 из 3")
        for query, expected in (("зима", 1), ("весна", 0), ("", 2)):
            with self.subTest(query=query):
                page.search.setText(query)
                page.apply_filter()
                self.assertEqual(page.table.grid.rowCount(), expected)
                self.assertEqual(page.count.text(), f"{expected} из 3")
                self.assertEqual(view.tabs.tabText(0).split(), ["Файлы", "3"])
                self.assertEqual(view.export_btn.isEnabled(), bool(expected))
        view.by_kind.setCurrentIndex(0)
        self.assertTrue(page.count.isHidden())
        self.assertEqual(page.table.grid.rowCount(), 3)

    def test_failed_search_does_not_claim_no_matches(self):
        view = self.project()
        view.query.setText("пропуск")
        for errors in ([], ["Ошибка чтения"], []):
            view.find_btn.click()
            callback = self.host.job.start.call_args.args[2]
            callback({"hits": [], "errors": errors, "truncated": False})
            self.assertIs(view.tabs.currentWidget(), view.hits)
            self.assertEqual("Совпадений нет" in view.hit_label.text(), not errors)
            self.assertEqual(view.footer.isHidden(), not errors)
            self.assertEqual(view.log.table.grid.rowCount(), len(errors))

    def test_empty_value_is_distinct_from_no_selection_and_bad_encoding(self):
        path = self.root / "sample.json"
        path.write_bytes(b'{"name":""}')
        view = DataView(self.host)
        self.addCleanup(view.deleteLater)
        self.assertTrue(view.load_path(path))
        view.table.selectRow(1)
        self.assertEqual(view.preview.toPlainText(), "")
        self.assertEqual(view.preview.placeholderText(), "Пустое значение")
        self.assertTrue(view.copy_button.isEnabled())
        self.assertTrue(view.jump_button.isEnabled())
        view.search.setText("нет такого поля")
        view.listing.apply_filter()
        self.assertIn("фильтр", view.preview.placeholderText())
        self.assertFalse(view.copy_button.isEnabled())
        self.assertFalse(view.jump_button.isEnabled())
        view.encoding.setCurrentText("UTF-16 LE")
        self.assertIn("UTF-16 LE", view.warning.text())
        self.assertIn("Нет записей", view.preview.placeholderText())
        self.assertFalse(view.copy_button.isEnabled())
        view.encoding.setCurrentText("UTF-8")
        self.assertTrue(view.warning.isHidden())
        self.assertTrue(view.jump_button.isEnabled())
        self.assertEqual(view.table.grid.rowCount(), 2)

    def test_filter_and_copy_follow_the_displayed_format_after_fallback(self):
        path = self.root / "sample.json"
        path.write_bytes(b'{"name":42}')
        view = DataView(self.host)
        self.addCleanup(view.deleteLater)
        self.assertTrue(view.load_path(path))
        self.assertIn("пути", view.search.accessibleName())
        self.assertEqual(view.copy_button.accessibleName(), "Копировать значение")
        path.write_bytes(b'{"name":')
        self.assertTrue(view.load_path(path))
        self.assertIn("Показан текст", view.warning.text())
        self.assertIn("тексту", view.search.accessibleName())
        self.assertEqual(view.search.placeholderText(), view.search.accessibleName())
        self.assertEqual(view.copy_button.accessibleName(), "Копировать строку")
        self.assertEqual(view.table.extra_actions[1][0], view.copy_button.accessibleName())

    def test_table_limit_warning_names_the_limit_that_stopped_reading(self):
        for limit, expected, other in (("MAX_ROWS", "записей", "ячеек"), ("MAX_CELLS", "ячеек", "записей")):
            with self.subTest(limit=limit), patch("data_rows." + limit, 5):
                _, rows, warning = read_rows("a,b\n" * 6, "UTF-8", 0, "CSV")
                self.assertEqual(len(rows), 5 if limit == "MAX_ROWS" else 2)
                self.assertIn(f"5 {expected}", warning)
                self.assertNotIn(other, warning)

    def test_folder_messages_distinguish_empty_equal_and_partial_results(self):
        left, right = self.root / "До", self.root / "После"
        left.mkdir()
        right.mkdir()
        view = FolderView(self.host)
        self.addCleanup(view.deleteLater)
        buttons = [view.findChild(QPushButton, name + "Browse") for name in ("folderLeft", "folderRight")]
        self.assertNotEqual(buttons[0].accessibleName(), buttons[1].accessibleName())
        view.left.setText(str(left))
        self.assertIn("Стало", view.message.text())
        view.right.setText(str(right))

        def compare():
            view.run_btn.click()
            callback = self.host.job.start.call_args.args[2]
            callback(compare_folders(left, right))
            self.assertEqual(view.table.grid.rowCount(), 0)
            return view.message.text()

        self.assertEqual(compare(), "В обеих папках нет файлов.")
        for folder in (left, right):
            (folder / "файл").write_bytes(b"sample")
        self.assertEqual(compare(), "Изменений нет.")
        with patch("project_core.MAX_BYTES", 6):
            self.assertEqual(compare(), PARTIAL_WARNING)
        self.assertFalse(view.issues.isHidden())
        self.assertEqual(compare(), "Изменений нет.")
        self.assertTrue(view.issues.isHidden())
