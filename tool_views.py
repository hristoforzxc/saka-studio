"""UI for local parsers, installed command-line readers and the tool directory."""

import re
import subprocess
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QTimer, QUrl
from PySide6.QtGui import (
    QDesktopServices,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFileDialog,
    QPlainTextEdit,
    QSplitter,
    QStackedWidget,
    QWidget,
)

from colors import paint
from engines import (
    FILES,
    MODULES,
    catalog,
    ready,
    recommended,
    system_libraries,
)
from widgets import (
    ACCENT,
    BLUE,
    GOLD,
    HORIZONTAL,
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
    panel,
    row,
)


class CodeColors(QSyntaxHighlighter):
    token = re.compile(
        r"""(?P<comment>//.*|/\*.*?\*/|\# .*)|(?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""
        r"|(?P<number>\b(?:0x[\da-fA-F]+|\d+)\b)"
        r"|(?P<keyword>\b(?:void|int|char|short|long|bool|float|double|uint|undefined\d*|byte|"
        r"return|if|while|switch|default|for|do|break|case|else|continue|public|private|class|"
        r"import|package|protected|new|static|final|struct|typedef|this|true|false|null|NULL)\b)"
        r"|(?P<function>\b\w+(?=\s*\())"
    )

    def __init__(self, document):
        super().__init__(document)
        self.refresh_theme()

    def refresh_theme(self):
        self.formats = {}
        for key, color in [
            ("comment", "comment"),
            ("string", GOLD),
            ("number", BLUE),
            ("keyword", "symbol"),
            ("function", ACCENT),
        ]:
            fmt = QTextCharFormat()
            fmt.setForeground(paint(color))
            self.formats[key] = fmt
        self.rehighlight()

    def highlightBlock(self, text):
        if len(text) > 4096 or self.document().characterCount() > 350000:
            return
        shift = 0
        prior = 0
        for match in self.token.finditer(text):
            if match.lastgroup is None:
                continue
            shift += sum(ord(c) > 65535 for c in text[prior : match.start()])
            width = len(match.group().encode("utf-16-le", "surrogatepass")) // 2
            self.setFormat(match.start() + shift, width, self.formats[match.lastgroup])
            shift += width - len(match.group())
            prior = match.end()


class ModulePage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.results = {}
        self.matches = []
        self.current_entry = None
        self.active_name = ""
        layout = column(self)
        controls = row()
        self.choice = combo([], "moduleChoice", "Модуль анализа")
        self.choice.setMinimumWidth(165)
        self.choice.currentIndexChanged.connect(self.show_result)
        self.description = label("", "muted", wrap=True)
        self.run_button = button("Запустить", self.run, "play", "primary", name="runModule")
        controls.addWidget(self.choice)
        controls.addWidget(self.description, 1)
        controls.addWidget(self.run_button)
        controls.addWidget(
            button("", lambda: host.go("settings"), "settings", tip="Пути к модулям", name="modulePaths")
        )
        layout.addLayout(controls)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        empty = QWidget()
        listing = column(empty, gap=12)
        self.hint = label("", "muted", wrap=True)
        listing.addWidget(self.hint)
        self.available = Table(
            "availableModules", ["Модуль", "Назначение", "Для этого файла"], [165, 0, 182], colors={0: ACCENT}
        )
        self.available.picked.connect(lambda entry: self.choose(entry[0], run=True))
        self.available.selected.connect(self.pick_available)
        listing.addWidget(self.available, 1)
        self.stack.addWidget(empty)
        result_page = QWidget()
        result_layout = column(result_page)
        self.message = label("", "warn", True, True)
        result_layout.addWidget(self.message)
        self.splitter = QSplitter(HORIZONTAL)
        self.splitter.setHandleWidth(8)
        functions = Table(
            "moduleItems", ["Функция или файл", "Адрес"], [0, 116], colors={1: BLUE}, monospaced=(1,)
        )
        functions.selected.connect(self.show_entry)
        functions.picked.connect(self.jump_entry)
        self.items = FilterTable(functions, "Фильтр функций и файлов")
        self.splitter.addWidget(self.items)
        code_panel = QWidget()
        code_layout = column(code_panel)
        toolbar = row(gap=6)
        self.find_text = field("Найти в тексте", "outputSearch")
        self.find_text.returnPressed.connect(self.search)
        toolbar.addWidget(self.find_text, 1)
        self.back_to_bytes = button(
            "",
            lambda: self.jump_entry(self.current_entry),
            "hex",
            tip="Перейти к байтам функции",
            name="moduleBytes",
        )
        toolbar.addWidget(self.back_to_bytes)
        toolbar.addWidget(button("", self.copy, "copy", tip="Копировать текст", name="copyOutput"))
        toolbar.addWidget(button("", self.save, "save", tip="Сохранить текст…", name="saveOutput"))
        code_layout.addLayout(toolbar)
        self.editor = identify(QPlainTextEdit(), "outputText", "Результат анализа")
        self.editor.setReadOnly(True)
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setFont(mono(11))
        self.highlighter = CodeColors(self.editor.document())
        code_layout.addWidget(self.editor, 1)
        self.splitter.addWidget(code_panel)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([325, 670])
        result_layout.addWidget(self.splitter, 1)
        self.stack.addWidget(result_page)

    def pick_available(self, item):
        if item and self.stack.currentIndex() == 0:
            self.choice.setCurrentText(item[0])

    def refresh(self, reset=False):
        if reset:
            self.results.clear()
            self.current_entry = None
            self.editor.clear()
            self.items.set_rows([])
        paths = self.host.paths
        fmt = self.host.report.get("format", "")
        self.matches = recommended(paths, fmt)
        installed = [n for n in MODULES if ready(paths, n)]
        ordered = self.matches + [n for n in installed if n not in self.matches]
        for name in self.results:
            if name not in ordered:
                ordered.append(name)
        previous = self.choice.currentText()
        with QSignalBlocker(self.choice):
            self.choice.clear()
            self.choice.addItems(ordered)
            if previous in ordered and not reset:
                self.choice.setCurrentText(previous)
        self.available.set_rows(
            [(n, MODULES[n].summary, "Подходит" if n in self.matches else "—") for n in ordered]
        )
        self.available.setColumnHidden(2, not self.host.report)
        if not ordered:
            self.hint.setText("Укажите путь к программе в настройках модулей.")
        elif not self.host.report:
            self.hint.setText("Откройте файл, чтобы запустить модуль.")
        else:
            self.hint.setText("Двойной щелчок запускает модуль. Результат хранится до закрытия файла.")
        self.show_result()

    def choose(self, name, run=False):
        if self.choice.findText(name) < 0:
            self.host.go("settings")
            self.host.settings_page.focus_name(name)
            return
        self.choice.setCurrentText(name)
        if run and self.host.report:
            self.run()

    def run(self):
        name = self.choice.currentText()
        if not name or not self.host.report or not ready(self.host.paths, name):
            return

        def loaded(result):
            self.results[name] = result
            self.choice.setCurrentText(name)
            self.show_result()
            self.host.status(f"{name} · Получено записей {number(len(result['entries']))}")

        self.host.run(
            "module",
            f"{name} · Обработка файла",
            loaded,
            name=name,
            paths=self.host.paths,
            offset=self.host.position,
        )

    def show_result(self):
        name = self.choice.currentText()
        self.active_name = name
        self.run_button.setEnabled(bool(self.host.report and name and ready(self.host.paths, name)))
        self.description.setText(MODULES[name].summary if name and name in self.results else "")
        result = self.results.get(name)
        self.stack.setCurrentIndex(int(result is not None))
        self.run_button.setText("Обновить" if result else "Запустить")
        if result is None:
            return
        self.message.setText(result["notes"])
        self.message.setVisible(bool(result["notes"]))
        entries = result["entries"]
        self.items.setVisible(len(entries) > 1)
        self.items.table.setColumnHidden(1, name != "Ghidra")
        self.items.set_rows(entries)
        self.items.table.selectRow(0)

    def show_entry(self, entry):
        self.current_entry = entry
        self.editor.setPlainText(entry[3])
        self.back_to_bytes.setEnabled(0 <= entry[2] < self.host.report.get("size", 0))
        if self.back_to_bytes.isEnabled():
            self.host.cursor_at(entry[2])

    def jump_entry(self, entry):
        if entry and entry[2] >= 0:
            self.host.navigate(entry[2])

    def search(self):
        text = self.find_text.text()
        if not text:
            return
        if not self.editor.find(text):
            self.editor.moveCursor(QTextCursor.MoveOperation.Start)
            if not self.editor.find(text):
                self.host.status("Совпадений в этом тексте нет")
                return
        self.editor.centerCursor()
        self.editor.setFocus()

    def copy(self):
        QApplication.clipboard().setText(self.editor.toPlainText())
        self.host.status("Текст скопирован")

    def save(self):
        if not self.current_entry:
            return
        name = re.sub(r"[^\w.-]+", "_", self.current_entry[0].split("/")[-1])[:100] or "output"
        ext = {"Ghidra": ".c", "ffprobe": ".json", "ILSpy": ".cs", "JADX": ".java", "Apktool": ".xml"}.get(
            self.active_name, ".txt"
        )
        if not name.endswith(ext):
            name += ext
        self.host.save_bytes(name, self.editor.toPlainText().encode("utf8"))


class SettingsPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        layout = column(self)
        self.status = label("", "muted", wrap=True)
        layout.addWidget(self.status)
        table = Table(
            "paths", ["Модуль", "Состояние", "Расположение"], [155, 158, 0], colors={0: ACCENT, 1: BLUE}
        )
        self.listing = FilterTable(
            table,
            "Путь или название модуля",
            [button("Найти модули", host.discover, name="discoverModules")],
        )
        layout.addWidget(self.listing, 1)
        table.picked.connect(lambda item: self.choose_file())
        table.selectionModel().currentRowChanged.connect(self.describe)
        table.grid.modelReset.connect(self.describe)
        self.note = label("", "muted", selectable=True, wrap=True)
        layout.addWidget(self.note)
        actions = row()
        self.set_path = button("Указать путь…", self.choose_file, "open", "primary", name="setModule")
        self.reset_path = button(
            "Сбросить путь", self.reset, tip="Использовать путь, найденный автоматически", name="resetModule"
        )
        actions.addWidget(self.set_path)
        actions.addWidget(self.reset_path)
        actions.addStretch()
        self.go = button("Открыть модуль", self.open_module, "modules", name="showModule")
        actions.addWidget(self.go)
        layout.addLayout(actions)
        self.describe()

    def refresh(self):
        paths = self.host.paths
        selected = self.listing.table.current()
        self.status.setText(
            "Ghidra, JADX и Apktool используют Java. Двойной щелчок меняет путь."
        )
        rows = []
        for name in FILES:
            path = paths.get(name)
            if not path:
                state = "Путь не найден"
            elif not ready(paths, name):
                state = "Нужна Java"
            else:
                state = "Вручную" if name in self.host.overrides else "Автоматически"
            rows.append((name, state, str(path or self.host.overrides.get(name, FILES[name]))))
        self.listing.table.set_rows(rows)
        self.select_name(selected[0] if selected else "Ghidra")

    def focus_name(self, name):
        self.listing.search.clear()
        self.listing.apply_filter()
        self.select_name(name)

    def select_name(self, name):
        grid = self.listing.table.grid
        for i, idx in enumerate(grid.order):
            if grid.rows[idx][0] == name:
                self.listing.table.selectRow(i)
                self.listing.table.scrollTo(grid.index(i, 0))
                break

    def describe(self):
        item = self.listing.table.current()
        self.set_path.setEnabled(bool(item))
        if not item:
            self.reset_path.setEnabled(False)
            self.go.setEnabled(False)
            self.note.clear()
            return
        name = item[0]
        self.reset_path.setEnabled(name in self.host.overrides)
        self.go.setEnabled(name in MODULES and ready(self.host.paths, name))
        desc = MODULES[name].summary if name in MODULES else "Среда Java из установленного JDK"
        filename = "radare2.exe или rabin2.exe" if name == "radare2" else FILES[name]
        self.note.setText(f"{desc}  ·  {filename}")

    def choose_file(self):
        current = self.listing.table.current()
        if not current:
            return
        name = current[0]
        expected = FILES[name]
        mask = "radare2.exe rabin2.exe" if name == "radare2" else expected
        if expected.endswith(".jar"):
            mask = "*.jar"
        path, _ = QFileDialog.getOpenFileName(
            self, f"{name} · {expected}", current[2] if self.host.paths.get(name) else "", f"{name} ({mask})"
        )
        if not path:
            return
        if Path(path).suffix.casefold() != Path(expected).suffix.casefold():
            self.host.alert(f"Для этого модуля нужен файл {expected}.")
            return
        self.host.overrides[name] = str(Path(path))
        self.host.update_paths()

    def reset(self):
        current = self.listing.table.current()
        if current:
            self.host.overrides.pop(current[0], None)
            self.host.update_paths()

    def open_module(self):
        current = self.listing.table.current()
        if current and current[0] in MODULES:
            self.host.go("modules")
            self.host.modules.choose(current[0])


BUILTINS = {"LIEF": "overview", "Capstone": "code"}


class CatalogPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.records = list(catalog())
        self.favorites = set(host.get_state("favorites", []))
        self.links = host.get_state("programs", {})
        layout = column(self)
        search_row = row(gap=8)
        self.search = field("Название, формат или назначение", "catalogSearch")
        search_row.addWidget(self.search, 1)
        self.only_favorites = button("Избранное", glyph="star", name="onlyFavorites")
        self.only_connected = button("Подключены", name="onlyConnected")
        for btn in (self.only_favorites, self.only_connected):
            btn.setCheckable(True)
            btn.toggled.connect(self.refresh)
            search_row.addWidget(btn)
        self.count = label("", "muted")
        search_row.addWidget(self.count)
        layout.addLayout(search_row)
        filters = row(gap=8)
        self.group = combo(
            ["Все направления"] + list(dict.fromkeys(r[4] for r in self.records)),
            "catalogGroup",
            "Направление",
        )
        self.section = combo([], "catalogSection", "Раздел")
        self.kind = combo(
            ["Все типы"] + sorted({t for r in self.records for t in r[2].split(", ")}), "catalogType", "Тип"
        )
        filters.addWidget(self.group, 3)
        filters.addWidget(self.section, 4)
        filters.addWidget(self.kind, 2)
        filters.addWidget(button("Сбросить", self.reset, style="flat", name="resetCatalog"))
        layout.addLayout(filters)
        self.table = Table(
            "catalog",
            ["Название", "Тип", "Раздел", "Подключение"],
            [218, 172, 0, 152],
            colors={0: ACCENT, 3: BLUE},
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.selected.connect(self.display)
        self.table.picked.connect(lambda entry: self.activate())
        layout.addWidget(self.table, 1)
        self.details = panel()
        info = column(self.details, 8, 14)
        line = row()
        self.title = label("", "sub", True)
        line.addWidget(self.title, 1)
        self.star = button("В избранное", self.favorite, "star", "flat", name="favoriteTool")
        line.addWidget(self.star)
        info.addLayout(line)
        self.summary = label("", selectable=True, wrap=True)
        info.addWidget(self.summary)
        actions = row(gap=7)
        self.web = button("Сайт проекта", self.website, "external", name="projectPage")
        self.assign = button("Связать с EXE…", self.bind, name="linkProgram")
        self.detach = button("Убрать связь", self.unbind, style="flat", name="unlinkProgram")
        self.pass_file = QCheckBox("Передать файл")
        self.pass_file.setToolTip("Программа получит путь к открытому файлу как единственный аргумент")
        for item in (self.web, self.assign, self.detach, self.pass_file):
            actions.addWidget(item)
        actions.addStretch()
        self.action = button("Открыть", self.activate, "play", "tinted", name="openTool")
        actions.addWidget(self.action)
        info.addLayout(actions)
        layout.addWidget(self.details)
        self.timer = QTimer(self, interval=120, singleShot=True)
        self.timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.timer.start())
        self.search.returnPressed.connect(self.refresh)
        self.group.currentIndexChanged.connect(self.groups_changed)
        self.section.currentIndexChanged.connect(self.refresh)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.groups_changed()

    def groups_changed(self):
        with QSignalBlocker(self.section):
            self.section.clear()
            self.section.addItem("Все разделы")
            self.section.addItems(
                list(
                    dict.fromkeys(
                        r[1]
                        for r in self.records
                        if not self.group.currentIndex() or r[4] == self.group.currentText()
                    )
                )
            )
        self.refresh()

    def reset(self):
        self.search.clear()
        self.group.setCurrentIndex(0)
        self.section.setCurrentIndex(0)
        self.kind.setCurrentIndex(0)
        self.only_connected.setChecked(False)
        self.only_favorites.setChecked(False)
        self.refresh()

    def state(self, name):
        if name in BUILTINS:
            return "Встроен"
        if name in MODULES:
            return "Модуль" if ready(self.host.paths, name) else "Нужен путь"
        if name in self.links:
            return "Внешнее EXE" if Path(self.links[name]).is_file() else "Нужен путь"
        return "Справочник"

    def refresh(self):
        self.timer.stop()
        previous = self.table.current()
        rows = []
        tokens = self.search.text().casefold().split()
        for record in self.records:
            name, section, types, _, group, _, _ = record
            if self.group.currentIndex() and group != self.group.currentText():
                continue
            if self.section.currentIndex() and section != self.section.currentText():
                continue
            if self.kind.currentIndex() and self.kind.currentText() not in types.split(", "):
                continue
            if self.only_favorites.isChecked() and name not in self.favorites:
                continue
            state = self.state(name)
            if self.only_connected.isChecked() and state not in ("Встроен", "Модуль", "Внешнее EXE"):
                continue
            text = " ".join(record).casefold()
            if all(token in text for token in tokens):
                prefix = "★  " if name in self.favorites else ""
                rows.append((prefix + name, types, section, state, record))
        self.table.set_rows(rows)
        self.count.setText(f"{number(len(rows))} из {number(len(self.records))}")
        self.details.setVisible(bool(rows))
        if rows:
            selected = next(
                (
                    i
                    for i, idx in enumerate(self.table.grid.order)
                    if previous and rows[idx][4][0] == previous[4][0]
                ),
                0,
            )
            self.table.selectRow(selected)

    def display(self, row_value):
        name, _, _, description, group, url, notice = row_value[4]
        self.title.setText(name + "   ·   " + group)
        self.summary.setText(description + ("  " + notice if notice else ""))
        self.star.setText("Убрать из избранного" if name in self.favorites else "В избранное")
        self.web.setToolTip(url)
        custom = name not in MODULES and name not in BUILTINS
        self.assign.setVisible(custom)
        self.assign.setText("Изменить EXE…" if name in self.links else "Связать с EXE…")
        self.assign.setToolTip(self.links.get(name, "Указать локальную программу для этой записи"))
        self.detach.setVisible(name in self.links)
        self.pass_file.setVisible(name in self.links and bool(self.host.report))
        self.pass_file.setChecked(False)
        self.action.setVisible(not custom or name in self.links)
        self.action.setText(
            {
                "Встроен": "Перейти",
                "Модуль": "Открыть модуль",
                "Нужен путь": "Настроить",
                "Внешнее EXE": "Запустить",
            }.get(row_value[3], "Открыть")
        )

    def favorite(self):
        current = self.table.current()
        if not current:
            return
        name = current[4][0]
        self.favorites.symmetric_difference_update({name})
        self.host.put_state("favorites", sorted(self.favorites))
        self.refresh()

    def website(self):
        current = self.table.current()
        if not current:
            return
        url = QUrl(current[4][5])
        if url.scheme() not in ("http", "https") or not QDesktopServices.openUrl(url):
            self.host.alert("Не удалось открыть страницу проекта.")

    def bind(self):
        current = self.table.current()
        if not current:
            return
        name = current[4][0]
        path, _ = QFileDialog.getOpenFileName(
            self, f"Локальная программа для {name}", "", "Программа (*.exe)"
        )
        if path and Path(path).suffix.lower() == ".exe":
            self.links[name] = str(Path(path).resolve())
            self.host.put_state("programs", self.links)
            self.refresh()

    def unbind(self):
        current = self.table.current()
        if not current:
            return
        self.links.pop(current[4][0], None)
        self.host.put_state("programs", self.links)
        self.refresh()

    def activate(self):
        record = self.table.current()
        if not record:
            return
        name = record[4][0]
        if name in BUILTINS:
            if self.host.report:
                self.host.go(BUILTINS[name])
            else:
                self.host.choose_file()
        elif name in MODULES:
            self.host.go("modules")
            self.host.modules.choose(name)
        elif name in self.links:
            program = Path(self.links[name])
            if not program.is_file() or program.suffix.lower() != ".exe":
                self.bind()
                return
            if self.host.path and program.samefile(self.host.path):
                self.host.alert("Выберите для запуска инструмент, отличный от анализируемого файла.")
                return
            args = [str(program)]
            if self.pass_file.isChecked() and self.host.path:
                args.append(str(self.host.path))
            try:
                with system_libraries():
                    subprocess.Popen(
                        args, cwd=program.parent, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    )
                self.host.status(f"Запущено приложение {name}")
            except OSError as exc:
                self.host.alert(str(exc))
        else:
            self.website()
