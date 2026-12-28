"""Window commands, initial state and keyboard navigation with disposable settings."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QPlainTextEdit

from folder_diff import compare_folders
from studio import Studio
from widgets import FilterTable


class NavigationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(cls.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="SakaNav-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        with patch.object(Studio, "discover", lambda _: None):
            self.window = Studio(settings_file=self.root / "test.ini")
            self.addCleanup(self.window.deleteLater)
            self.addCleanup(self.window.close)
            self.window.resize(960, 580)
            self.window.show()
            self.window.activateWindow()
            self.app.processEvents()

    def test_start_shortcuts_without_toolbar(self):
        w = self.window
        self.assertTrue(w.toolbar.isHidden())
        self.assertIs(w.focusWidget(), w.home.open_button)
        with patch.object(QFileDialog, "getOpenFileNames", return_value=([], "")) as choose:
            QTest.keyClick(w, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier)
            choose.assert_called_once()
        QTest.keyClick(
            w, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
        )
        self.assertEqual(w.current, "folders")
        QTest.keyClick(w, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        self.assertEqual(w.current, "home")
        self.assertIs(w.focusWidget(), w.home.open_button)

    def test_help_filter_enter_and_escape(self):
        w = self.window
        seen = []

        def exercise():
            dialog = self.app.activeModalWidget()
            if not dialog:
                return
            try:
                listing = dialog.findChild(FilterTable)
                listing.search.setText("нет такой команды")
                QTest.keyClick(listing.search, Qt.Key.Key_Return)
                seen.append((listing.count.text(), dialog.isVisible()))
                listing.search.setText("снимок")
                QTest.keyClick(listing.search, Qt.Key.Key_Return)
                seen.append({listing.table.grid.raw(i)[0] for i in range(listing.table.grid.rowCount())})
                seen.append(dialog.focusWidget() is listing.table)
                QTest.keyClick(listing.table, Qt.Key.Key_Escape)
                seen.append(dialog.isVisible())
            finally:
                dialog.reject()

        QTimer.singleShot(0, exercise)
        QTest.keyClick(w, Qt.Key.Key_F1)
        self.assertEqual(seen, [("Нет совпадений", True), {"Ctrl+S", "Ctrl+O"}, True, False])

    def test_history_menu_and_home_skip_invalid_values_and_clear_together(self):
        w = self.window
        file = self.root / "a&b.txt"
        file.write_text("example", encoding="utf8")
        w.put_state("recent", [None, 1, {}, "   ", chr(0), str(file)])
        w.home.refresh()
        w.fill_recent()
        self.assertEqual(w.home.recent.grid.rows, [(file.name, str(file.parent), str(file))])
        self.assertEqual(w.recent_menu.actions()[0].text(), str(file).replace("&", "&&"))
        w.home.clear.click()
        w.fill_recent()
        self.assertTrue(w.home.history_panel.isHidden())
        self.assertFalse(w.recent_menu.actions()[0].isEnabled())
        self.assertTrue(file.is_file())

    def test_invalid_catalog_settings_are_ignored(self):
        w = self.window
        w.put_state("favorites", [[1], {}, "SQLite"])
        self.assertEqual(w.get_state("favorites", []), ["SQLite"])
        for key in ("overrides", "detected", "programs"):
            w.put_state(key, {"A": 5, "B": [], "C": "ok", "D": chr(0), "E": ""})
            self.assertEqual(w.get_state(key, {}), {"C": "ok"})

    def test_save_tracks_project_and_folder_results(self):
        w = self.window
        left, right = self.root / "left", self.root / "right"
        left.mkdir()
        right.mkdir()
        w.go("project")
        self.assertFalse(w.save_action.isEnabled())
        w.project.set_data([str(left)], [], [], False, None)
        self.assertTrue(w.save_action.isEnabled())
        w.go("folders")
        self.assertFalse(w.save_action.isEnabled())
        w.folders.set_paths(left, right)
        with patch.object(w.job, "start") as start:
            w.folders.compare()
            start.call_args.args[2](compare_folders(left, right))
        self.assertTrue(w.save_action.isEnabled())
        w.folders.left.clear()
        self.assertFalse(w.save_action.isEnabled())
        self.assertTrue(w.folders.listing.isHidden())
        w.focus_search()
        self.assertIs(w.focusWidget(), w.folders.left)
        w.go("project")
        self.assertTrue(w.save_action.isEnabled())
        w.project.set_data([], [], [], False, None)
        self.assertFalse(w.save_action.isEnabled())

    def test_module_search_targets_the_visible_page(self):
        w = self.window
        w.go("modules")
        w.focus_search()
        self.assertEqual(w.current, "catalog")
        w.go("modules")
        w.modules.stack.setCurrentIndex(1)
        self.assertIn("результате", w.status_label.text())
        w.focus_search()
        self.assertIs(w.focusWidget(), w.modules.find_text)
        w.modules.stack.setCurrentIndex(0)
        self.assertNotIn("результате", w.status_label.text())

    def test_no_edit_or_delete_after_last_bookmark(self):
        w = self.window
        for entries in ([], [(2, "Запись")], []):
            w.notes.set_rows(entries)
            if entries:
                w.notes.table.selectRow(0)
            self.assertEqual(w.edit_bookmark.isEnabled(), bool(entries))
            self.assertEqual(w.delete_bookmark.isEnabled(), bool(entries))
            self.assertEqual(w.notes.search.isHidden(), not entries)

    def test_compact_digest_wraps_and_copies_as_one_line(self):
        digest = self.window.overview.digest
        value = "0123456789abcdef" * 4
        digest.setPlainText(value)
        digest.setFixedWidth(210)
        digest.document().setTextWidth(206)
        self.app.processEvents()
        self.assertGreater(digest.document().firstBlock().layout().lineCount(), 1)
        self.assertGreaterEqual(digest.height(), digest.document().size().height())
        with patch.object(QApplication, "clipboard") as clipboard:
            self.window.overview.copy_hash()
            clipboard.return_value.setText.assert_called_once_with(value)

    def test_long_single_line_error_has_copyable_details(self):
        w = self.window
        message = "папка/" * 80 + "файл.txt"
        w.alert(message)
        self.assertTrue(w.more.isVisible())
        self.assertTrue(w.error.text().endswith("файл.txt"))
        seen = []

        def read():
            dialog = self.app.activeModalWidget()
            try:
                seen.append(dialog.findChild(QPlainTextEdit).toPlainText())
            finally:
                dialog.reject()

        QTimer.singleShot(0, read)
        w.more.click()
        self.assertEqual(seen, [message])
