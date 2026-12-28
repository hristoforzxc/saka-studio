"""Dock layout, toolbars, menus and view switching for saka studio."""

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDockWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTabBar,
    QToolBar,
    QWidget,
)

from app_info import NAME, VERSION
from colors import BLUE, DIM, set_theme
from panes import Band, Deck, Navigator, OutputTabs, Properties, code_section
from widgets import FilterTable, Table, button, column, icon, identify, label, mono, row

if TYPE_CHECKING:
    from studio import Studio

PAGES = {
    "home": ("Начало", "home"),
    "project": ("Проект", "open"),
    "folders": ("Папки", "diff"),
    "code": ("Код", "code"),
    "hex": ("HEX", "hex"),
    "overview": ("Обзор", "overview"),
    "data_view": ("Данные", "file"),
    "fields": ("Заголовки", "file"),
    "strings": ("Строки", "strings"),
    "symbols": ("Символы", "symbols"),
    "clr": ("Методы .NET", "symbols"),
    "resources": ("Ресурсы", "archive"),
    "archive": ("Архив", "archive"),
    "diff": ("Сравнение", "diff"),
    "notes": ("Закладки", "notes"),
    "modules": ("Модули", "modules"),
    "catalog": ("Каталог", "catalog"),
    "settings": ("Настройки", "settings"),
}
GENERAL = {"project", "folders", "home", "modules", "catalog", "settings"}
KEYS = {
    "project": "Ctrl+Shift+P",
    "folders": "Ctrl+Shift+D",
    "data_view": "Ctrl+7",
    "overview": "Ctrl+1",
    "hex": "Ctrl+2",
    "code": "Ctrl+3",
    "strings": "Ctrl+4",
    "fields": "Ctrl+5",
    "symbols": "Ctrl+6",
    "catalog": "Ctrl+K",
    "modules": "Ctrl+M",
    "notes": "Ctrl+Shift+B",
}
DEMO = Path(__file__).with_name("demo.sample")


class Workbench(QMainWindow):
    @property
    def _studio(self) -> "Studio":
        # Studio supplies the document state and actions after the Qt window is initialized.
        from studio import Studio

        if not isinstance(self, Studio):
            raise TypeError("Workbench requires a Studio window")
        return self

    def build_ui(self):
        studio = self._studio
        self.theme = studio.get_state("theme", "light")
        if self.theme not in ("light", "dark"):
            self.theme = "light"
        set_theme(QApplication.instance(), self.theme)
        self.doc_layout = studio.settings.value("dockState3")
        self.showing_docks = False
        self.setDockNestingEnabled(True)
        self.setAnimated(False)
        self.setCorner(Qt.Corner.BottomLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.setCorner(Qt.Corner.BottomRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)
        central = QWidget()
        self.setCentralWidget(central)
        layout = column(central, 0)
        self.tabs = identify(QTabBar(), "viewTabs", "Представления файла")
        self.tabs.setDocumentMode(True)
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.setIconSize(QSize(15, 15))
        self.tabs.setMinimumWidth(100)
        layout.addWidget(self.tabs)
        self.notice = QWidget()
        warning = row(self.notice, 5)
        self.error = identify(label("", "warn", True, True), "errorMessage")
        self.error.setMaximumHeight(72)
        warning.addWidget(self.error, 1)
        self.more = button("Подробности", studio.show_error, style="flat")
        warning.addWidget(self.more)
        warning.addWidget(button("", self.notice.hide, "close", "flat", "Скрыть сообщение"))
        self.notice.hide()
        layout.addWidget(self.notice)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.stack = Deck()
        layout.addWidget(self.stack, 1)
        self.navigator = Navigator(self)
        self.properties = Properties(self)
        self.outputs = OutputTabs(self)
        self.docks = []
        for name, title, widget, area in (
            ("navigation", "Навигация", self.navigator, Qt.DockWidgetArea.LeftDockWidgetArea),
            ("properties", "Инспектор", self.properties, Qt.DockWidgetArea.RightDockWidgetArea),
            ("output", "Данные", self.outputs, Qt.DockWidgetArea.BottomDockWidgetArea),
        ):
            dock = identify(QDockWidget(title, self), name + "Dock", title)
            dock.setWidget(widget)
            self.addDockWidget(area, dock)
            self.docks.append(dock)
            dock.hide()
        self.left_dock, self.right_dock, self.bottom_dock = self.docks
        studio.build_pages()
        self.tabs.currentChanged.connect(self.tab_selected)
        self.build_commands()
        self.build_status()
        self.outputs.load()

    def action(self, menu, title, callback, glyph="", key="", name="", tone=DIM):
        action = QAction(title, self)
        if name:
            action.setObjectName(name)
        if glyph:
            action.setProperty("glyph", glyph)
            action.setProperty("tone", tone)
            action.setIcon(icon(glyph, tone))
        if key:
            action.setShortcut(QKeySequence(key))
            self.shortcut_actions.append(action)
        action.setToolTip(title.replace("&", "") + ("  ·  " + key if key else ""))
        action.triggered.connect(lambda checked=False: callback())
        menu.addAction(action)
        return action

    def build_commands(self):
        studio = self._studio
        self.shortcut_actions: list[QAction] = []
        self.menuBar().setNativeMenuBar(False)
        self.brand = button(NAME, self.about, style="flat", tip=f"О программе {NAME}", name="studioBrand")
        self.brand.setIcon(self.windowIcon())
        self.brand.setIconSize(QSize(20, 20))
        self.menuBar().setCornerWidget(self.brand, Qt.Corner.TopRightCorner)
        file, edit, view, jump, tools, window, help_menu = [
            self.menuBar().addMenu(t)
            for t in ("&Файл", "&Правка", "&Вид", "Пере&ход", "&Инструменты", "&Окно", "&Справка")
        ]
        a = self.action
        op = a(file, "Открыть файл…", studio.choose_file, "open", "Ctrl+O", "openFile", BLUE)
        a(file, "Добавить папку в проект…", studio.project.folder, "open", "Ctrl+Shift+O", "openFolder", BLUE)
        a(file, "Сравнить папки…", lambda: studio.go("folders"), "diff")
        a(file, "Открыть снимок проекта…", studio.project.load_dialog, "file")
        a(file, "Открыть пример на Sakust", self.open_demo, "file")
        self.recent_menu = file.addMenu("Недавние файлы")
        self.recent_menu.aboutToShow.connect(self.fill_recent)
        self.parent_button = a(
            file, "Вернуться к архиву", studio.open_parent, "archive", "Alt+Up", "returnArchive"
        )
        reload_action = a(file, "Обновить", studio.reload, "reload", "F5")
        self.compare_button = a(
            file, "Сравнить с файлом…", studio.compare_dialog, "diff", "Ctrl+D", "compareFile"
        )
        file.addSeparator()
        self.save_action = a(file, "Сохранить отчёт HTML…", studio.save_current, "save", "Ctrl+S")
        self.export_actions = file.addMenu("Экспорт")
        self.export_actions.aboutToShow.connect(studio.fill_exports)
        self.export_button = self.export_actions.menuAction()
        self.import_action = a(file, "Импортировать разметку из JSON…", studio.import_annotations, "notes")
        file.addSeparator()
        self.close_file = a(file, "Закрыть файл", studio.clear_document, "close", "Ctrl+W", "closeFile")
        a(file, "Выход", self.close, "", "Alt+F4")
        find = a(edit, "Найти…", studio.focus_search, "search", "Ctrl+F")
        a(edit, "Найти в проекте…", studio.project.focus_query, "search", "Ctrl+Shift+F")
        a(edit, "Найти далее", lambda: studio.find_next(False), "", "F3")
        a(edit, "Найти ранее", lambda: studio.find_next(True), "", "Shift+F3")
        edit.addSeparator()
        mark = a(edit, "Закладка или комментарий…", studio.bookmark, "notes", "Ctrl+B", tone="number")
        rename = a(edit, "Присвоить имя адресу…", studio.code.rename, "symbols", "F2")
        self.back = a(jump, "Назад", lambda: studio.history(-1), "back", "Alt+Left", "navBack", BLUE)
        self.forward = a(jump, "Вперёд", lambda: studio.history(1), "next", "Alt+Right", "navForward", BLUE)
        goto = a(jump, "Перейти к адресу…", studio.goto, "target", "Ctrl+G", "gotoAddress", BLUE)
        self.to_entry = a(jump, "Точка входа", studio.code.to_entry, "flag", "Ctrl+E", tone="accent")
        self.nav_focus = a(jump, "Фильтр навигации", self.focus_nav, "symbols", "Ctrl+L")
        quick = a(jump, "Поиск по файлу и именам…", self.quick_jump, "search", "Ctrl+P", "quickJump", BLUE)
        self.need_bytes = (goto, mark, rename, quick)
        group = QActionGroup(self)
        self.tab_ids = {}
        for name, (title, glyph) in PAGES.items():
            menu = tools if name in GENERAL and name != "home" else view
            item = a(menu, title, lambda name=name: studio.go(name), glyph, KEYS.get(name, ""), "nav_" + name)
            item.setCheckable(True)
            group.addAction(item)
            studio.buttons[name] = item
            index = self.tabs.addTab(icon(glyph), title)
            self.tab_ids[name] = index
            self.tabs.setTabData(index, name)
            self.tabs.setTabToolTip(index, item.toolTip())
        self.group = group
        tools.addSeparator()
        a(tools, "Обновить список модулей", studio.discover, "reload")
        a(tools, "Подключить ИИ по MCP…", self.mcp_setup, "settings", name="mcpSetup")
        for dock in self.docks:
            window.addAction(dock.toggleViewAction())
        self.reset_action = a(window, "Восстановить панели", self.reset_layout, "layout", "Ctrl+Shift+0")
        self.focus_action = a(window, "Скрыть или вернуть панели", self.focus_mode, "", "F11")
        self.focus_action.setCheckable(True)
        self.focus_layout = None
        window.addSeparator()
        self.dark_action = a(window, "Тёмная тема", self.toggle_theme, "theme", "Ctrl+Shift+T")
        self.dark_action.setCheckable(True)
        self.dark_action.setChecked(self.theme == "dark")
        a(help_menu, "Горячие клавиши", self.key_help, "", "F1")
        a(help_menu, f"О программе {NAME}", self.about).setIcon(self.windowIcon())
        bar = identify(QToolBar("Инструменты", self), "workTools")
        self.addToolBar(bar)
        bar.setIconSize(QSize(17, 17))
        bar.setMovable(False)
        bar.setFloatable(False)
        self.toolbar = bar
        for action in (
            op,
            self.save_action,
            reload_action,
            self.parent_button,
            None,
            self.back,
            self.forward,
            goto,
            self.to_entry,
            None,
            find,
            mark,
            self.compare_button,
            None,
            studio.buttons["modules"],
            studio.buttons["catalog"],
            studio.buttons["settings"],
            None,
            self.reset_action,
            self.dark_action,
        ):
            if action is None:
                bar.addSeparator()
            else:
                bar.addAction(action)
        bar.widgetForAction(op).setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        op.setIconText("Открыть")
        bar.addSeparator()
        bar.addAction(quick)
        quick.setIconText("Переход  Ctrl+P")
        bar.widgetForAction(quick).setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.file_name = identify(label("", "muted", True), "fileName")
        self.file_name.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        self.file_name.setMinimumWidth(75)
        self.file_name.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.file_name.setContentsMargins(6, 0, 7, 0)
        self.file_name.setMaximumWidth(640)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bar.addWidget(spacer)
        bar.addWidget(self.file_name)
        bar.addAction(self.close_file)
        self.band = Band()
        self.band.positionPicked.connect(
            lambda pos: studio.navigate(
                pos, "code" if studio.current == "code" and code_section(studio.report, pos) else "hex"
            )
        )
        self.map_bar = identify(QToolBar("Карта файла", self), "mapBar")
        self.map_bar.setMovable(False)
        self.map_bar.setFloatable(False)
        self.map_bar.addWidget(self.band)
        self.addToolBarBreak()
        self.addToolBar(self.map_bar)
        self.map_bar.hide()
        QShortcut(QKeySequence("Escape"), self, studio.escape)
        for shortcut, step in [("Ctrl+Tab", 1), ("Ctrl+Shift+Tab", -1)]:
            QShortcut(QKeySequence(shortcut), self, partial(self.cycle_tabs, step))

    def createPopupMenu(self):
        if not self.showing_docks:
            return None
        menu = QMenu(self)
        for dock in self.docks:
            menu.addAction(dock.toggleViewAction())
        menu.addAction(self.reset_action)
        return menu

    def build_status(self):
        status = self.statusBar()
        self.status_label = identify(label("Готово", "muted", True), "status")
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status.addWidget(self.status_label, 1)
        self.activity = label("", "accent")
        self.activity.hide()
        self.cancel = button("Отмена", lambda: self._studio.job.stop(), "close", "flat", "Esc", "cancelJob")
        self.cancel.hide()
        self.location = identify(label("", selectable=True), "currentOffset")
        self.location.setFont(mono())
        self.modules_status = label("", "micro")
        self.file_type = label("", "sub")
        for widget in [
            self.activity,
            self.cancel,
            self.location,
            self.modules_status,
            self.file_type,
            label("Только чтение", "micro"),
        ]:
            widget.setProperty("division", True)
            status.addPermanentWidget(widget)

    def quick_jump(self):
        if self._studio.report.get("size"):
            from quickjump import QuickJump

            dialog = QuickJump(self)
            dialog.exec()
            dialog.deleteLater()

    def fill_recent(self):
        studio = self._studio
        menu = self.recent_menu
        menu.clear()
        paths = studio.recent_files()
        for path in paths:
            entry = menu.addAction(path.replace("&", "&&"))
            entry.triggered.connect(lambda checked=False, p=path: studio.open_path(p))
        if paths:
            menu.addSeparator()
            menu.addAction("Очистить историю", studio.home.clear_recent)
        else:
            menu.addAction("Список пуст").setEnabled(False)

    def open_demo(self):
        self._studio.open_path(DEMO)

    def focus_nav(self):
        self.left_dock.show()
        self.left_dock.raise_()
        self.navigator.query.setFocus()
        self.navigator.query.selectAll()

    def save_layout(self):
        if self.showing_docks:
            self.doc_layout = self.focus_layout if self.focus_layout is not None else self.saveState(3)
            self._studio.settings.setValue("dockState3", self.doc_layout)

    def reset_layout(self):
        self.focus_layout = None
        self.focus_action.setChecked(False)
        self.doc_layout = None
        self._studio.settings.remove("dockState3")
        for dock, area in zip(
            self.docks,
            (
                Qt.DockWidgetArea.LeftDockWidgetArea,
                Qt.DockWidgetArea.RightDockWidgetArea,
                Qt.DockWidgetArea.BottomDockWidgetArea,
            ),
        ):
            dock.setFloating(False)
            self.addDockWidget(area, dock)
            dock.setVisible(self.showing_docks)
        if self.showing_docks:
            self.default_sizes()
            QTimer.singleShot(0, self.default_sizes)

    def default_sizes(self):
        if self.showing_docks:
            width = self.width()
            self.resizeDocks(
                [self.left_dock, self.right_dock],
                [min(254, max(174, int(width * 0.185))), min(281, max(185, int(width * 0.193)))],
                Qt.Orientation.Horizontal,
            )
            self.resizeDocks(
                [self.bottom_dock], [min(240, max(142, int(self.height() * 0.26)))], Qt.Orientation.Vertical
            )

    def focus_mode(self):
        if self.focus_layout is None:
            self.focus_layout = self.saveState(3)
            for dock in self.docks:
                dock.hide()
        else:
            self.restoreState(self.focus_layout, 3)
            self.focus_layout = None
        self.focus_action.setChecked(self.focus_layout is not None)

    def display_page(self, page):
        studio = self._studio
        show = page not in GENERAL
        if show != self.showing_docks:
            if show:
                self.showing_docks = True
                if self.doc_layout is None or not self.restoreState(self.doc_layout, 3):
                    self.reset_layout()
            else:
                self.save_layout()
                self.showing_docks = False
                self.focus_layout = None
                self.focus_action.setChecked(False)
                for dock in self.docks:
                    dock.hide()
        self.map_bar.setVisible(show and bool(studio.report.get("size")))
        self.toolbar.setVisible(bool(studio.report))
        for act in (
            self.reset_action,
            self.focus_action,
            self.nav_focus,
            *(d.toggleViewAction() for d in self.docks),
        ):
            act.setEnabled(show)
        studio.buttons[page].setChecked(True)
        with QSignalBlocker(self.tabs):
            for key, idx in self.tab_ids.items():
                visible = (
                    key == page
                    or key in ("project", "folders")
                    or (key not in GENERAL and studio.buttons[key].isEnabled())
                    or (not studio.report and key in GENERAL)
                )
                self.tabs.setTabVisible(idx, visible)
                if visible:
                    self.tabs.setTabIcon(idx, icon(PAGES[key][1], BLUE if key == page else DIM))
            self.tabs.setCurrentIndex(self.tab_ids[page])
        self.stack.setCurrentWidget(studio.pages[page])
        self.back.setEnabled(bool(studio.back_stack))
        self.forward.setEnabled(bool(studio.forward_stack))
        self.location.setVisible(bool(studio.report.get("size")) and (show or page == "modules"))
        self.modules_status.setVisible(not show)
        self.file_type.setVisible(bool(studio.report) and page not in ("project", "folders"))

    def tab_selected(self, idx):
        if idx >= 0 and self.tabs.tabData(idx) in self._studio.buttons:
            self._studio.go(self.tabs.tabData(idx))

    def cycle_tabs(self, step):
        ids = [idx for idx in self.tab_ids.values() if self.tabs.isTabVisible(idx)]
        if ids:
            self.tabs.setCurrentIndex(ids[(ids.index(self.tabs.currentIndex()) + step) % len(ids)])

    def toggle_theme(self):
        studio = self._studio
        self.theme = "dark" if self.dark_action.isChecked() else "light"
        studio.put_state("theme", self.theme)
        set_theme(QApplication.instance(), self.theme)
        for obj in [*self.findChildren(QPushButton), *self.findChildren(QAction)]:
            if not isinstance(obj, (QPushButton, QAction)):
                continue
            glyph = obj.property("glyph")
            if glyph:
                tone = obj.property("tone") or (
                    BLUE if obj.property("look") in ("tinted", "primary") else DIM
                )
                obj.setIcon(icon(glyph, tone))
        for i, (glyph, tone) in enumerate([("hex", BLUE), ("go", "branch"), ("log", DIM)]):
            self.outputs.setTabIcon(i, icon(glyph, tone))
        for table in self.findChildren(Table):
            table.viewport().update()
        studio.modules.highlighter.refresh_theme()
        if studio.code.graph_mode:
            from colors import paint

            studio.code.graph.setBackgroundBrush(paint("mutedBg"))
            studio.code.rebuild_graph(max(0, studio.code.table.currentIndex().row()))
        self.display_page(studio.current)
        self.band.update()

    def key_help(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Горячие клавиши")
        layout = column(dialog, 8, 10)
        table = Table(
            "keyHelp", ["Клавиши", "Действие"], [168, 0], colors={0: BLUE}, monospaced=(0,), sortable=False
        )
        listing = FilterTable(table, "Найти клавишу или действие")
        descriptions = {
            "Ctrl+O": "Открыть файл, снимок или два файла для сравнения",
            "Ctrl+Shift+D": "Сравнить папки",
            "Ctrl+G": "Перейти к смещению, VA или RVA",
            "Ctrl+P": "Найти имя или перейти к адресу в файле",
            "Ctrl+S": "Сохранить снимок проекта, сравнение папок или отчёт HTML",
            "Alt+Up": "Вернуться из вложенного файла к архиву",
            "F5": "Перечитать файл, обновить проект или сравнить папки заново",
        }
        rows = []
        for action in self.shortcut_actions:
            key = action.shortcut().toString()
            rows.append((key, descriptions.get(key, action.text().removesuffix("…"))))
        rows.extend([
            ("Ctrl+Tab", "Следующая вкладка"),
            ("Ctrl+Shift+Tab", "Предыдущая вкладка"),
            ("Esc", "Отменить операцию или закрыть поиск"),
            ("Пробел", "Переключить листинг и граф"),
            ("Enter", "Перейти по ссылке или к байтам инструкции"),
            ("X", "Показать ссылки инструкции"),
            ("H", "Показать байты инструкции"),
            ("G", "Перейти к адресу в листинге"),
            ("N", "Задать имя в листинге"),
            (";", "Добавить комментарий в листинге"),
            ("Ctrl + колесо", "Изменить масштаб графа"),
            ("0", "Вписать граф в окно"),
            ("Двойной щелчок", "Перейти из графа в листинг"),
        ])
        listing.set_rows(rows)
        layout.addWidget(listing, 1)
        close = button("Закрыть", dialog.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.resize(min(680, self.width()), min(530, self.height()))
        listing.search.setFocus()
        dialog.exec()
        dialog.deleteLater()

    def mcp_setup(self):
        from mcp_window import SetupDialog

        SetupDialog(self._studio).exec()

    def about(self):
        dialog = QMessageBox(self)
        dialog.setWindowTitle(f"О программе {NAME}")
        dialog.setIconPixmap(self.windowIcon().pixmap(QSize(80, 80), self.devicePixelRatioF()))
        dialog.setText(f"<h2>{NAME}</h2>{'.'.join(map(str, VERSION))} · Windows x64")
        dialog.setInformativeText(
            "Ядро Sakust, интерфейс Qt, чтение инструкций Capstone.\n\n"
            "Листинг показывает до 2 048 инструкций, граф — до 120. "
            "Ссылки и прямые переходы относятся к текущему фрагменту."
        )
        dialog.exec()
