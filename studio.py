"""Main window and shared document state for saka studio."""

import json
import os
import re
import tempfile
from collections import deque
from pathlib import Path

from PySide6.QtCore import QFile, QSettings, QStandardPaths, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QVBoxLayout,
)

from analysis import ARCHITECTURES, MIB, address, human, to_va
from app_info import NAME, PREVIOUS
from codeview import CodePage
from data_view import DataView
from engines import FILES, MODULES, ready
from folder_view import FolderView
from inspector import HexPage, resolve_position
from jobs import Job
from pages import Differences, Home, Managed, Overview
from project_view import ProjectView
from reports import html_report, json_report, prepare, write_file
from tool_views import CatalogPage, ModulePage, SettingsPage
from widgets import (
    ACCENT,
    BLUE,
    DIM,
    FilterTable,
    Table,
    button,
    column,
    combo,
    field,
    identify,
    label,
    mono,
    number,
    row,
)
from workbench import DEMO, GENERAL, PAGES, Workbench


def profile_path(root):
    current = root / NAME / "studio.ini"
    previous = root / PREVIOUS / "studio.ini"
    if not current.exists() and previous.is_file():
        try:
            current.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return previous
        # QFile.copy never replaces an existing settings file, even if two instances start together.
        if not QFile.copy(str(previous), str(current)) and not current.exists():
            return previous
    return current


class Studio(Workbench):
    def __init__(self, settings_file=None, *, auto_discover=True):
        super().__init__()
        identify(self, "sakaStudio", NAME)
        self.setWindowTitle(NAME)
        self.setAcceptDrops(True)
        location = os.getenv("LOCALAPPDATA") or QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation
        )
        if settings_file is None:
            settings_file = profile_path(Path(location))
        self.settings = QSettings(str(settings_file), QSettings.Format.IniFormat)
        self.overrides = self.get_state("overrides", {})
        self.detected = self.get_state("detected", {})
        self.paths = {}
        self.resolve_paths()
        self.path = None
        self.display_name = ""
        self.report = {}
        self.parents = []
        self.scratch = None
        self.position = 0
        self.current = "home"
        self.notes_data = []
        self.back_stack: deque[tuple[str, int]] = deque(maxlen=100)
        self.forward_stack: deque[tuple[str, int]] = deque(maxlen=100)
        self.job = Job(self)
        self.discovery = Job(self)
        self.job.activity.connect(self.busy)
        self.job.failed.connect(self.alert)
        self.job.cancelled.connect(self.on_cancel)
        self.discovery.failed.connect(self.detect_error)
        self.buttons = {}
        self.pages = {}
        self.build_ui()
        self.project.save_state_changed.connect(self.update_save)
        self.folders.save_state_changed.connect(self.update_save)
        self.modules.stack.currentChanged.connect(self.module_hint)
        self.job.progress.connect(self.activity.setText)
        self.update_paths()
        self.enable_pages()
        self.switch("home")
        available = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1380, int(available.width() * 0.93)), min(884, int(available.height() * 0.92)))
        if self.settings.contains("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))
        if auto_discover:
            QTimer.singleShot(0, self.discover)

    def get_state(self, key, default):
        try:
            result = json.loads(str(self.settings.value(key, "null")))
            if not isinstance(result, type(default)):
                return default
            if key in ("detected", "overrides", "programs"):
                return {name: path for name, path in result.items() if self.valid_path(path)}
            if key == "favorites":
                return [name for name in result if isinstance(name, str)]
            return result
        except (ValueError, TypeError, RecursionError):
            return default

    @staticmethod
    def valid_path(path):
        return isinstance(path, str) and bool(path.strip()) and chr(0) not in path

    def recent_files(self):
        return [path for path in self.get_state("recent", []) if self.valid_path(path)][:12]

    def put_state(self, key, value):
        self.settings.setValue(key, json.dumps(value, ensure_ascii=False))
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError and hasattr(self, "outputs"):
            self.alert("Не удалось записать настройки в профиль Windows.")

    def build_pages(self):
        self.project: ProjectView = ProjectView(self)
        self.folders = FolderView(self)
        self.data_view = DataView(self)
        self.data_view.mode.currentIndexChanged.connect(self.navigator.update_text_index)
        self.data_view.encoding.currentIndexChanged.connect(self.navigator.update_text_index)
        self.data_view.table_options_changed.connect(self.navigator.update_text_index)
        self.home: Home = Home(self)
        self.overview = Overview(self)
        self.hex = HexPage(self)
        self.code: CodePage = CodePage(self)
        self.fields = FilterTable(
            Table(
                "fields",
                ["Поле", "Смещение", "Байт", "Значение", "Описание"],
                [172, 100, 53, 150, 0],
                {1: address},
                {0: "symbol", 1: BLUE, 3: ACCENT},
                (0, 1, 3),
            ),
            "Имя поля, смещение или значение",
        )
        self.fields.table.picked.connect(lambda r: self.navigate(r[1], "hex", r[2]))
        self.fields.table.extra_actions = [
            ("Показать байты поля", lambda r: self.navigate(r[1], "hex", r[2])),
            ("Добавить закладку", lambda r: self.bookmark_at(r[1])),
        ]
        self.strings = FilterTable(
            Table(
                "strings",
                ["Смещение", "Кодировка", "Байты", "Текст"],
                [128, 110, 84, 0],
                {0: address, 2: number},
                {0: BLUE, 1: DIM},
                (0, 3),
            ),
            "Фильтр строк по тексту, смещению или кодировке",
        )
        self.symbols = FilterTable(
            Table(
                "symbols",
                ["Тип", "Библиотека или класс", "Символ", "Адрес VA", "Смещение"],
                [108, 204, 0, 148, 125],
                {3: address, 4: address},
                {0: ACCENT, 3: BLUE, 4: DIM},
                (2, 3, 4),
            ),
            "Имя, библиотека, импорт или экспорт",
        )
        self.clr = Managed(self)
        self.resources = FilterTable(
            Table(
                "resources",
                ["Тип / имя / язык", "Смещение", "Размер", "Кодовая страница"],
                [0, 134, 124, 166],
                {1: address, 2: human},
                {0: ACCENT, 1: BLUE},
                (1,),
            ),
            "Имя или тип ресурса",
            [button("Сохранить…", self.save_resource, "save", name="saveResource")],
        )
        self.archive = FilterTable(
            Table(
                "members",
                ["Путь в архиве", "Заголовок", "Сжато", "Размер", "CRC32"],
                [0, 124, 109, 109, 100],
                {1: address, 2: human, 3: human},
                {0: ACCENT, 1: BLUE},
                (1, 4),
            ),
            "Имя или расширение",
            [button("Открыть внутри", self.open_selected, "open", "tinted", name="openMember")],
        )
        self.diff = Differences(self)
        self.edit_bookmark = button("Изменить", self.edit_note, name="editNote")
        self.delete_bookmark = button("Удалить", self.remove_note, name="removeNote")
        self.notes = FilterTable(
            Table("bookmarks", ["Смещение", "Заметка"], [138, 0], {0: address}, {0: BLUE}, (0,)),
            "Фильтр закладок",
            [
                button("Добавить", self.bookmark, "add", "tinted", name="addNote"),
                self.edit_bookmark,
                self.delete_bookmark,
            ],
        )
        self.notes_empty = label("Закладок нет", "muted")
        self.notes.top.insertWidget(0, self.notes_empty, 1)
        note_layout = self.notes.layout()
        if isinstance(note_layout, QVBoxLayout):
            note_layout.addStretch(0)
        self.notes.table.grid.modelReset.connect(self.update_note_actions)
        self.notes.table.selectionModel().selectionChanged.connect(self.update_note_actions)
        self.update_note_actions()
        self.modules: ModulePage = ModulePage(self)
        self.catalog = CatalogPage(self)
        self.settings_page = SettingsPage(self)
        for key in PAGES:
            page = self.settings_page if key == "settings" else getattr(self, key)
            self.pages[key] = page
            self.stack.addWidget(page)
        self.strings.table.picked.connect(lambda r: self.navigate(r[0], "hex", r[2]))
        self.strings.table.extra_actions = [
            ("Копировать текст", lambda r: QApplication.clipboard().setText(r[3])),
            ("Перейти к байтам", lambda r: self.navigate(r[0], "hex", r[2])),
            ("Добавить закладку", lambda r: self.bookmark_at(r[0])),
        ]
        self.symbols.table.picked.connect(self.goto_symbol)
        self.symbols.table.extra_actions = [
            ("Показать байты", lambda r: self.navigate(r[4])),
            ("Дизассемблировать", lambda r: self.navigate(r[4], "code")),
            ("Копировать имя", lambda r: QApplication.clipboard().setText(r[2])),
        ]
        self.resources.table.picked.connect(lambda r: self.navigate(r[1], "hex", r[2]))
        self.archive.table.picked.connect(self.open_member)
        self.archive.table.extra_actions = [
            ("Открыть внутри", self.open_member),
            ("Показать заголовок ZIP", lambda r: self.navigate(r[1])),
        ]
        self.notes.table.picked.connect(lambda r: self.navigate(r[0]))
        self.notes.table.extra_actions = [
            ("Перейти к байтам", lambda r: self.navigate(r[0])),
            ("Изменить", lambda r: self.bookmark_at(r[0])),
        ]
        for key, page, index, size in [
            ("fields", self.fields, 1, 2),
            ("strings", self.strings, 0, 2),
            ("symbols", self.symbols, 4, None),
            ("resources", self.resources, 1, 2),
            ("archive", self.archive, 1, None),
            ("diff", self.diff.listing, 0, 1),
            ("diff", self.diff.text_rows, 5, 6),
            ("diff", self.diff.data_rows, 4, 5),
            ("notes", self.notes, 0, None),
        ]:
            page.table.selected.connect(lambda r, k=key, i=index, n=size: self.preview_row(k, r, i, n))
        self.overview.sections.selected.connect(lambda r: self.preview_row("overview", r, 1, 2))
        for table in self.findChildren(Table):
            if (
                table
                not in (
                    self.catalog.table,
                    self.settings_page.listing.table,
                    self.home.recent,
                    self.modules.available,
                )
                and not self.project.isAncestorOf(table)
                and not self.folders.isAncestorOf(table)
            ):
                table.saveRequested.connect(self.export_csv)

    def preview_row(self, key, record, index, size):
        if self.current == key and record and record[index] >= 0:
            self.cursor_at(record[index], length=record[size] if size is not None else 1)

    def resolve_paths(self):
        self.paths.clear()
        for name in FILES:
            value = self.overrides.get(name, self.detected.get(name))
            if value and Path(value).is_file():
                self.paths[name] = Path(value)

    def update_paths(self):
        self.resolve_paths()
        self.put_state("overrides", self.overrides)
        self.modules.refresh()
        self.catalog.refresh()
        self.settings_page.refresh()
        self.overview.update_module()
        count = sum(ready(self.paths, name) for name in MODULES)
        self.modules_status.setText(f"Модули  {count} / {len(MODULES)}")

    def discover(self):
        self.modules_status.setText("Поиск модулей…")

        def found(paths):
            self.detected = paths
            self.put_state("detected", paths)
            self.update_paths()

        self.discovery.start("Поиск модулей", {"mode": "discover"}, found, 45)

    def detect_error(self, message):
        self.modules_status.setText("Проверьте пути модулей")
        self.alert(message)

    def enable_pages(self):
        document = bool(self.report)
        nonempty = bool(self.report.get("size"))
        for key, btn in self.buttons.items():
            btn.setEnabled(document or key in GENERAL)
        for key, data in [
            ("clr", "methods"),
            ("resources", "resources"),
            ("archive", "members"),
            ("fields", "fields"),
            ("strings", "strings"),
            ("symbols", "symbols"),
        ]:
            self.buttons[key].setEnabled(bool(self.report.get(data)))
        self.buttons["data_view"].setEnabled(self.data_view.available)
        for key in ("hex", "code", "notes"):
            self.buttons[key].setEnabled(nonempty)
        for act in (*self.need_bytes, self.import_action):
            act.setEnabled(nonempty)
        for act in (self.compare_button, self.export_button, self.close_file):
            act.setEnabled(document)
        self.to_entry.setEnabled(self.report.get("start", -1) >= 0)
        self.parent_button.setVisible(bool(self.parents))
        self.file_name.setText(self.display_name if self.path else "")
        self.file_name.setToolTip(
            "  /  ".join([*(p[1] for p in self.parents), self.display_name])
            if self.parents
            else str(self.path or "")
        )
        self.file_type.setText(
            "  ·  ".join(
                str(x)
                for x in [
                    self.report.get("format"),
                    self.report.get("arch"),
                    human(self.report.get("size", 0)),
                ]
                if x
            )
        )
        self.setWindowTitle(f"{self.display_name} — {NAME}" if self.path else NAME)

    def on_cancel(self):
        if self.code.info.text() == "Чтение инструкций…":
            self.code.show_info()
        self.outputs.log("Операция отменена")
        self.status("Операция отменена")

    def busy(self, text):
        self.progress.setVisible(bool(text))
        self.cancel.setVisible(bool(text))
        self.activity.setText(text)
        self.activity.setVisible(bool(text))
        if text:
            self.outputs.log(text)
            self.notice.hide()

    def status(self, text):
        self.status_label.setText(text)
        self.status_label.setToolTip(text)

    def alert(self, message):
        if not message:
            return
        if self.code.info.text() == "Чтение инструкций…":
            self.code.show_info()
        self.outputs.log(message)
        self.full_error = message
        summary = message.splitlines()[0] or "Не удалось завершить операцию."
        width = max(200, self.width() - 250)
        self.error.setText(self.error.fontMetrics().elidedText(summary, Qt.TextElideMode.ElideMiddle, width))
        self.more.setVisible(self.error.text() != message)
        self.notice.show()
        self.status("Операция не завершена")

    def show_error(self):
        from PySide6.QtWidgets import QPlainTextEdit

        dialog = QDialog(self)
        dialog.setWindowTitle("Подробности операции")
        layout = column(dialog, 10, 15)
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setPlainText(self.full_error)
        details.setFont(mono())
        layout.addWidget(details)
        layout.addWidget(button("Закрыть", dialog.accept))
        dialog.resize(740, 400)
        dialog.exec()

    def escape(self):
        if self.job.process is not None:
            self.job.stop()
        elif self.current == "code" and self.code.find_bar.isVisible() and not self.notice.isVisible():
            self.code.close_search()
        else:
            self.notice.hide()

    def run(self, mode, title, callback, **values):
        if not self.path:
            return
        request = dict(file=self.path, stamp=self.report["stamp"], mode=mode, **values)
        seconds = 600 if mode in ("compare", "search", "module") else 120
        self.job.start(title, request, callback, seconds)

    def cursor_at(self, offset, length=1, from_dump=False):
        if not 0 <= offset < self.report.get("size", 0):
            return
        self.position = offset
        va = to_va(self.report, offset)
        text = f"Смещение  {address(offset)}"
        if va >= 0:
            text += "    VA  " + address(va)
        self.location.setText(text)
        self.band.file_offset = offset
        self.band.update()
        self.navigator.follow(offset)
        if from_dump:
            if self.current == "code":
                if not self.code.select_at(offset, notify=False):
                    self.code.open_at(offset)
            elif self.current == "hex" and not self.hex.updating:
                self.hex.seek(offset)
        else:
            self.outputs.follow(offset, max(1, length))
        self.properties.show_pos(offset)

    def remember(self):
        point = (self.current, self.position)
        if not self.back_stack or self.back_stack[-1] != point:
            self.back_stack.append(point)
        self.forward_stack.clear()

    def history(self, direction):
        source, target = (
            (self.back_stack, self.forward_stack) if direction < 0 else (self.forward_stack, self.back_stack)
        )
        if source:
            target.append((self.current, self.position))
            page, pos = source.pop()
            self.cursor_at(pos)
            self.switch(page)
            if page == "clr":
                self.navigator.show_managed(pos, remember=False)

    def go(self, page):
        if page not in self.buttons or not self.buttons[page].isEnabled():
            return
        if page != self.current:
            self.remember()
            if page == "code" and self.current == "overview" and self.report.get("start", -1) >= 0:
                self.cursor_at(self.report["start"])
        self.switch(page)

    def navigate(self, pos, page="hex", length=1):
        if not 0 <= pos < self.report.get("size", 0):
            self.alert("У этой записи нет смещения в открытом файле.")
            return
        if (page, pos) != (self.current, self.position):
            self.remember()
        self.cursor_at(pos)
        self.switch(page, length)

    def update_save(self):
        if self.current == "project":
            title, enabled = "Сохранить снимок…", bool(self.project.paths)
            hint = "Ctrl+Shift+O   Добавить папку"
            if enabled:
                hint += "    ·    Ctrl+Shift+F   Поиск по проекту    ·    F5   Обновить"
            self.status(hint)
        elif self.current == "folders":
            title, enabled = "Сохранить сравнение папок…", self.folders.result is not None
            if enabled:
                self.status("Ctrl+F   Фильтр    ·    Enter   Открыть файлы    ·    F5   Повторить    ·    Ctrl+S   Экспорт")
            else:
                self.status("Enter или F5   Сравнить папки")
        else:
            title, enabled = "Сохранить отчёт HTML…", bool(self.report)
        self.save_action.setEnabled(enabled)
        self.save_action.setText(title)
        self.save_action.setToolTip(title + "  ·  Ctrl+S")

    def module_hint(self):
        if self.current == "modules":
            if self.modules.stack.currentIndex() == 1:
                self.status("Ctrl+F   Найти в результате")
            elif self.report:
                self.status("Ctrl+F   Поиск по каталогу")
            else:
                self.status("Ctrl+O   Открыть файл")

    def switch(self, page, length=1):
        self.notice.hide()
        if page != "clr":
            self.clr.timer.stop()
        self.current = page
        self.display_page(page)
        hints = {
            "home": "F1   Горячие клавиши",
            "data_view": "Ctrl+F   Фильтр    ·    Enter   Показать байты строки или значения",
            "overview": "Щелчок по графику открывает байты в выбранной области",
            "hex": "Shift + стрелки   Выделить    ·    Ctrl+C   Скопировать    ·    Ctrl+G   К адресу",
            "fields": "Enter   Перейти к байтам поля",
            "code": "Пробел   Граф     Enter   Переход     X   Ссылки     N   Имя     H   HEX",
            "strings": "Enter   Показать строку в файле",
            "symbols": "Enter   Перейти к символу",
            "clr": "Enter на инструкции открывает её байты",
            "resources": "Enter   Открыть байты ресурса",
            "archive": "Enter   Разобрать выбранный файл",
            "notes": "Ctrl+B   Закладка по текущему смещению",
            "diff": "Ctrl+D   Выбрать второй файл" if not self.diff.data else (
                "Ctrl+F   Фильтр    ·    F3 / Shift+F3   По отличиям    ·    Enter   Показать байты    ·    F5   Повторить"
            ),
            "catalog": "Ctrl+F   Поиск по каталогу",
            "settings": "Enter   Указать путь",
        }
        if page == "modules":
            self.module_hint()
        elif page in hints:
            self.status(hints[page])
        self.update_save()
        if page == "hex" and self.outputs.currentIndex() == 0:
            self.outputs.setCurrentIndex(1 if self.outputs.refs.grid.rows else 2)
            self.outputs.auto_tab = True
        elif page != "hex" and getattr(self.outputs, "auto_tab", False):
            self.outputs.setCurrentIndex(0 if self.report.get("size") else 2)
            self.outputs.auto_tab = False
        if page == "hex":
            self.hex.seek(self.position, length)
            self.hex.grid.setFocus()
        elif page == "code":
            self.code.open_at(self.position)
        elif page == "clr" and not self.clr.instructions.grid.rows:
            self.clr.show_current()
        elif page == "catalog":
            self.catalog.refresh()
            self.catalog.search.setFocus()
        elif page == "home":
            self.home.refresh()
            self.home.open_button.setFocus()

    def goto_symbol(self, entry):
        page = (
            "code"
            if entry[0] == "Экспорт" and self.report["arch"] not in ("Wasm", "JVM", "Dalvik")
            else "hex"
        )
        self.navigate(entry[4], page)

    def goto(self):
        if not self.report.get("size"):
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Перейти к адресу")
        layout = column(dialog, 12, 18)
        mode = combo(
            ["Смещение", "VA", "RVA"] if self.report["maps"] else ["Смещение"], "gotoKind", "Тип адреса"
        )
        mode.setFixedWidth(145)
        editor = field("0x100 или 256", "gotoValue")
        editor.setFont(mono(11))
        editor.setText(address(self.position))
        editor.selectAll()
        inputs = row()
        inputs.addWidget(mode)
        inputs.addWidget(editor, 1)
        layout.addLayout(inputs)
        tip = label(f"Смещения файла   0x0 – {address(self.report['size'] - 1)}", "muted", wrap=True)
        layout.addWidget(tip)
        actions = row()
        actions.addStretch()
        actions.addWidget(button("Отмена", dialog.reject))
        submit = button("Перейти", style="primary", name="acceptGoto")
        actions.addWidget(submit)
        layout.addLayout(actions)

        def follow():
            try:
                pos = resolve_position(editor.text(), mode.currentText(), self.report)
            except ValueError as exc:
                tip.setText(str(exc))
                return
            dialog.accept()
            self.navigate(pos, "code" if self.current == "code" else "hex")

        editor.returnPressed.connect(follow)
        submit.clicked.connect(follow)
        editor.setFocus()
        dialog.resize(455, 160)
        dialog.exec()

    def focus_search(self):
        page = self.pages[self.current]
        if self.current in ("project", "folders", "data_view"):
            page.focus_filter()
            return
        if self.current == "code":
            self.code.open_search()
            return
        if self.current == "modules":
            if self.modules.stack.currentIndex() == 1:
                editor = self.modules.find_text
            else:
                self.go("catalog")
                editor = self.catalog.search
        elif self.current == "diff" and self.diff.stack.isHidden():
            if self.diff.key.isVisible():
                self.diff.key.setFocus()
            else:
                self.diff.pick.setFocus()
            return
        elif self.current == "notes" and not self.notes_data:
            self.status("Ctrl+B   Добавить первую закладку")
            return
        elif self.current == "settings":
            editor = self.settings_page.listing.search
        elif hasattr(page, "search") and not callable(page.search):
            editor = page.search
        elif self.report.get("size"):
            if self.current != "hex":
                self.go("hex")
            editor = self.hex.query
        else:
            self.go("catalog")
            editor = self.catalog.search
        editor.setFocus()
        editor.selectAll()

    def find_next(self, reverse):
        if self.current == "code":
            self.code.find_instruction(reverse)
        elif self.current == "hex" and self.hex.query.text():
            self.hex.search(reverse)
        elif self.current == "modules" and self.modules.stack.currentIndex() == 1:
            self.modules.search()
        elif self.current == "diff":
            self.diff.find_next(reverse)
        else:
            self.focus_search()

    def choose_file(self):
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Открыть файл или выбрать два для сравнения",
            "",
            "Все файлы (*);;Программы и библиотеки (*.exe *.dll *.sys *.elf *.so *.dylib);;Байткод и архивы (*.class *.jar *.apk *.dex *.aab *.wasm *.zip)",
        )
        self.open_files(files)

    def open_files(self, files):
        if self.current == "folders" and len(files) == 2 and all(Path(p).is_dir() for p in files):
            self.folders.set_paths(*files)
            self.folders.compare()
        elif len(files) == 1 and Path(files[0]).suffix.lower() == ".saka" and not Path(files[0]).is_dir():
            self.project.load_snapshot(files[0])
        elif len(files) > 2 or any(Path(p).is_dir() for p in files):
            self.project.scan([*self.project.paths, *files] if self.current == "project" else files)
        elif files:
            self.open_path(files[0], compare_with=files[1] if len(files) == 2 else None)

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if urls and all(url.isLocalFile() for url in urls):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.open_files([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
        event.acceptProposedAction()

    def open_path(
        self,
        filename,
        compare_with=None,
        *,
        display_name=None,
        parents=None,
        page=None,
        position=None,
        length=1,
        expected_hash=None,
        expected_other_hash=None,
        compare_key="",
    ):
        path = Path(filename).absolute()
        if not path.is_file():
            self.alert(f"Файл не найден или недоступен. {path}")
            return
        name = display_name or path.name

        def loaded(report):
            if expected_hash and report["sha256"] != expected_hash:
                self.alert("Файл изменился. Обновите список и повторите операцию.")
                return
            origin = self.current if self.current in ("project", "folders") else None
            if page and self.back_stack and self.back_stack[-1][0] in ("project", "folders"):
                origin = origin or self.back_stack[-1][0]
            if parents is None:
                self.release_scratch()
                if path != DEMO:
                    recent = [
                        item
                        for item in self.recent_files()
                        if item.casefold() != str(path).casefold()
                    ]
                    self.put_state("recent", [str(path), *recent[:11]])
            self.parents = parents or []
            self.path, self.display_name, self.report = path, name, report
            self.position = 0
            self.back_stack.clear()
            self.forward_stack.clear()
            if origin:
                self.back_stack.append((origin, 0))
            self.outputs.load()
            self.band.load(report)
            self.hex.load(path, report)
            self.code.load(report)
            self.fields.set_rows(report.get("fields", []))
            self.strings.set_rows(report["strings"])
            self.symbols.set_rows(report["symbols"])
            self.resources.set_rows(report["resources"])
            self.archive.set_rows(report["members"])
            self.clr.load(report["methods"])
            self.diff.clear()
            self.notes_data = self.read_notes(report)
            self.data_view.load_path(path)
            self.navigator.load(report)
            self.properties.order.setCurrentIndex(int(report.get("endian") == "BIG"))
            self.notes.set_rows(self.notes_data)
            self.modules.refresh(reset=True)
            self.overview.load(report)
            self.enable_pages()
            if report["methods"]:
                initial = "clr"
            elif report["members"]:
                initial = "archive"
            elif report["arch"] in ARCHITECTURES and report.get("start", -1) >= 0:
                initial = "code"
            elif self.data_view.available:
                initial = "data_view"
            else:
                initial = "overview"
            if compare_with:
                initial = "diff"
            elif page in self.buttons and self.buttons[page].isEnabled():
                initial = page
            pos = (
                position
                if position is not None and 0 <= position < report["size"]
                else max(0, report["start"])
                if initial == "code"
                else 0
            )
            self.outputs.log(
                f"{name}  •  {report['format']}  •  {human(report['size'])}  •  {len(self.navigator.bounds)} имён"
            )
            for message in report["warnings"]:
                self.outputs.log(message)
            if not report["size"]:
                self.properties.show_pos(0)
            self.cursor_at(pos, length=length)
            self.switch(initial, length)
            if report["warnings"] and initial != "overview":
                self.status("Предупреждения разбора доступны в обзоре и журнале")
            if compare_with:
                self.diff.compare(compare_with, expected_other_hash, compare_key)

        self.clr.timer.stop()
        self.job.start("Анализ файла", {"file": path, "mode": "analyze"}, loaded, 600)

    def reload(self):
        if self.current == "folders":
            self.folders.compare()
        elif self.current == "project":
            self.project.refresh()
        elif self.path:
            self.open_path(
                self.path,
                compare_with=self.diff.other if self.current == "diff" else None,
                compare_key=self.diff.requested_key if self.current == "diff" else "",
                display_name=self.display_name,
                parents=self.parents,
                page=self.current,
                position=self.position,
            )
        else:
            self.discover()

    def release_scratch(self):
        if self.scratch is not None:
            self.scratch.cleanup()
            self.scratch = None

    def clear_document(self):
        to_folders = self.current == "folders" or any(p == "folders" for p, _ in self.back_stack)
        self.job.stop(quiet=True)
        self.path = None
        self.display_name = ""
        self.report = {}
        self.parents.clear()
        self.back_stack.clear()
        self.forward_stack.clear()
        self.position = 0
        self.notes_data = []
        self.data_view.load_path("")
        self.hex.load(None, {})
        self.code.load({})
        self.outputs.load()
        self.navigator.load({})
        self.properties.show_pos(0)
        self.band.load({})
        for page in (self.fields, self.strings, self.symbols, self.resources, self.archive, self.notes):
            page.set_rows([])
        self.outputs.log("Файл закрыт")
        self.clr.load([])
        self.diff.clear()
        self.overview.sections.set_rows([])
        self.overview.preview.clear()
        self.modules.refresh(reset=True)
        self.enable_pages()
        self.switch("folders" if to_folders else "project" if self.project.paths else "home")
        self.release_scratch()

    def compare_dialog(self):
        if self.path:
            path, _ = QFileDialog.getOpenFileName(self, "Второй файл для сравнения")
            if path:
                self.diff.compare(path)
        else:
            self.choose_file()

    def open_selected(self):
        item = self.archive.table.current()
        if item:
            self.open_member(item)
        else:
            self.status("Выберите запись архива")

    def open_member(self, item):
        if len(self.parents) >= 10:
            self.alert("Достигнута максимальная глубина в 10 вложенных архивов.")
            return
        if self.scratch is None:
            self.scratch = tempfile.TemporaryDirectory(prefix="SakaMembers-", ignore_cleanup_errors=True)
        suffix = Path(item[0]).suffix
        if not re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", suffix):
            suffix = ".bin"
        output = Path(self.scratch.name) / ("data-" + os.urandom(10).hex() + suffix)
        parents = [*self.parents, (self.path, self.display_name)]

        def extracted(filename):
            self.open_path(filename, display_name=item[0], parents=parents)

        self.run("member", "Чтение записи архива", extracted, offset=item[1], output=output)

    def open_parent(self):
        if self.parents:
            path, name = self.parents[-1]
            self.open_path(path, display_name=name, parents=self.parents[:-1], page="archive")

    def save_resource(self):
        item = self.resources.table.current()
        if not item:
            self.status("Выберите ресурс для сохранения")
            return
        if item[2] > 64 * MIB:
            self.alert("Экспортируется ресурс размером до 64 МиБ.")
            return
        data = self.hex.model.read(item[1], item[2])
        if len(data) != item[2]:
            self.alert("Не удалось прочитать ресурс полностью.")
            return
        suffix = ".xml" if item[0].startswith("MANIFEST/") else ".bin"
        self.save_bytes(re.sub("[^a-zA-Z0-9_-]", "_", item[0])[:100] + suffix, data)

    def bookmark(self):
        if self.report.get("size"):
            self.bookmark_at(self.position)

    def bookmark_at(self, pos):
        if not 0 <= pos < self.report.get("size", 0):
            self.alert("Для закладки нужно смещение внутри файла.")
            return
        known = dict(self.notes_data)
        note, ok = QInputDialog.getMultiLineText(
            self, "Закладка", f"Заметка для {address(pos)}", known.get(pos, "")
        )
        if not ok:
            return
        if len(note.strip()) > 65536:
            self.alert("Заметка должна содержать не более 65 536 знаков.")
            return
        known[pos] = note.strip() or address(pos)
        self.store_notes(known)
        self.status(f"Закладка сохранена · {address(pos)}")

    def store_notes(self, known):
        self.notes_data = sorted(known.items())
        self.put_state("notes/" + self.report["sha256"], self.notes_data)
        self.notes.set_rows(self.notes_data)
        self.navigator.marks.set_rows(self.notes_data)
        self.code.refresh_annotations()
        self.cursor_at(self.position)

    def read_notes(self, report):
        records = self.get_state("notes/" + report["sha256"], [])
        return sorted(
            {
                r[0]: r[1]
                for r in records
                if isinstance(r, list)
                and len(r) == 2
                and type(r[0]) is int
                and 0 <= r[0] < report["size"]
                and isinstance(r[1], str)
            }.items()
        )

    def import_annotations(self):
        if not self.report:
            return
        name, _ = QFileDialog.getOpenFileName(self, f"Импортировать разметку {NAME}", "", "JSON (*.json)")
        if name:
            self.load_annotations(name)

    def load_annotations(self, name):
        if not self.report:
            return
        try:
            path = Path(name)
            if path.stat().st_size > 128 * MIB:
                raise ValueError("Для импорта используйте файл разметки размером до 128 МиБ.")
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict) or data.get("sha256") != self.report["sha256"]:
                raise ValueError("SHA-256 не совпадает с открытым файлом. Разметка не изменена.")
            marks, aliases = data.get("bookmarks", []), data.get("aliases", {})
            if not isinstance(marks, list) or not isinstance(aliases, dict):
                raise TypeError(f"Неверный формат разметки {NAME}.")
            new_notes, new_names = {}, {}
            for mark in marks:
                if (
                    not isinstance(mark, dict)
                    or type(mark.get("offset")) is not int
                    or not isinstance(mark.get("note"), str)
                ):
                    raise ValueError("Некорректная закладка.")
                if not 0 <= mark["offset"] < self.report["size"] or len(mark["note"]) > 65536:
                    raise ValueError("Закладка выходит за границы файла или превышает 65 536 знаков.")
                new_notes[mark["offset"]] = mark["note"]
            for key, value in aliases.items():
                if (
                    not re.fullmatch("[0-9]{1,19}", key)
                    or int(key) >= self.report["size"]
                    or not isinstance(value, str)
                    or not 0 < len(value) <= 180
                ):
                    raise ValueError("Неверное имя или смещение в разметке.")
                new_names[str(int(key))] = value
        except (OSError, TypeError, ValueError, RecursionError) as problem:
            self.alert(str(problem))
            return
        known = dict(self.notes_data)
        names = self.navigator.aliases
        count = len(known) + len(names)
        for k, v in new_names.items():
            names.setdefault(k, v)
        for k, v in new_notes.items():
            known.setdefault(k, v)
        self.put_state("aliases/" + self.report["sha256"], names)
        self.navigator.load(self.report, False)
        self.store_notes(known)
        self.notice.hide()
        self.status(f"Добавлено записей {len(names) + len(known) - count}. Существующие записи сохранены.")
        self.outputs.log(self.status_label.text())

    def annotation_bytes(self):
        record = {
            "sha256": self.report["sha256"],
            "aliases": self.navigator.aliases,
            "bookmarks": [{"offset": k, "note": v} for k, v in self.notes_data],
        }
        return json_report(record)

    def export_annotations(self):
        if self.report:
            self.save_bytes(Path(self.display_name).name + ".annotations.json", self.annotation_bytes())

    def update_note_actions(self):
        has_notes = bool(self.notes.table.grid.rows)
        self.notes_empty.setVisible(not has_notes)
        for control in (self.notes.search, self.notes.count, self.notes.table):
            control.setVisible(has_notes)
        selected = self.notes.table.selectionModel().hasSelection()
        for action in (self.edit_bookmark, self.delete_bookmark):
            action.setVisible(has_notes)
            action.setEnabled(selected)

    def edit_note(self):
        item = self.notes.table.current()
        if item:
            self.bookmark_at(item[0])
        else:
            self.status("Выберите закладку для редактирования")

    def remove_note(self):
        item = self.notes.table.current()
        if not item:
            self.status("Выберите закладку для удаления")
            return
        known = dict(self.notes_data)
        known.pop(item[0], None)
        self.store_notes(known)
        self.status("Закладка удалена")

    def fill_exports(self):
        menu = self.export_actions
        menu.clear()
        html_title = "Отчёт HTML…"
        if self.current not in ("project", "folders"):
            html_title += "\tCtrl+S"
        menu.addAction(html_title, lambda: self.export_report("html"))
        menu.addAction("Данные анализа JSON…", lambda: self.export_report("json"))
        menu.addAction("Имена и закладки JSON…", self.export_annotations)
        tables = [
            table
            for table in self.pages[self.current].findChildren(Table)
            if table.isVisible()
            and table.grid.order
            and table not in (self.modules.available, self.modules.items.table)
        ]
        if tables and self.current not in GENERAL:
            menu.addSeparator()
            for table in tables:

                def save_table(checked=False, target=table):
                    self.export_csv(target)

                menu.addAction(f"CSV · {table.grid.headers[0]}…", save_table)
        if self.current == "modules" and self.modules.stack.currentIndex() == 1:
            menu.addSeparator()
            menu.addAction("Текст выбранного результата…", self.modules.save)

    def save_current(self):
        if self.current == "folders":
            self.folders.export()
        elif self.current == "project":
            self.project.save_dialog()
        else:
            self.export_report()

    def export_report(self, kind="html"):
        if not self.path:
            return
        report = prepare(
            self.display_name, dict(self.report, aliases=self.navigator.aliases), self.notes_data, self.diff
        )
        render = html_report if kind == "html" else json_report
        self.save_bytes(Path(self.display_name).name + ".saka." + kind, render(report))

    def export_csv(self, table):
        if self.path:
            name = Path(self.display_name).name + "." + table.objectName() + ".csv"
            self.save_bytes(name, table.csv_bytes())

    def save_bytes(self, name, data):
        suffix = Path(name).suffix
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить", safe_name, f"{suffix[1:].upper()} (*{suffix});;Все файлы (*)"
        )
        if not path:
            return
        try:
            self.project.protect(path)
            write_file(path, data, [self.path, self.diff.other, *(p[0] for p in self.parents)])
        except (OSError, ValueError) as exc:
            self.alert(str(exc))
        else:
            self.status("Сохранено   " + path)

    def closeEvent(self, event):
        self.save_layout()
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.sync()
        self.job.stop(quiet=True)
        self.discovery.stop(quiet=True)
        self.release_scratch()
        event.accept()
