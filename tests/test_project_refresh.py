"""Exercise project transitions with the real Qt models and a controlled scan result."""

import unittest
from pathlib import Path
from unittest.mock import Mock

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

from project_io import changes
from project_view import ProjectView


class ProjectRefreshTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(cls.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def setUp(self):
        self.host = Mock()
        self.host.job.process = None
        self.view = ProjectView(self.host)
        self.addCleanup(self.view.deleteLater)
        self.root = Path.cwd() / "Мой проект"
        self.paths = [str(self.root)]
        self.file = {
            "path": str(self.root / "Вход" / "файл 1.log"),
            "kind": "LOG",
            "size": 42,
            "mtime_ns": 1,
            "sha256": "a" * 64,
        }
        self.view.set_data(self.paths, [self.file], [], False, "before.saka")

    def finish_scan(self, files, errors=(), truncated=False):
        callback = self.host.job.start.call_args.args[2]
        callback({"files": files, "errors": list(errors), "truncated": truncated})

    def test_failed_refresh_preserves_baseline_for_next_refresh(self):
        view = self.view
        view.inventory.search.setText("файл")
        view.inventory.apply_filter()
        view.refresh()
        self.finish_scan([], ["Папка недоступна"])
        self.assertEqual(view.paths, self.paths)
        self.assertEqual(view.files, [self.file])
        self.assertEqual(view.index, {self.file["path"]: self.file})
        self.assertEqual(view.source_file, "before.saka")
        self.assertFalse(view.partial)
        self.assertEqual(view.inventory.search.text(), "файл")
        self.assertEqual(view.log.table.grid.rows, [("Папка недоступна",)])
        self.assertIs(view.tabs.currentWidget(), view.log)
        self.assertIn("Предыдущий список сохранён", view.footer.text())
        view.refresh()
        self.finish_scan([dict(self.file, size=51)])
        self.assertEqual(view.delta.table.grid.rows, [("Изменён", self.file["path"], 42, 51, "")])
        self.assertEqual(view.log.table.grid.rows, [])

    def test_failed_source_change_preserves_partial_snapshot(self):
        view = self.view
        view.set_data(self.paths, [self.file], ["Пропуск"], True, "partial.saka")
        view.scan([*self.paths, str(self.root / "Другой")])
        self.finish_scan([], truncated=True)
        self.assertEqual(view.paths, self.paths)
        self.assertEqual(view.files, [self.file])
        self.assertEqual(view.source_file, "partial.saka")
        self.assertTrue(view.partial)
        self.assertEqual(view.issues, ["Пропуск"])
        self.assertEqual(len(view.log.table.grid.rows), 2)

    def test_first_failed_scan_keeps_sources_for_retry(self):
        view = self.view
        view.reset()
        view.scan(self.paths)
        self.finish_scan([], ["Нет доступа"])
        self.assertTrue(view.partial)
        self.assertEqual(view.paths, self.paths)
        self.assertTrue(view.update_btn.isEnabled())
        self.assertIs(view.tabs.currentWidget(), view.log)
        self.assertEqual(view.log.table.grid.rows, [("Нет доступа",)])

    def test_successful_empty_refresh_shows_removals(self):
        self.view.refresh()
        self.finish_scan([])
        self.assertEqual(self.view.files, [])
        self.assertFalse(self.view.partial)
        self.assertEqual(self.view.delta.table.grid.rows, [("Удалён", self.file["path"], 42, -1, "")])
        self.assertIs(self.view.tabs.currentWidget(), self.view.delta)

    def test_incomplete_comparison_does_not_infer_renames(self):
        old = [dict(self.file, path=str(self.root / "первое имя.log"))]
        self.assertEqual(changes(old, [self.file])[0]["status"], "renamed")
        result = changes(old, [self.file], infer_renames=False)
        self.assertEqual([r["status"] for r in result], ["added", "removed"])
        for earlier, current, expected in (
            (True, False, ["Не было в списке", "Удалён"]),
            (False, True, ["Добавлен", "Не прочитан"]),
            (True, True, ["Не было в списке", "Не прочитан"]),
            (False, False, ["Переименован"]),
        ):
            with self.subTest(earlier=earlier, current=current):
                self.view.set_data(self.paths, [self.file], [], current, None)
                self.view.show_changes(old, "Снимок", earlier)
                self.assertEqual([r[0] for r in self.view.delta.table.grid.rows], expected)
                self.assertEqual("Неполное сравнение" in self.view.delta_label.text(), earlier or current)

    def test_inventory_search_uses_full_path_with_existing_filters_and_sort(self):
        other = dict(self.file, path=str(self.root / "Архив" / "файл 1.log"))
        unique = dict(self.file, path=str(self.root / "текст.txt"), kind="TXT", sha256="b" * 64)
        self.view.set_data(self.paths, [self.file, other, unique], [], False, None)
        page = self.view.inventory
        grid = page.table.grid
        grid.sort(6, Qt.SortOrder.AscendingOrder)
        self.view.by_copy.setCurrentIndex(1)
        self.view.by_kind.setCurrentText("LOG")
        for query in (self.file["path"], Path(self.file["path"]).as_posix().upper()):
            with self.subTest(query=query):
                page.search.setText(query)
                page.apply_filter()
                self.assertEqual([grid.rows[i][-1] for i in grid.order], [self.file["path"]])
        self.view.by_copy.setCurrentIndex(2)
        self.assertEqual(grid.order, [])
        self.view.by_copy.setCurrentIndex(0)
        page.search.setText(self.file["sha256"])
        page.apply_filter()
        self.assertEqual([grid.rows[i][-1] for i in grid.order], [other["path"], self.file["path"]])
