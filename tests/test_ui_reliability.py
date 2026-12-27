"""Regression tests for worker setup failures and exports while filters are pending."""

import csv
import io
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QProcess, Qt
from PySide6.QtWidgets import QApplication

from data_view import DataView
from jobs import Job
from widgets import FilterTable, Table


class UiReliabilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(cls.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def setUp(self):
        self.job = Job(None)
        self.addCleanup(self.job.stop, quiet=True)
        self.errors, self.activity = [], []
        self.job.failed.connect(self.errors.append)
        self.job.activity.connect(self.activity.append)
        self.callback = Mock()

    def assert_setup_failed(self):
        self.assertEqual(len(self.errors), 1)
        self.assertEqual(self.activity, [""])
        self.assertIsNone(self.job.directory)
        self.assertIsNone(self.job.process)
        self.assertIsNone(self.job.callback)
        self.assertFalse(self.job.timeout.isActive())
        self.assertFalse(self.job.poll.isActive())
        self.callback.assert_not_called()

    def test_temp_failure_does_not_start_process(self):
        with patch("jobs.tempfile.TemporaryDirectory", side_effect=PermissionError("denied")):
            self.job.start("Модули", {"mode": "discover"}, self.callback)
        self.assert_setup_failed()
        self.assertIn("временные файлы", self.errors[0])

    def test_incomplete_request_is_removed_and_next_job_can_start(self):
        paths = []

        def fail_write(path, *args, **kwargs):
            paths.append(path)
            path.write_bytes(b"{")
            raise OSError("disk full")

        with patch.object(Path, "write_text", new=fail_write):
            self.job.start("Поиск", {"mode": "project_search"}, self.callback)
        self.assert_setup_failed()
        self.assertEqual(paths[0].name, "project.json")
        self.assertFalse(paths[0].parent.exists())
        with patch.object(QProcess, "start") as start:
            self.job.start("Повтор", {"mode": "analyze"}, self.callback)
            start.assert_called_once()
            self.assertEqual(Path(start.call_args.args[1][-1]).name, "request.json")
            self.assertFalse(self.job.poll.isActive())
            self.assertTrue(self.job.timeout.isActive())

    def test_unserializable_request_does_not_leave_temporary_directory(self):
        recursive = {"mode": "project_scan"}
        recursive["value"] = recursive
        self.job.start("Чтение", recursive, self.callback)
        self.assert_setup_failed()
        self.assertIn("параметры", self.errors[0])

    def test_folder_job_uses_project_worker_and_stops_polling_on_cancel(self):
        request = {"mode": "project_folders", "left": "до", "right": "после"}
        with patch.object(QProcess, "start") as start:
            self.job.start("Сравнение", request, self.callback)
            start.assert_called_once()
            spec = Path(start.call_args.args[1][-1])
            self.assertEqual(spec.name, "project.json")
            self.assertEqual(json.loads(spec.read_bytes()), request)
            self.assertTrue(self.job.poll.isActive())
            self.assertTrue(self.job.timeout.isActive())
            self.job.stop()
        self.assertFalse(spec.parent.exists())
        self.assertFalse(self.job.poll.isActive())
        self.assertFalse(self.job.timeout.isActive())
        self.assertEqual(self.activity, ["Сравнение", ""])
        self.assertFalse(self.errors)
        self.callback.assert_not_called()

    def test_immediate_export_flushes_pending_data_filter_and_preserves_sort(self):
        view = DataView(Mock(report={}))
        self.addCleanup(view.deleteLater)
        view.available = True
        view.raw = "имя;город\nБ;Пермь\nА;Пермь\nВ;Уфа".encode()
        view.mode.setCurrentText("CSV")
        view.first_row_header.setChecked(True)
        view.table.sortByColumn(2, Qt.SortOrder.AscendingOrder)
        view.search.setText("пермь")
        self.assertTrue(view.listing.timer.isActive())
        self.assertEqual(len(view.table.grid.order), 3)
        result = view.table.csv_bytes().decode("utf-8-sig")
        self.assertFalse(view.listing.timer.isActive())
        exported = list(csv.reader(io.StringIO(result), delimiter=";"))
        self.assertEqual([row[2] for row in exported], ["имя", "А", "Б"])
        view.search.clear()
        self.assertIn("Уфа", view.table.csv_bytes().decode("utf-8-sig"))

    def test_extra_search_text_is_opt_in_and_never_added_to_csv(self):
        table = Table("example", ["Имя"], [0])
        listing = FilterTable(table, "Найти")
        self.addCleanup(listing.deleteLater)
        listing.set_rows([("one", "АРХИВ"), ("two", "Текст"), ("three", "Архив")])
        listing.search.setText("one архив")
        self.assertNotIn("one", table.csv_bytes().decode("utf-8-sig"))
        table.grid.extra_search_text = lambda row: row[-1]
        listing.search.setText("аРхИв one")
        result = table.csv_bytes().decode("utf-8-sig")
        self.assertIn("one", result)
        self.assertNotIn("АРХИВ", result)
        self.assertNotIn("three", result)
        self.assertEqual(table.grid.order, [0])

    def test_standalone_table_does_not_require_a_filter(self):
        table = Table("example", ["Имя"], [0])
        self.addCleanup(table.deleteLater)
        table.set_rows([("Запись",)])
        self.assertIn("Запись", table.csv_bytes().decode("utf-8-sig"))
