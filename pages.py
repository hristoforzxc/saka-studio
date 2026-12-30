"""File overview, start page, structured readers and byte-by-byte comparison."""

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QWidget,
)

from analysis import address, human
from app_info import NAME
from engines import recommended
from reports import structured_summary
from widgets import (
    ACCENT,
    BLUE,
    DIM,
    GOLD,
    HORIZONTAL,
    EntropyGraph,
    FilterTable,
    Table,
    button,
    column,
    combo,
    identify,
    label,
    mono,
    number,
    panel,
    row,
)


def divider():
    line = panel("rule")
    line.setFixedWidth(1)
    return line


class Home(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        surface = panel()
        column(self, 0).addWidget(surface)
        content = row(surface, 28, 24)
        self.commands = QWidget()
        actions = column(self.commands, 3)
        heading = row(gap=12)
        mark = identify(label(), "startLogo", NAME)
        mark.setPixmap(host.windowIcon().pixmap(QSize(56, 56), host.devicePixelRatioF()))
        heading.addWidget(mark)
        heading.addWidget(identify(label(NAME), "productName"), 1)
        actions.addLayout(heading)
        actions.addSpacing(15)
        self.open_button = self.command(actions, "Открыть файл…", host.choose_file, "file", "Ctrl+O", "startOpen")
        self.command(actions, "Добавить папку в проект…", host.project.folder, "open", "Ctrl+Shift+O", "startFolder")
        self.command(actions, "Сравнить папки", lambda: host.go("folders"), "diff", "Ctrl+Shift+D", "startCompare")
        self.command(actions, "Открыть снимок…", host.project.load_dialog, "save", "", "startSnapshot")
        self.example_button = self.command(actions, "Открыть пример", host.open_demo, "code", "", "exampleFile")
        self.commands.setMinimumWidth(332)
        content.addStretch(1)
        content.addWidget(self.commands, 0, Qt.AlignmentFlag.AlignVCenter)
        self.no_recent = label("Перетащите в окно два файла для сравнения.", "muted", wrap=True)
        actions.addSpacing(10)
        actions.addWidget(self.no_recent)
        self.history_panel = QWidget()
        history = column(self.history_panel, 8)
        heading = row()
        heading.addWidget(label("Недавние файлы", "sub"), 1)
        self.clear = button("Очистить историю", self.clear_recent, style="flat", name="clearRecent")
        self.clear.setToolTip("Убрать пути из списка. Файлы останутся на диске.")
        heading.addWidget(self.clear)
        history.addLayout(heading)
        self.recent = Table("recentFiles", ["Файл", "Папка"], [178, 0], colors={0: BLUE, 1: DIM}, sortable=False)
        self.recent.picked.connect(lambda item: host.open_path(item[2]))
        self.recent.verticalHeader().setDefaultSectionSize(25)
        self.recent.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.recent.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        history.addWidget(self.recent)
        self.history_panel.setMaximumWidth(830)
        content.addWidget(self.history_panel, 6, Qt.AlignmentFlag.AlignVCenter)
        content.addStretch(1)
        self.refresh()

    @staticmethod
    def command(layout, title, callback, glyph, shortcut, name):
        action = button(title, callback, glyph, "start", shortcut, name)
        action.setIconSize(QSize(19, 19))
        if shortcut:
            key = label(shortcut, "muted")
            key.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            shortcut_row = row(action, 0, 8)
            shortcut_row.addStretch()
            shortcut_row.addWidget(key)
            action.setMinimumWidth(action.sizeHint().width() + key.sizeHint().width() + 28)
            action.setAccessibleDescription(shortcut)
        layout.addWidget(action)
        return action

    def clear_recent(self):
        self.host.put_state("recent", [])
        self.refresh()

    def refresh(self):
        paths = self.host.recent_files()
        self.recent.set_rows([(Path(path).name, str(Path(path).parent), path) for path in paths])
        self.history_panel.setVisible(bool(paths))
        self.history_panel.setFixedHeight(62 + 25 * len(paths))
        self.no_recent.setVisible(not paths)


class Overview(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        layout = column(self, 4, 3)
        stats = panel()
        summary = column(stats, 3, 6)
        metrics = row(gap=16)
        self.metrics: list[QLabel] = []
        for title in ("Формат", "Архитектура", "Размер", "Энтропия", "Строки"):
            if self.metrics:
                metrics.addWidget(divider())
            item = column(gap=3)
            item.addWidget(label(title, "micro"))
            value = label("", "metric", True)
            value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            item.addWidget(value)
            self.metrics.append(value)
            metrics.addLayout(item, 1)
        summary.addLayout(metrics)
        hash_row = row(gap=12)
        hash_row.addWidget(label("SHA-256", "micro"))
        self.digest = identify(QTextEdit(), "sha256", "SHA-256")
        self.digest.setReadOnly(True)
        self.digest.setFont(mono())
        self.digest.setTabChangesFocus(True)
        self.digest.setWordWrapMode(QTextOption.WrapMode.WrapAnywhere)
        self.digest.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.digest.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.digest.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.digest.document().setDocumentMargin(1)
        self.digest.document().documentLayout().documentSizeChanged.connect(
            lambda size: self.digest.setFixedHeight(size.toSize().height() + 2 * self.digest.frameWidth())
        )
        hash_row.addWidget(self.digest, 1)
        hash_row.addWidget(button("", self.copy_hash, "copy", "flat", "Копировать SHA-256", "copyHash"))
        summary.addLayout(hash_row)
        layout.addWidget(stats)
        middle = row(gap=4)
        chart_panel = panel()
        chart = column(chart_panel, 2, 6)
        chart_header = row()
        chart_header.addWidget(label("Энтропия по файлу", "sub"), 1)
        chart_header.addWidget(label("0 – 8 бит/байт", "micro"))
        chart.addLayout(chart_header)
        self.graph = EntropyGraph()
        self.graph.setMinimumHeight(28)
        self.graph.jumped.connect(host.navigate)
        chart.addWidget(self.graph, 1)
        scale = row()
        scale.addWidget(label("0x0", "micro"))
        scale.addStretch()
        self.end = label("", "micro")
        scale.addWidget(self.end)
        chart.addLayout(scale)
        middle.addWidget(chart_panel, 5)
        data_panel = panel()
        data = column(data_panel, 2, 6)
        data.addWidget(label("Свойства", "sub"))
        self.properties = QScrollArea()
        self.properties.setWidgetResizable(True)
        self.properties.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        data.addWidget(self.properties, 1)
        middle.addWidget(data_panel, 4)
        layout.addLayout(middle, 2)
        self.warnings = label("", "warn", True, True)
        layout.addWidget(self.warnings)
        section_head = row(gap=8)
        self.title = label("", "sub")
        section_head.addWidget(self.title, 1)
        self.module = button("Декомпилировать", self.external, "play", "tinted", name="quickModule")
        self.bytecode = button("Методы .NET", lambda: host.go("clr"), "symbols", name="quickDotnet")
        self.archive = button("Открыть архив", lambda: host.go("archive"), "archive", name="quickArchive")
        self.entry = button(
            "Точка входа", lambda: host.navigate(host.report["start"], "code"), "code", name="quickEntry"
        )
        self.bytes_button = button("Байты", lambda: host.navigate(0), "hex", name="quickHex")
        for b in (self.module, self.bytecode, self.archive, self.entry, self.bytes_button):
            section_head.addWidget(b)
        layout.addLayout(section_head)
        self.stack = QStackedWidget()
        self.sections = Table(
            "sections",
            ["Секция", "Смещение", "Размер", "Адрес VA", "Атрибуты"],
            [0, 104, 93, 119, 99],
            {1: address, 2: human, 3: address},
            {0: ACCENT, 1: BLUE, 3: BLUE, 4: DIM},
            (1, 3, 4),
        )
        self.sections.picked.connect(lambda item: host.navigate(item[1], "hex", item[2]))
        self.sections.extra_actions = [
            ("Показать байты", lambda item: host.navigate(item[1], "hex", item[2])),
            ("Дизассемблировать", lambda item: host.navigate(item[1], "code")),
            ("Добавить закладку", lambda item: host.bookmark_at(item[1])),
        ]
        self.preview = QPlainTextEdit()
        self.preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.preview.setFont(mono(10))
        self.preview.setReadOnly(True)
        self.stack.addWidget(self.sections)
        self.stack.addWidget(self.preview)
        layout.addWidget(self.stack, 3)

    def copy_hash(self):
        QApplication.clipboard().setText(self.digest.toPlainText())
        self.host.status("SHA-256 скопирован")

    def update_module(self):
        matches = recommended(self.host.paths, self.host.report.get("format", ""))
        self.engine = matches[0] if matches else ""
        self.module.setVisible(bool(self.engine))
        verb = "Декомпиляция" if self.engine in ("Ghidra", "JADX", "ILSpy") else "Анализ"
        self.module.setText(f"{verb} · {self.engine}")

    def external(self):
        self.host.go("modules")
        self.host.modules.choose(self.engine, run=self.engine not in self.host.modules.results)

    def load(self, report):
        entropy = ("≈ " if report["sampled"] else "") + f"{report['entropy']:.3f}"
        values = (
            report["format"],
            report["arch"] or "—",
            human(report["size"]),
            entropy,
            number(len(report["strings"])),
        )
        for view, value in zip(self.metrics, values):
            view.setText(value)
            view.setToolTip(value)
        self.metrics[2].setToolTip(f"{number(report['size'])} Б")
        self.metrics[3].setToolTip("Оценка по выборке" if report["sampled"] else "По всем байтам файла")
        self.digest.setPlainText(report["sha256"])
        self.digest.setToolTip(report["sha256"])
        self.graph.set_report(report)
        self.end.setText(address(report["size"] - 1))
        items = {}
        if report["base"] >= 0:
            items["База"] = address(report["base"])
        if report["entry"] >= 0:
            items["Точка входа"] = address(report["entry"])
        if report["bits"]:
            items["Разрядность"] = f"{report['bits']} бит · {report['endian'].lower()} endian"
        if report.get("functions"):
            items["Функции"] = number(len(report["functions"]))
        if report["symbols"]:
            items["Символы"] = number(len(report["symbols"]))
        items.update(report["meta"])
        if not items:
            items = {
                "Размер в байтах": number(report["size"]),
                "Начало файла": self.host.hex.model.read(0, 8).hex(" ").upper() or "—",
            }
        properties = QWidget()
        grid = QGridLayout(properties)
        grid.setContentsMargins(0, 2, 8, 2)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)
        for index, (key, value) in enumerate(items.items()):
            cell = label(value, selectable=True, wrap=True)
            cell.setToolTip(str(value))
            cell.setMinimumWidth(0)
            cell.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            grid.addWidget(label(key, "muted"), index, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(cell, index, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(len(items), 1)
        self.properties.setWidget(properties)
        self.warnings.setText("  ".join(report["warnings"]))
        self.warnings.setMaximumHeight(38)
        self.warnings.setToolTip(self.warnings.text())
        self.warnings.setVisible(bool(report["warnings"]))
        self.update_module()
        self.entry.setVisible(report["start"] >= 0)
        self.bytecode.setVisible(bool(report["methods"]))
        self.archive.setVisible(bool(report["members"]))
        self.bytes_button.setVisible(bool(report["size"]))
        self.sections.set_rows(report["sections"])
        self.stack.setCurrentIndex(0 if report["sections"] else 1)
        self.preview.clear()
        if report["sections"]:
            self.title.setText("Секции  ·  " + number(len(report["sections"])))
            return
        if not report["size"]:
            self.title.setText("Пустой файл")
            return
        if report["members"]:
            self.title.setText("Содержимое архива")
            self.preview.setPlainText(
                "\n".join(f"{human(item[3]):>14}    {item[0]}" for item in report["members"][:300])
            )
        elif report["format"] == "Текст UTF-8":
            self.title.setText("Начало текста")
            self.preview.setPlainText(self.host.hex.model.read(0, 65536).decode("utf8", "replace"))
        else:
            self.title.setText("Начало файла")
            data = self.host.hex.model.read(0, 512)
            lines = []
            for pos in range(0, len(data), 16):
                block = data[pos : pos + 16]
                chars = "".join(chr(b) if 32 <= b < 127 else "·" for b in block)
                lines.append(f"{pos:08X}   {block.hex(' ').upper():<47}   {chars}")
            self.preview.setPlainText("\n".join(lines))


class Managed(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.search_table = Table(
            "methods", ["Метод", "Смещение"], [0, 116], {1: address}, {0: ACCENT, 1: BLUE}, (1,)
        )
        self.methods = FilterTable(self.search_table, "Класс или метод .NET")
        self.search = self.methods.search
        self.instructions = Table(
            "cil",
            ["Смещение", "Байты", "CIL", "Операнд"],
            [114, 134, 130, 0],
            {0: address},
            {0: BLUE, 1: DIM, 2: ACCENT, 3: GOLD},
            range(4),
            False,
        )
        self.instructions.picked.connect(lambda item: host.navigate(item[0]))
        self.instructions.selected.connect(lambda item: host.cursor_at(item[0]))
        self.search_table.picked.connect(self.load_method)
        self.search_table.extra_actions = [
            ("Открыть CIL", self.load_method),
            ("Показать байты", lambda item: host.navigate(item[1])),
        ]
        self.timer = QTimer(self, singleShot=True, interval=180)
        self.timer.timeout.connect(self.show_current)
        self.search_table.selected.connect(lambda item: self.timer.start())
        layout = column(self)
        self.title = label("", "muted", True, True)
        layout.addWidget(self.title)
        splitter = QSplitter(HORIZONTAL)
        splitter.setHandleWidth(9)
        splitter.addWidget(self.methods)
        splitter.addWidget(self.instructions)
        splitter.setSizes([350, 610])
        layout.addWidget(splitter, 1)

    def load(self, rows):
        self.timer.stop()
        self.methods.set_rows(rows)
        self.instructions.set_rows([])
        self.title.setText("Выберите метод, чтобы прочитать инструкции CIL.")

    def show_current(self):
        if not self.isVisible():
            return
        if self.search_table.current():
            self.load_method(self.search_table.current())
        elif self.search_table.grid.order:
            self.search_table.selectRow(0)

    def load_method(self, item):
        self.timer.stop()
        self.title.setText(f"{item[0]}    ·    {address(item[2])}    ·    MethodDef #{item[3]}")
        self.host.cursor_at(item[1])
        self.instructions.set_rows([])
        self.host.run("cil", "Чтение инструкций CIL", self.instructions.set_rows, offset=item[1])


class Differences(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.data = None
        self.other = None
        layout = column(self)
        top = row()
        self.title = label("Сравнение файлов", "sub", selectable=True, wrap=True)
        top.addWidget(self.title, 1)
        self.view = combo(["Байты", "Строки", "Данные"], "diffMode", "Способ сравнения")
        self.view.setFixedWidth(108)
        self.view.setToolTip(
            "Строки — текст до 1 МиБ, 10 000 строк и 8 192 знаков в строке.\n"
            "Данные — сравнение полей таблиц и значений JSON."
        )
        top.addWidget(self.view)
        self.pick = button("Выбрать второй файл…", host.compare_dialog, "diff", "tinted", name="pickSecond")
        top.addWidget(self.pick)
        layout.addLayout(top)
        details = row(gap=8)
        self.key_label = label("Ключ", "muted")
        self.key = combo([], "diffKey", "Ключ для сравнения записей")
        self.key.setFixedWidth(148)
        self.key.setToolTip("Выберите столбец с уникальными значениями в обоих файлах")
        self.key.activated.connect(self.change_key)
        details.addWidget(self.key_label)
        details.addWidget(self.key)
        self.message = label("", "muted", True, True)
        details.addWidget(self.message, 1)
        layout.addLayout(details)
        self.warning = label("", "warn", True, True)
        layout.addWidget(self.warning)
        table = Table(
            "differences",
            ["Смещение", "Длина", "Первый файл · HEX", "Второй файл · HEX"],
            [124, 103, 0, 0],
            {0: address, 1: number},
            {0: BLUE, 2: GOLD, 3: ACCENT},
            (0, 2, 3),
        )
        table.picked.connect(self.jump)
        self.listing = FilterTable(table, "Фильтр по смещению или байтам фрагмента")
        self.text_rows = FilterTable(
            Table(
                "lineDifferences",
                ["Было", "Стало", "Изменение", "Первый файл", "Второй файл"],
                [64, 64, 107, 0, 0],
                {i: lambda value: str(value) if value >= 0 else "—" for i in (0, 1)},
                {0: DIM, 1: BLUE, 2: ACCENT},
                (0, 1, 3, 4),
            ),
            "Фильтр по номеру строки, тексту или изменению",
        )
        self.text_rows.table.picked.connect(self.jump_text)
        self.text_rows.table.extra_actions = [
            ("Копировать исходную строку", lambda r: QApplication.clipboard().setText(r[3])),
            ("Копировать новую строку", lambda r: QApplication.clipboard().setText(r[4])),
        ]
        self.data_rows = FilterTable(
            Table(
                "dataDifferences",
                ["Изменение", "Путь", "Было", "Стало"],
                [104, 0, 0, 0],
                colors={1: BLUE, 2: GOLD, 3: ACCENT},
                monospaced=(1, 2, 3),
            ),
            "Фильтр по пути, значению или изменению",
        )
        self.data_rows.table.picked.connect(self.jump_data)
        self.data_rows.table.extra_actions = [
            ("Копировать путь", lambda r: QApplication.clipboard().setText(r[1])),
            ("Копировать исходное значение", lambda r: QApplication.clipboard().setText(r[2])),
            ("Копировать новое значение", lambda r: QApplication.clipboard().setText(r[3])),
        ]
        self.stack = QStackedWidget()
        self.modes = (self.listing, self.text_rows, self.data_rows)
        for listing in self.modes:
            self.stack.addWidget(listing)
        self.view.currentIndexChanged.connect(self.show_mode)
        layout.addWidget(self.stack, 1)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.clear()

    def show_mode(self):
        index = self.view.currentIndex()
        self.stack.setCurrentIndex(index)
        active = self.modes[index]
        self.search = active.search
        self.stack.setVisible(bool(active.table.grid.rows))
        result = self.data or {}
        data = result.get("structured", {})
        show_options = index == 2 or not data.get("available")
        warning = data.get("warning", "") if show_options else ""
        self.warning.setText(warning)
        self.warning.setVisible(bool(warning))
        show_key = show_options and bool(data.get("columns"))
        self.key.setVisible(show_key)
        self.key_label.setVisible(show_key)
        if index == 2 and data:
            self.message.setText(structured_summary(data, include_key=not self.requested_key))
        elif index == 1 and "text" in result:
            self.message.setText(result["text"]["summary"])
        else:
            self.message.setText(self.byte_summary)

    def change_key(self, index):
        key = self.key.itemData(index)
        # Keep the displayed key in sync with the rows even if the worker is cancelled.
        self.key.setCurrentIndex(self.key.findData(self.requested_key))
        if self.other and key is not None and key != self.requested_key:
            self.compare(self.other, self.expected_hash, key)

    def find_next(self, reverse):
        active = self.modes[self.view.currentIndex()]
        if active.timer.isActive():
            active.apply_filter()
        table = active.table
        count = len(table.grid.order)
        if not count:
            self.host.focus_search()
            return
        current = table.currentIndex().row()
        if reverse and current < 0:
            current = 0
        target = (current + (-1 if reverse else 1)) % count
        table.selectRow(target)
        table.scrollTo(table.grid.index(target, 0))
        table.setFocus()

    def jump_data(self, item):
        if item[4] < 0:
            self.host.status("Добавленное значение есть только во втором файле")
        else:
            self.host.navigate(item[4], "hex", max(1, item[5]))

    def jump_text(self, item):
        if item[5] < 0:
            self.host.status("Добавленная строка есть только во втором файле")
        else:
            self.host.navigate(item[5], "hex", max(1, item[6]))

    def clear(self):
        self.data = self.other = self.expected_hash = None
        self.requested_key = ""
        self.key.clear()
        self.title.setText("Сравнение файлов")
        self.title.setToolTip("")
        self.byte_summary = "Можно также перетащить в окно два файла сразу."
        self.view.setCurrentIndex(0)
        self.view.hide()
        self.text_rows.set_rows([])
        self.data_rows.set_rows([])
        self.listing.set_rows([])
        self.show_mode()

    def compare(self, second, expected_hash=None, key=""):
        second = Path(second).absolute()

        def loaded(result):
            self.data = result
            self.other = second
            self.expected_hash = expected_hash
            self.title.setText(f"{self.host.display_name}   ↔   {second.name}")
            self.title.setToolTip(str(second))
            count, changed = result["count"], result["changed"]
            if changed:
                text = f"Различающихся байтов — {number(changed)}. Диапазонов — {number(count)}. В каждом видно до 16 байт с каждой стороны."
                if count > len(result["regions"]):
                    text += " Показаны первые 15 000 диапазонов."
            else:
                text = "Файлы совпадают побайтно."
            self.byte_summary = text
            self.listing.set_rows(result["regions"])
            self.text_rows.set_rows(result.get("text", {}).get("rows", []))
            data = result.get("structured", {})
            self.data_rows.set_rows(data.get("rows", []))
            self.key.clear()
            self.key.addItem("Авто", "")
            for name in data.get("columns", []):
                self.key.addItem(name, name)
            if key and self.key.findData(key) < 0:
                self.key.addItem(f"{key} (нет)", key)
            self.requested_key = key
            self.key.setCurrentIndex(self.key.findData(key))
            self.view.model().item(1).setEnabled("text" in result)
            self.view.model().item(2).setEnabled(bool(data))
            self.view.setVisible("text" in result or bool(data))
            self.view.setCurrentIndex(2 if data.get("available") or (key and data) else int("text" in result))
            self.show_mode()
            self.host.go("diff")

        self.host.run("compare", "Сравнение файлов", loaded, other=second, expected_hash=expected_hash, key=key)

    def jump(self, item):
        if item[0] >= self.host.report["size"]:
            self.host.status("Этот диапазон есть только во втором файле.")
        else:
            self.host.navigate(item[0], "hex", item[1])
