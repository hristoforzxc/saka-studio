"""Dockable static views. All panels follow the same file offset."""

from bisect import bisect_right
from datetime import datetime
from html import escape
from struct import unpack

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QMenu,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QToolTip,
    QWidget,
)

from analysis import ARCHITECTURES, address, human, to_va
from colors import BLUE, DIM, GOLD, paint
from inspector import ByteGrid, ByteHighlight, Bytes
from widgets import (
    Table,
    column,
    combo,
    field,
    icon,
    identify,
    label,
    mono,
    number,
    row,
)


def section_at(report, pos):
    return next((s for s in report.get("sections", ()) if s[1] <= pos < s[1] + s[2]), None)


def code_section(report, pos):
    s = section_at(report, pos)
    return bool(s and (s[0] in (".text", "__text") or "X" in s[4] or "INSTRUCTIONS" in s[4]))


class Deck(QStackedWidget):
    def minimumSizeHint(self):
        return QSize(340, 170)

    def sizeHint(self):
        return QSize(720, 430)


class Band(QWidget):
    """A linear file map. Widths correspond to real bytes including gaps and overlays."""

    positionPicked = Signal(object)

    def __init__(self):
        super().__init__()
        self.setFixedHeight(21)
        self.setMinimumWidth(100)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.report, self.file_offset, self.hover = {}, 0, -1
        identify(self, "fileMap", "Карта файла. Щелчок открывает выбранное смещение")

    def load(self, report):
        self.report, self.file_offset, self.hover = report, 0, -1
        self.setVisible(bool(report.get("size")))
        self.update()

    def at(self, x):
        size = self.report.get("size", 0)
        return max(0, min(size - 1, int(x * size / max(1, self.width()))))

    def mouseMoveEvent(self, event):
        x = event.position().x()
        k = self.at(x)
        self.hover = int(x)
        s = section_at(self.report, k)
        msg = (
            f"{escape(s[0])}  ·  {address(s[1])} – {address(s[1] + s[2] - 1)}  ·  {human(s[2])}"
            if s
            else "Вне секций"
        )
        QToolTip.showText(event.globalPosition().toPoint(), f"<b>{address(k)}</b><br>{msg}", self)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.report.get("size"):
            self.positionPicked.emit(self.at(event.position().x()))

    def leaveEvent(self, event):
        self.hover = -1
        self.update()

    def paintEvent(self, event):
        size = self.report.get("size", 0)
        if not size:
            return
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), paint("mutedBg"))
        draw = []
        for name, start, length, _, flags in self.report["sections"]:
            x = start * w // size
            width = max(1, (start + length) * w // size - x)
            role = (
                "sectionCode"
                if name in (".text", "__text", "Code") or "X" in flags or "INSTRUCTIONS" in flags
                else "sectionData"
                if "W" in flags or name in (".data", "Data")
                else "sectionMeta"
                if name in (".rsrc", ".reloc", ".pdata", "__unwind_info")
                else "sectionRead"
            )
            p.fillRect(x, 1, width, h - 2, paint(role))
            p.fillRect(x, 1, 1, h - 2, paint("pane"))
            if width >= 42:
                draw.append((x, width, name))
        if not self.report["sections"]:
            bars = self.report.get("heat", ())
            for i, v in enumerate(bars):
                x = i * w // len(bars)
                p.fillRect(
                    x,
                    1,
                    max(1, (i + 1) * w // len(bars) - x),
                    h - 2,
                    paint("sectionRead" if v < 3 else "sectionCode" if v < 7 else "sectionMeta"),
                )
        p.setPen(paint("text"))
        for x, width, name in draw:
            if p.fontMetrics().horizontalAdvance(name) + 9 < width:
                p.drawText(QRect(x + 2, 0, width - 4, h), Qt.AlignmentFlag.AlignCenter, name)
        x = min(w - 1, self.file_offset * w // size)
        p.fillRect(x - 2, 0, 5, h, paint("pane"))
        p.fillRect(x - 1, 0, 3, h, paint("branch"))
        if self.hover >= 0:
            p.fillRect(self.hover, 0, 1, h, paint("text"))
        p.end()


class Navigator(QWidget):
    """Functions, sections and bookmarks. No inferred runtime addresses."""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.bounds = []
        self.starts = []
        self.names = {}
        self.aliases = {}
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setObjectName("navTabs")
        self.tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.funcs = Table(
            "functionIndex",
            ["Имя", "Адрес"],
            [0, 92],
            {1: lambda v: f"{v:X}" if v >= 0 else "—"},
            {0: "symbol", 1: BLUE},
            (0, 1),
        )
        self.parts = Table(
            "sectionIndex", ["Секция", "Смещение"], [0, 87], {1: lambda v: f"{v:08X}"}, {1: BLUE}, (1,)
        )
        self.marks = Table(
            "bookmarkIndex", ["Адрес", "Комментарий"], [82, 0], {0: lambda v: f"{v:08X}"}, {0: BLUE}, (0,)
        )
        for table, title in ((self.funcs, "Функции"), (self.parts, "Секции"), (self.marks, "Метки")):
            self.tabs.addTab(table, title)
            table.verticalHeader().setDefaultSectionSize(19)
            table.grid.modelReset.connect(self.count_rows)
        self.funcs.picked.connect(self.show_func)
        self.funcs.extra_actions = [
            ("К функции", self.show_func),
            ("К байтам", lambda r: host.navigate(r[2])),
            ("Задать имя…", lambda r: self.rename(r[2])),
            ("Закладка…", lambda r: host.bookmark_at(r[2])),
        ]
        self.text_index = False
        self.parts.picked.connect(self.open_section)
        self.marks.picked.connect(
            lambda r: host.navigate(r[0], "code" if code_section(host.report, r[0]) else "hex")
        )
        self.query = field("Фильтр имён", "filterNavigation")
        self.query.textChanged.connect(self.filter)
        self.query.returnPressed.connect(self.activate_first)
        self.count = label("0", "muted")
        self.tabs.currentChanged.connect(self.tab_changed)
        bar = row(gap=3)
        bar.setContentsMargins(2, 1, 4, 2)
        bar.addWidget(self.query, 1)
        bar.addWidget(self.count)
        layout = column(self, 1)
        layout.addWidget(self.tabs, 1)
        layout.addLayout(bar)
        self.setMinimumWidth(154)
        self.funcs.setColumnWidth(1, 82)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.funcs.setColumnHidden(1, self.width() < 212)
        self.parts.setColumnHidden(1, self.width() < 185)

    def sizeHint(self):
        return QSize(238, 480)

    def show_func(self, item):
        if item[4] == "CIL":
            self.show_managed(item[2])
        else:
            self.host.navigate(item[2], "code" if self.host.report.get("arch") in ARCHITECTURES else "hex")

    def show_managed(self, pos, remember=True):
        if self.host.current != "clr":
            self.host.go("clr")
        elif remember and self.host.position != pos:
            self.host.remember()
            self.host.back.setEnabled(True)
            self.host.forward.setEnabled(False)
        page = self.host.clr
        page.methods.search.clear()
        page.methods.apply_filter()
        table = page.search_table
        idx = next((i for i, j in enumerate(table.grid.order) if table.grid.rows[j][1] == pos), None)
        if idx is not None:
            table.selectRow(idx)
            page.load_method(table.current())

    def rename(self, offset):
        from PySide6.QtWidgets import QInputDialog

        if not self.host.report:
            return
        old = self.aliases.get(str(offset), self.names.get(offset, ""))
        value, accepted = QInputDialog.getText(
            self, "Локальное имя", "Пустое поле удаляет имя из проекта", text=old
        )
        if not accepted:
            return
        value = value.strip()[:180]
        if value:
            self.aliases[str(offset)] = value
        else:
            self.aliases.pop(str(offset), None)
        self.host.put_state("aliases/" + self.host.report["sha256"], self.aliases)
        self.load(self.host.report, False)
        self.host.code.refresh_annotations()
        if self.host.current == "code" and not self.host.code.select_at(offset):
            self.host.navigate(offset, "code")
        elif self.host.current == "hex":
            self.host.hex.seek(offset)
        else:
            self.host.cursor_at(offset)

    def load(self, report, reset=True):
        if reset:
            self.aliases = self.host.get_state("aliases/" + report["sha256"], {}) if report else {}
            self.query.clear()
            for table in (self.funcs, self.parts, self.marks):
                table.grid.query = ""
        self.aliases = {
            str(k): v
            for k, v in self.aliases.items()
            if str(k).isascii()
            and str(k).isdigit()
            and len(str(k)) <= 19
            and int(k) < report.get("size", 0)
            and isinstance(v, str)
        }
        nodes = {}
        for name, pos, va, size, kind in report.get("functions", ()):
            if 0 <= pos < report["size"]:
                nodes[pos] = (name, va if va >= 0 else pos, pos, size, kind)
        for kind, group, name, va, pos in report.get("symbols", ()):
            if kind in ("Экспорт", "Метод", "Функция") and 0 <= pos < report["size"]:
                nodes[pos] = (name, va if va >= 0 else pos, pos, nodes.get(pos, (0, 0, 0, 0))[3], kind)
        for name, pos, va, _ in report.get("methods", ()):
            nodes[pos] = (name, va, pos, 0, "CIL")
        start = report.get("start", -1)
        if 0 <= start < report.get("size", 0):
            nodes[start] = ("start", report["entry"], start, nodes.get(start, (0, 0, 0, 0))[3], "Entry")
        for key, name in self.aliases.items():
            pos = int(key)
            item = nodes.get(pos)
            va = to_va(report, pos)
            nodes[pos] = (
                name,
                va if va >= 0 else pos,
                pos,
                item[3] if item else 0,
                item[4] if item else "Пользователь",
            )
        self.starts = sorted(nodes)
        self.bounds = [nodes[x] for x in self.starts]
        self.names = {x: nodes[x][0] for x in self.starts}
        self.funcs.set_rows(self.bounds)
        self.update_text_index()
        self.marks.set_rows(self.host.notes_data)
        if reset:
            self.tabs.setCurrentIndex(0 if nodes else 1)
        self.count_rows()

    def update_text_index(self):
        view = self.host.data_view
        self.text_index = view.available and not self.host.report.get("sections")
        if self.text_index:
            from data_view import TEXT_COLUMNS, TREE_COLUMNS

            records = []
            for i, item in enumerate(view.table.grid.rows):
                if view.table.grid.headers == TREE_COLUMNS:
                    name = item[1]
                elif view.table.grid.headers == TEXT_COLUMNS:
                    name = f"{item[1]}   {item[3][:80]}"
                else:
                    name = f"{item[1]}   {str(item[2])[:80]}"
                records.append((name, item[0], item[-1], i))
        else:
            records = self.host.report.get("sections", [])
        self.tabs.setTabText(1, "Данные" if self.text_index else "Секции")
        self.parts.grid.headers[0] = "Запись" if self.text_index else "Секция"
        self.parts.set_rows(records)
        if self.tabs.currentWidget() == self.parts:
            self.tab_changed(1)

    def open_section(self, r):
        if not self.text_index:
            self.host.navigate(r[1], "code" if code_section(self.host.report, r[1]) else "hex")
            return
        view = self.host.data_view
        self.host.go("data_view")
        if r[3] not in view.table.grid.order:
            view.search.clear()
            view.listing.apply_filter()
        i = view.table.grid.order.index(r[3])
        view.table.selectRow(i)
        view.table.scrollTo(view.table.grid.index(i, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
        self.host.cursor_at(r[1], length=r[2])

    def current_function(self, pos):
        idx = bisect_right(self.starts, pos) - 1
        if idx < 0:
            return None
        item = self.bounds[idx]
        if item[2] == pos or (item[3] > 0 and pos - item[2] < item[3]):
            return item
        return None

    def current_table(self) -> Table | None:
        table = self.tabs.currentWidget()
        return table if isinstance(table, Table) else None

    def follow(self, pos):
        table = self.current_table()
        if table is None:
            return
        if table == self.funcs:
            idx = bisect_right(self.starts, pos) - 1
            if idx < 0 or not self.current_function(pos):
                table.clearSelection()
                return
        elif table == self.parts:
            idx = next((i for i, r in enumerate(self.parts.grid.rows) if r[1] <= pos < r[1] + r[2]), -1)
        else:
            idx = next((i for i, r in enumerate(self.marks.grid.rows) if r[0] == pos), -1)
        if idx < 0:
            table.clearSelection()
            return
        if table.grid.sort_col >= 0 or table.grid.query:
            try:
                idx = table.grid.order.index(idx)
            except ValueError:
                table.clearSelection()
                return
        if table.currentIndex().row() != idx or not table.selectionModel().isRowSelected(idx):
            table.selectRow(idx)
            table.scrollTo(table.grid.index(idx, 0), QAbstractItemView.ScrollHint.EnsureVisible)

    def count_rows(self):
        tab = self.current_table()
        if tab is not None and hasattr(self, "count"):
            self.count.setText(number(len(tab.grid.order)))

    def tab_changed(self, idx):
        table = self.current_table()
        if table is None:
            return
        self.query.setPlaceholderText(
            ("Фильтр имён", "Фильтр записей" if self.text_index else "Фильтр секций", "Фильтр меток")[idx]
        )
        self.query.setText(table.grid.query)
        self.count_rows()
        if self.host.report:
            self.follow(self.host.position)

    def filter(self, text):
        table = self.current_table()
        if table is not None:
            table.filter(text)

    def activate_first(self):
        tab = self.current_table()
        if tab is not None and tab.grid.order:
            tab.selectRow(0)
            tab.picked.emit(tab.current())


class Properties(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.title = label("Текущий адрес", "group")
        self.values = Table(
            "cursorValues",
            ["Поле", "Значение"],
            [81, 0],
            colors={0: DIM, 1: BLUE},
            monospaced=(1,),
            sortable=False,
        )
        self.values.horizontalHeader().hide()
        self.values.setAlternatingRowColors(False)
        self.values.verticalHeader().setDefaultSectionSize(19)
        self.values.extra_actions = [
            ("Копировать значение", lambda item: QApplication.clipboard().setText(str(item[1])))
        ]
        self.order = combo(["LE", "BE"], "previewOrder", "Порядок байтов при просмотре чисел")
        self.order.setFixedWidth(57)
        self.order.currentIndexChanged.connect(lambda: self.show_pos(host.position))
        self.data = Table(
            "cursorTypes",
            ["Тип", "Значение"],
            [77, 0],
            colors={0: DIM, 1: GOLD},
            monospaced=(0, 1),
            sortable=False,
        )
        self.data.verticalHeader().setDefaultSectionSize(19)
        self.data.horizontalHeader().hide()
        self.data.extra_actions = self.values.extra_actions
        self.desc = label("Интерпретация", "group")
        head = row(gap=0)
        head.addWidget(self.desc, 1)
        head.addWidget(self.order)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(mono(10))
        self.detail.setAccessibleName("Инструкция и комментарий")
        self.detail.setMinimumHeight(35)
        self.detail.setMaximumHeight(82)
        self.detail.setTabChangesFocus(True)
        self.content = column(self, 0)
        self.content.addWidget(self.title)
        self.content.addWidget(self.values, 10)
        self.content.addLayout(head)
        self.content.addWidget(self.data, 10)
        self.content.addWidget(label("Контекст", "group"))
        self.content.addWidget(self.detail, 4)
        self.setMinimumWidth(158)

    def sizeHint(self):
        return QSize(265, 445)

    def show_pos(self, pos):
        r = self.host.report
        if not r.get("size"):
            self.values.set_rows([])
            self.data.set_rows([])
            self.detail.clear()
            return
        va, part = to_va(r, pos), section_at(r, pos)
        function = self.host.navigator.current_function(pos)
        info = [
            ("Формат", r["format"]),
            ("Арх.", r["arch"] or "—"),
            ("Файл", address(pos)),
            ("VA", address(va)),
        ]
        if r["base"] >= 0 and va >= r["base"]:
            info.append(("RVA", address(va - r["base"])))
        if part:
            info.extend(
                [
                    ("Секция", part[0] + ("   " + part[4] if part[4] else "")),
                    ("В секции", f"+{address(pos - part[1])}"),
                ]
            )
        if function:
            info.append(("Функция", function[0] + (f"+{pos - function[2]:X}h" if pos > function[2] else "")))
        row_data = self.host.code.row_at(pos)
        instruction = ""
        if row_data:
            instruction = (row_data[3] + " " + row_data[4]).rstrip()
            if row_data[7] >= 0:
                info.append(("Цель", address(row_data[7])))
            if row_data[5]:
                instruction += "\n" + row_data[5]
        self.values.set_rows(info)
        raw = self.host.hex.model.read(pos, 16)
        order = ">" if self.order.currentIndex() else "<"
        results = []
        for field_name, fmt, n in [
            ("uint8", "B", 1),
            ("int8", "b", 1),
            ("uint16", "H", 2),
            ("int16", "h", 2),
            ("uint32", "I", 4),
            ("int32", "i", 4),
            ("uint64", "Q", 8),
            ("int64", "q", 8),
            ("float", "f", 4),
            ("double", "d", 8),
        ]:
            if n <= len(raw):
                v = unpack(order + fmt, raw[:n])[0]
                results.append((field_name, format(v, ".9g") if isinstance(v, float) else str(v)))
        if raw:
            results.extend(
                [("bin", f"{raw[0]:08b}"), ("ASCII", "".join(chr(b) if 32 <= b < 127 else "·" for b in raw))]
            )
        self.data.set_rows(results)
        note = dict(self.host.notes_data).get(pos, "")
        self.detail.setPlainText(instruction or note or raw.hex(" ").upper())


class OutputTabs(QTabWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.setDocumentMode(True)
        self.setObjectName("outputs")
        self.linked = identify(ByteGrid(), "linkedDump", "Дамп текущего адреса")
        self.model = Bytes(self)
        self.model.failed.connect(host.alert)
        grid = self.linked
        grid.setModel(self.model)
        grid.setItemDelegate(ByteHighlight(grid))
        grid.setFont(mono())
        grid.setShowGrid(False)
        grid.setWordWrap(False)
        grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        grid.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        grid.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        grid.verticalHeader().hide()
        grid.verticalHeader().setMinimumSectionSize(16)
        grid.verticalHeader().setDefaultSectionSize(19)
        header = grid.horizontalHeader()
        header.setMinimumSectionSize(22)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 98), (17, 154)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            grid.setColumnWidth(col, width)
        grid.clicked.connect(self.pick)
        grid.doubleClicked.connect(lambda idx: host.navigate(self.model.position(idx), "hex"))
        grid.moveCursorBy.connect(self.move_selection)
        grid.copied.connect(self.copy)
        grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        grid.customContextMenuRequested.connect(self.context)
        self.refs = Table(
            "references",
            ["Откуда", "Куда", "Тип", "Переход / данные", "Комментарий"],
            [126, 126, 90, 0, 0],
            {0: address, 1: address},
            {0: BLUE, 1: BLUE, 2: "symbol", 4: "comment"},
            (0, 1, 3, 4),
        )
        self.refs.picked.connect(lambda item: host.navigate(item[5], "code"))
        self.refs.extra_actions = [
            ("К источнику", lambda item: host.navigate(item[5], "code")),
            ("К цели", lambda item: host.navigate(item[6], item[7])),
        ]
        self.journal = identify(QPlainTextEdit(), "journal", "Журнал операций")
        self.journal.setReadOnly(True)
        self.journal.setFont(mono())
        self.journal.setMaximumBlockCount(800)
        self.journal.setTabChangesFocus(True)
        self.addTab(grid, icon("hex", BLUE), "Дамп")
        self.addTab(self.refs, icon("go", "branch"), "Ссылки")
        self.addTab(self.journal, icon("log", DIM), "Журнал")
        self.setTabToolTip(1, "Прямые ссылки в текущем фрагменте листинга")
        self.keep = QToolButton()
        self.keep.setText("Синхронизация")
        self.keep.setCheckable(True)
        self.keep.setChecked(True)
        self.keep.setToolTip("Следовать за выбранной инструкцией")
        self.keep.setAccessibleName("Связать выделение в листинге и дампе")
        self.keep.toggled.connect(lambda on: self.follow(host.position) if on else None)
        self.setCornerWidget(self.keep)
        self.currentChanged.connect(lambda i: self.keep.setVisible(i == 0 and bool(self.model.total)))
        self.setMinimumHeight(85)
        self.setMinimumWidth(220)

    def sizeHint(self):
        return QSize(830, 208)

    def log(self, message):
        self.journal.appendPlainText(datetime.now().strftime("%H:%M:%S") + "  " + str(message))

    def load(self):
        self.model.load(self.host.path, self.host.report)
        self.auto_tab = False
        self.refs.set_rows([])
        self.setTabText(1, "Ссылки")
        self.setTabToolTip(1, "Прямые ссылки в текущем фрагменте листинга")
        enabled = bool(self.host.report.get("size"))
        self.setTabEnabled(0, enabled)
        self.setTabEnabled(1, enabled)
        self.setCurrentIndex(0 if enabled else 2)
        self.keep.setVisible(enabled and self.currentIndex() == 0)
        self.keep.setChecked(True)

    def show_refs(self, rows, limit_label):
        self.refs.set_rows(rows)
        self.setTabText(1, f"Ссылки · {len(rows)}")
        self.setTabToolTip(1, limit_label)
        self.setCurrentIndex(1)
        self.host.bottom_dock.show()
        self.host.bottom_dock.raise_()
        if rows:
            self.refs.selectRow(0)
            self.refs.setFocus()
        self.host.status(limit_label)

    def follow(self, pos, length=1, force=False):
        model = self.model
        if not 0 <= pos < model.total or (not force and not self.keep.isChecked()):
            return
        model.set_page(pos)
        model.selected, model.length = pos, min(length, model.total - pos)
        idx = model.index((pos - model.start) // 16, pos % 16 + 1)
        self.linked.setCurrentIndex(idx)
        if not self.linked.viewport().rect().contains(self.linked.visualRect(idx)):
            self.linked.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
        self.linked.viewport().update()

    def pick(self, idx):
        pos = self.model.position(idx)
        if 0 <= pos < self.model.total:
            self.follow(pos, 1, True)
            if self.keep.isChecked():
                self.host.cursor_at(pos, from_dump=True)

    def move_selection(self, delta):
        pos = max(0, min(self.model.total - 1, self.model.selected + delta))
        self.follow(pos, 1, True)
        if self.keep.isChecked():
            self.host.cursor_at(pos, from_dump=True)

    def copy(self):
        d = self.model.read(self.model.selected, min(self.model.length, 1048576))
        if d:
            QApplication.clipboard().setText(d.hex(" ").upper())

    def context(self, point):
        idx = self.linked.indexAt(point)
        if idx.isValid():
            self.pick(idx)
        if not self.model.total:
            return
        pos = self.model.selected
        menu = QMenu(self)
        menu.addAction("Копировать HEX\tCtrl+C", self.copy)
        menu.addAction("Открыть в HEX", lambda: self.host.navigate(pos))
        menu.addAction("В листинг", lambda: self.host.navigate(pos, "code"))
        menu.addAction("Поставить закладку", lambda: self.host.bookmark_at(pos))
        menu.exec(self.linked.viewport().mapToGlobal(point))
