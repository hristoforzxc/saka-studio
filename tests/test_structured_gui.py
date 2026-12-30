"""Structured comparison views, user-selected keys and standalone reports."""

import csv
import io
import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

from pages import Differences
from reports import html_report, json_report, prepare


def sample(**changes):
    data = {
        "format": "CSV", "available": True, "warning": "", "key": "id", "columns": ["id", "name", "Авто"],
        "added": 1, "removed": 1, "changed": 1, "total": 3, "truncated": False,
        "rows": [
            ("Изменено", 'id="1" · name', "<old>", "=new", 37, 5, 41, 4),
            ("Добавлено", 'id="3"', "", "new", -1, 0, 56, 3),
            ("Удалено", 'id="2"', "old", "", 52, 3, -1, 0),
        ],
    }
    data.update(changes)
    return data


class StructuredGuiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(cls.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def setUp(self):
        self.host = Mock(display_name="first.csv", report={"size": 150})
        self.page = Differences(self.host)
        self.page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.page.resize(750, 370)
        self.page.show()
        self.addCleanup(self.page.deleteLater)
        self.result = {
            "changed": 1, "count": 1, "regions": [(5, 1, "00", "01")],
            "text": {"summary": "Строки отличаются", "rows": [(1, 1, "Изменено", "a", "b", 0, 1)]},
            "structured": sample(),
        }
        self.page.compare(Path("second.csv"), "expected-digest")

    def complete(self):
        callback = self.host.run.call_args.args[2]
        callback(self.result)
        self.app.processEvents()

    def test_sorted_filtered_navigation_and_csv(self):
        self.complete()
        page = self.page
        table = page.data_rows.table
        self.assertEqual(page.view.currentText(), "Данные")
        self.assertIn("Ключ «id»", page.message.text())
        self.assertTrue(page.key.isVisible())
        self.assertFalse(page.grab().isNull())
        table.sortByColumn(1, Qt.SortOrder.DescendingOrder)
        page.search.setText("old")
        page.find_next(True)
        self.assertEqual(table.current()[4], 37)
        table.picked.emit(table.current())
        self.host.navigate.assert_called_once_with(37, "hex", 5)
        page.find_next(False)
        self.assertEqual(table.current()[4], 52)
        rows = list(csv.reader(io.StringIO(table.csv_bytes().decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(rows[0], ["Изменение", "Путь", "Было", "Стало"])
        self.assertEqual([r[0] for r in rows[1:]], ["Удалено", "Изменено"])
        self.assertEqual(rows[2][-1], "'=new")
        page.search.setText("Добавлено")
        page.find_next(False)
        table.picked.emit(table.current())
        self.host.navigate.assert_called_once()
        self.assertIn("во втором файле", self.host.status.call_args.args[0])
        page.search.setText("несуществующее значение")
        page.find_next(False)
        self.host.focus_search.assert_called_once()

    def test_reselect_key_after_failure_and_keep_existing_results_until_commit(self):
        page = self.page
        self.complete()
        page.key.setCurrentIndex(2)
        page.key.activated.emit(2)
        args = self.host.run.call_args.kwargs
        self.assertEqual(args["expected_hash"], "expected-digest")
        self.assertEqual(args["other"], Path("second.csv").absolute())
        self.assertEqual(args["key"], "name")
        self.assertEqual(page.key.currentData(), "")
        self.assertEqual(page.data_rows.table.grid.rowCount(), 3)
        self.result["structured"] = sample(available=False, warning="Повтор ключа", rows=[])
        self.complete()
        self.assertEqual(page.key.currentData(), "name")
        self.assertTrue(page.key.isVisible() and page.warning.isVisible())
        self.assertTrue(page.stack.isHidden())
        self.assertNotIn("совпадают", page.message.text())
        page.key.activated.emit(3)
        self.assertEqual(self.host.run.call_args.kwargs["key"], "Авто")
        self.result["structured"] = sample(key="Авто")
        self.complete()
        self.assertEqual(page.key.currentIndex(), 3)
        self.assertNotIn("Ключ «Авто»", page.message.text())
        page.key.activated.emit(0)
        self.assertEqual(self.host.run.call_args.kwargs["key"], "")

    def test_no_structured_changes_preserves_byte_and_line_views(self):
        self.result["structured"] = sample(total=0, changed=0, added=0, removed=0, rows=[])
        self.complete()
        page = self.page
        self.assertTrue(page.stack.isHidden())
        self.assertIn("Данные совпадают", page.message.text())
        page.view.setCurrentIndex(1)
        self.assertIs(page.search, page.text_rows.search)
        self.assertTrue(page.stack.isVisible())
        self.assertTrue(page.key.isHidden())
        page.view.setCurrentIndex(0)
        self.assertIs(page.search, page.listing.search)
        self.assertIn("байтов", page.message.text())
        page.clear()
        self.assertIsNone(page.other)
        self.assertEqual(page.data_rows.table.grid.rowCount(), 0)
        self.assertEqual(page.key.count(), 0)

    def test_minified_json_and_unavailable_fallback(self):
        page = self.page
        self.result["structured"] = sample(available=False, warning="Неверный JSON", columns=[], rows=[])
        self.complete()
        self.assertEqual(page.view.currentIndex(), 1)
        self.assertTrue(page.warning.isVisible())
        self.assertTrue(page.key.isHidden())
        del self.result["text"]
        self.result["structured"] = sample(format="JSON", key="", columns=[])
        self.complete()
        self.assertEqual(page.view.currentIndex(), 2)
        self.assertFalse(page.view.model().item(1).isEnabled())
        self.assertTrue(page.warning.isHidden())
        del self.result["structured"]
        self.complete()
        self.assertEqual(page.view.currentIndex(), 0)
        self.assertTrue(page.view.isHidden())
        self.assertTrue(page.listing.isVisible())

    def test_html_escapes_paths_and_values_and_preserves_offsets_only_in_json(self):
        report = {
            "format": "CSV", "size": 150, "arch": "", "entry": -1, "base": -1, "entropy": 1, "sampled": False,
            "sha256": "a" * 64, "meta": {}, "warnings": [], "heat": [], "sections": [], "symbols": [], "methods": [],
            "resources": [], "members": [], "strings": [],
        }
        rows = sample()["rows"] * 400
        self.result["structured"] = sample(key="<id>", warning="<note>", total=12_000, truncated=True, rows=rows)
        self.complete()
        data = prepare("first.csv", report, [], self.page)
        html = html_report(data).decode()
        self.assertIn("Ключ «&lt;id&gt;»", html)
        self.assertIn("&lt;note&gt;", html)
        self.assertIn("id=&quot;1&quot; · name", html)
        self.assertIn("<td>&lt;old&gt;</td><td>=new</td></tr>", html)
        self.assertIn("первые 1\u202f000 записей", html)
        self.assertIn("первые 1\u202f200", html)
        self.assertEqual(json.loads(json_report(data))["comparison"]["structured"]["rows"][0][4:], [37, 5, 41, 4])
        data["comparison"]["structured"] = sample(total=0, rows=[])
        self.assertIn("Данные совпадают", html_report(data).decode())
        data["comparison"]["structured"] = sample(available=False, warning="Ошибка данных", rows=[])
        diagnostic = html_report(data).decode()
        self.assertNotIn("Данные совпадают", diagnostic)
        self.assertIn("Ошибка данных", diagnostic)
