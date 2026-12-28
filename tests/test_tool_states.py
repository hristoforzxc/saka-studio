"""Selection and accessible names in the Qt tables used by the tool directory."""

import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QItemSelectionModel,
    QPersistentModelIndex,
    Qt,
)
from PySide6.QtGui import QAccessible
from PySide6.QtWidgets import QApplication

from tool_views import CatalogPage, SettingsPage
from widgets import FilterTable, Table, button


def accessible_name(control):
    return QAccessible.queryAccessibleInterface(control).text(QAccessible.Text.Name)


class ToolStatesTest(unittest.TestCase):
    app: QCoreApplication

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(cls.app.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def setUp(self):
        self.host = Mock(paths={}, overrides={}, report={})
        self.host.get_state.side_effect = lambda key, default: default

    def catalog(self):
        records = [(name, "Раздел", "Тип", "Описание", "Группа", "", "") for name in ("LIEF", "Ghidra")]
        with patch("tool_views.catalog", return_value=records):
            page = CatalogPage(self.host)
        self.addCleanup(page.deleteLater)
        return page

    def test_sort_preserves_current_cell_and_multiple_rows_including_duplicates(self):
        table = Table("items", ["Имя", "Размер"], [0, 90])
        self.addCleanup(table.deleteLater)
        table.set_rows([("A", 0), ("B", 11), ("B", 2), ("B", 11), ("B", 1)])
        table.filter("B")
        grid = table.grid
        selection = table.selectionModel()
        flags = QItemSelectionModel.SelectionFlag
        for row in (2, 3):
            selection.select(grid.index(row, 0), flags.Select | flags.Rows)
        selection.setCurrentIndex(grid.index(2, 1), flags.NoUpdate)
        current = QPersistentModelIndex(table.currentIndex())
        for column, direction, expected in (
            (1, Qt.SortOrder.AscendingOrder, [4, 2, 1, 3]),
            (1, Qt.SortOrder.DescendingOrder, [1, 3, 2, 4]),
            (0, Qt.SortOrder.AscendingOrder, [1, 2, 3, 4]),
            (1, Qt.SortOrder.AscendingOrder, [4, 2, 1, 3]),
            (-1, Qt.SortOrder.AscendingOrder, [1, 2, 3, 4]),
        ):
            with self.subTest(column=column, direction=direction):
                table.sortByColumn(column, direction)
                self.assertEqual(grid.order, expected)
                self.assertEqual({grid.order[idx.row()] for idx in selection.selectedRows()}, {3, 4})
                self.assertEqual(current, table.currentIndex())
                self.assertEqual((current.row(), current.column()), (expected.index(3), 1))
        table.filter("A")
        self.assertFalse(current.isValid())
        self.assertFalse(selection.hasSelection())

    def test_catalog_favorite_after_sort_follows_the_displayed_item(self):
        page = self.catalog()
        page.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.assertEqual(page.table.current()[4][0], "LIEF")
        self.assertEqual(accessible_name(page.action), "Перейти")
        self.assertEqual(accessible_name(page.star), "В избранное")
        page.star.click()
        self.host.put_state.assert_called_once_with("favorites", ["LIEF"])
        self.assertEqual(accessible_name(page.star), "Убрать из избранного")
        page.star.click()
        self.assertEqual(accessible_name(page.star), "В избранное")
        page.table.selectRow(0)
        self.assertEqual(accessible_name(page.action), "Настроить")
        self.host.paths.update(Ghidra="ghidra", Java="java")
        page.refresh()
        self.assertEqual(accessible_name(page.action), "Открыть модуль")

    def test_empty_catalog_does_not_act_on_the_last_record(self):
        page = self.catalog()
        page.search.setText("нет такой записи")
        page.refresh()
        self.assertTrue(page.details.isHidden())
        with (
            patch("tool_views.QFileDialog.getOpenFileName") as dialog,
            patch("tool_views.QDesktopServices.openUrl") as website,
        ):
            page.favorite()
            page.bind()
            page.unbind()
            page.website()
            dialog.assert_not_called()
            website.assert_not_called()
        self.host.put_state.assert_not_called()
        self.host.alert.assert_not_called()

    def test_icon_buttons_use_the_tooltip_with_or_without_an_identifier(self):
        for name in ("", "closeSearch"):
            control = button("", glyph="close", tip="Закрыть поиск", name=name)
            self.addCleanup(control.deleteLater)
            self.assertEqual(control.objectName(), name)
            self.assertEqual(accessible_name(control), "Закрыть поиск")

    def test_settings_actions_follow_visible_selection_and_java_availability(self):
        self.host.paths["Ghidra"] = self.host.overrides["Ghidra"] = "ghidra"
        page = SettingsPage(self.host)
        self.addCleanup(page.deleteLater)
        page.refresh()
        self.assertTrue(page.set_path.isEnabled())
        self.assertTrue(page.reset_path.isEnabled())
        self.assertFalse(page.go.isEnabled())
        self.host.paths["Java"] = "java"
        page.refresh()
        self.assertTrue(page.go.isEnabled())
        listing = page.listing
        listing.search.setText("ffprobe")
        listing.apply_filter()
        self.assertIsNone(listing.table.current())
        self.assertEqual(page.note.text(), "")
        self.assertFalse(any(btn.isEnabled() for btn in (page.set_path, page.reset_path, page.go)))
        listing.first()
        self.assertTrue(page.set_path.isEnabled())
        self.assertFalse(page.reset_path.isEnabled())
        self.assertFalse(page.go.isEnabled())
        self.host.paths["ffprobe"] = "ffprobe.exe"
        page.refresh()
        self.assertEqual(listing.search.text(), "ffprobe")
        self.assertEqual(listing.table.current()[0], "ffprobe")
        self.assertTrue(page.go.isEnabled())
        page.focus_name("Java")
        self.assertEqual(listing.search.text(), "")
        self.assertEqual(listing.table.current()[0], "Java")
        self.assertFalse(page.go.isEnabled())

    def test_filter_count_distinguishes_no_input_from_no_matches(self):
        listing = FilterTable(Table("items", ["Имя"], [0]), "Поиск")
        self.addCleanup(listing.deleteLater)
        listing.set_rows([])
        listing.search.setText("три")
        listing.apply_filter()
        self.assertEqual(listing.count.text(), "0")
        listing.set_rows([("раз",), ("два",)])
        for query, expected in (("три", "Нет совпадений"), ("два", "1 из 2"), ("", "2")):
            listing.search.setText(query)
            listing.apply_filter()
            self.assertEqual(listing.count.text(), expected)
