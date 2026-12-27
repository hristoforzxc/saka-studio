"""Virtual, read-only bytes and instruction views sharing the same file cursor."""

import re
import struct
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QMenu,
    QStyledItemDelegate,
    QTableView,
    QWidget,
)

from analysis import MIB, address, human, stamp, to_offset
from colors import paint
from widgets import (
    ALIGN,
    CENTER,
    DISPLAY,
    FOREGROUND,
    HORIZONTAL,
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


def parse_number(value):
    token = value.strip().replace("_", "").replace(" ", "").lower()
    if not token:
        raise ValueError("Введите число, например 4096 или 0x1000.")
    if token.endswith("h"):
        return int(token[:-1], 16)
    return int(token, 16 if token.startswith("0x") or re.search("[a-f]", token) else 10)


def resolve_position(value, kind, report):
    try:
        position = parse_number(value)
    except ValueError:
        raise ValueError("Введите десятичное число или адрес вида 0x1A20.") from None
    if kind == "RVA":
        if report["base"] < 0:
            raise ValueError("Базовый адрес для этого формата не определён.")
        position += report["base"]
    if kind in ("VA", "RVA"):
        position = to_offset(report, position)
        if position < 0:
            raise ValueError("У этого адреса нет байтов в файле.")
    if not 0 <= position < report["size"]:
        raise ValueError(f"Смещение должно быть от 0 до {address(report['size'] - 1)}.")
    return position


def search_bytes(text, mode):
    if mode == "HEX":
        try:
            needle = bytes.fromhex(re.sub(r"(?i)0x|\\x|[\s,]", "", text))
        except ValueError:
            raise ValueError("Нужны пары шестнадцатеричных цифр, например 4D 5A.") from None
    else:
        needle = text.encode({"UTF-8": "utf8", "UTF-16 LE": "utf-16-le", "UTF-16 BE": "utf-16-be"}[mode])
    if not needle:
        raise ValueError("Введите последовательность для поиска.")
    return needle


class Bytes(QAbstractTableModel):
    failed = Signal(str)
    PAGE = 16 * MIB
    CACHE = 65536

    def __init__(self, parent):
        super().__init__(parent)
        self.path = None
        self.version = None
        self.total = self.start = self.selected = self.length = 0
        self.cache_start = -1
        self.cache = b""
        self.error = ""

    def load(self, path, report):
        self.beginResetModel()
        self.path = Path(path) if path else None
        self.version = report.get("stamp")
        self.total = report.get("size", 0)
        self.start = self.selected = self.length = 0
        self.cache_start, self.cache = -1, b""
        self.error = ""
        self.endResetModel()

    def set_page(self, position):
        start = position // self.PAGE * self.PAGE
        if start != self.start:
            self.beginResetModel()
            self.start = start
            self.endResetModel()

    def read(self, position, size):
        if self.path is None or position < 0 or position >= self.total or self.error:
            return b""
        end = min(position + size, self.total)
        if self.cache_start <= position and end <= self.cache_start + len(self.cache):
            return self.cache[position - self.cache_start : end - self.cache_start]
        try:
            with self.path.open("rb") as stream:
                if stamp(stream) != self.version:
                    raise ValueError("Файл изменился. Нажмите F5 для повторного анализа.")
                start = position // self.CACHE * self.CACHE
                stream.seek(start)
                self.cache = stream.read(max(self.CACHE, end - start))
                self.cache_start = start
                return self.cache[position - start : end - start]
        except (OSError, ValueError) as exc:
            self.error = str(exc)
            QTimer.singleShot(0, lambda: self.failed.emit(self.error))
            return b""

    def rowCount(self, parent=None):
        return 0 if parent and parent.isValid() else (min(self.PAGE, self.total - self.start) + 15) // 16

    def columnCount(self, parent=None):
        return 0 if parent and parent.isValid() else 18

    def headerData(self, section, orientation, role=DISPLAY):
        if orientation == HORIZONTAL and role == DISPLAY:
            return {0: "Смещение", 17: "ASCII"}.get(section, f"{section - 1:02X}")
        return None

    def position(self, index):
        return self.start + 16 * index.row() + (index.column() - 1 if 1 <= index.column() <= 16 else 0)

    def data(self, index, role=DISPLAY):
        if not index.isValid():
            return None
        if role == ALIGN:
            return CENTER
        if role not in (DISPLAY, FOREGROUND, Qt.ItemDataRole.BackgroundRole):
            return None
        col = index.column()
        pos = self.position(index)
        if col in (0, 17):
            if role == FOREGROUND:
                return paint("blue" if col == 0 else "comment")
            if role == DISPLAY:
                if col == 0:
                    return f"{pos:08X}"
                return "".join(chr(b) if 32 <= b < 127 else "·" for b in self.read(pos, 16)).ljust(16)
            return None
        if pos >= self.total:
            return None
        if role == Qt.ItemDataRole.BackgroundRole:
            return paint("selected") if self.selected <= pos < self.selected + self.length else None
        byte = self.read(pos, 1)
        if not byte:
            return None
        if role == DISPLAY:
            return byte.hex().upper()
        return paint("null") if not byte[0] else None


class ByteHighlight(QStyledItemDelegate):
    def paint(self, painter, option, index):
        background = index.data(Qt.ItemDataRole.BackgroundRole)
        view = self.parent()
        if not background or not isinstance(view, QTableView) or index == view.currentIndex():
            super().paint(painter, option, index)
            return
        painter.save()
        painter.fillRect(option.rect, background)
        painter.setPen(paint("onSelect"))
        painter.setFont(option.font)
        painter.drawText(option.rect, CENTER, index.data() or "")
        painter.restore()


class ByteGrid(QTableView):
    moveCursorBy = Signal(int)
    copied = Signal()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copied.emit()
            return
        distances = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: -16, Qt.Key.Key_Down: 16}
        if event.key() in distances:
            self.moveCursorBy.emit(distances[event.key()])
        else:
            super().keyPressEvent(event)


class HexPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.needle = b""
        self.last_hit = -1
        self.anchor = 0
        self.updating = False
        layout = column(self)
        top = row(gap=7)
        self.mode = combo(["HEX", "UTF-8", "UTF-16 LE", "UTF-16 BE"], "findEncoding", "Кодировка поиска")
        self.mode.setFixedWidth(112)
        self.query = field("Поиск по всему файлу, например 4D 5A", "findBytes")
        self.query.setFont(mono())
        self.mode.currentIndexChanged.connect(self.encoding_changed)
        self.query.returnPressed.connect(self.search)
        top.addWidget(self.mode)
        top.addWidget(self.query, 1)
        top.addWidget(
            button(
                "", lambda: self.search(True), "back", tip="Предыдущее совпадение · Shift+F3", name="prevHit"
            )
        )
        top.addWidget(button("Найти", lambda: self.search(), "next", tip="Далее · F3", name="nextHit"))
        top.addWidget(button("К адресу", host.goto, tip="Ctrl+G", name="gotoOffset"))
        top.addWidget(button("", host.bookmark, "notes", tip="Закладка · Ctrl+B", name="markByte"))
        layout.addLayout(top)
        self.grid = identify(ByteGrid(), "hexGrid", "Байты файла")
        self.model = Bytes(self)
        self.model.failed.connect(host.alert)
        self.grid.setModel(self.model)
        self.grid.setItemDelegate(ByteHighlight(self.grid))
        self.grid.setFont(mono(10))
        self.grid.setShowGrid(False)
        self.grid.setAlternatingRowColors(True)
        self.grid.setWordWrap(False)
        self.grid.verticalHeader().hide()
        self.grid.verticalHeader().setMinimumSectionSize(17)
        self.grid.verticalHeader().setDefaultSectionSize(20)
        self.grid.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.grid.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.grid.horizontalHeader()
        header.setMinimumSectionSize(24)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 95), (17, 146)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.grid.setColumnWidth(col, width)
        self.grid.selectionModel().currentChanged.connect(self.cell_changed)
        self.grid.copied.connect(self.copy)
        self.grid.moveCursorBy.connect(self.move_cursor)
        self.grid.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.context)
        layout.addWidget(self.grid, 1)
        self.paging = QWidget()
        pages = row(self.paging)
        self.prev = button("Предыдущая часть", lambda: self.seek(self.model.start - self.model.PAGE), "back")
        self.next = button("Следующая часть", lambda: self.seek(self.model.start + self.model.PAGE), "next")
        self.range = label("", "muted")
        pages.addWidget(self.prev)
        pages.addStretch()
        pages.addWidget(self.range)
        pages.addStretch()
        pages.addWidget(self.next)
        layout.addWidget(self.paging)
        bottom = panel()
        tools = row(bottom, 5, 3)
        self.inspect = label("", selectable=True)
        self.inspect.setFont(mono())
        self.inspect.setMinimumWidth(0)
        from PySide6.QtWidgets import QSizePolicy

        self.inspect.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.byte_order = combo(["LE", "BE"], "inspectOrder", "Порядок байтов")
        self.byte_order.setFixedWidth(72)
        self.byte_order.currentIndexChanged.connect(self.details)
        tools.addWidget(self.byte_order)
        tools.addWidget(self.inspect, 1)
        tools.addWidget(button("", self.copy, "copy", tip="Копировать выделение · Ctrl+C", name="copyBytes"))
        tools.addWidget(
            button(
                "Код",
                lambda: host.navigate(self.model.selected, "code"),
                "code",
                "tinted",
                name="bytesToCode",
            )
        )
        layout.addWidget(bottom)

    def load(self, path, report):
        self.model.load(path, report)
        self.needle = b""
        self.last_hit = -1
        self.anchor = 0
        self.query.clear()
        self.paging.setVisible(self.model.total > self.model.PAGE)
        self.byte_order.setCurrentIndex(int(report.get("endian") == "BIG"))
        self.inspect.clear()
        self.grid.scrollToTop()

    def encoding_changed(self):
        self.query.setPlaceholderText(
            "Например 4D 5A" if self.mode.currentIndex() == 0 else "Введите текст для поиска"
        )
        self.query.setFocus()

    def search(self, reverse=False):
        try:
            needle = search_bytes(self.query.text(), self.mode.currentText())
        except ValueError as exc:
            self.host.alert(str(exc))
            self.query.setFocus()
            return
        same = self.needle == needle and self.last_hit == self.model.selected
        start = self.model.selected + ((-1 if reverse else 1) if same else 0)

        def found(pos):
            if pos < 0:
                self.host.status("Совпадений нет")
                return
            self.needle, self.last_hit = needle, pos
            self.host.navigate(pos, "hex", len(needle))
            wrap = pos > start if reverse else pos < start
            self.host.status(
                f"Найдено {number(len(needle))} байт · {address(pos)}" + (" · по кругу" if wrap else "")
            )

        self.host.run("search", "Поиск по файлу", found, hex=needle.hex(), start=start, reverse=reverse)

    def move_cursor(self, delta):
        pos = min(self.model.total - 1, max(0, self.host.position + delta))
        self.seek(pos, extend=bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier))

    def cell_changed(self, index, old):
        if self.updating or not index.isValid():
            return
        pos = min(self.model.total - 1, self.model.position(index))
        self.seek(pos, extend=bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier))

    def seek(self, pos, length=1, extend=False):
        model = self.model
        if not 0 <= pos < model.total:
            return
        self.updating = True
        try:
            model.set_page(pos)
            if extend:
                model.selected = min(pos, self.anchor)
                model.length = abs(pos - self.anchor) + 1
            else:
                self.anchor = model.selected = pos
                model.length = min(length, model.total - pos)
            index = model.index((pos - model.start) // 16, pos % 16 + 1)
            self.grid.setCurrentIndex(index)
            self.grid.scrollTo(index)
            self.grid.viewport().update()
            self.prev.setEnabled(model.start > 0)
            self.next.setEnabled(model.start + model.PAGE < model.total)
            self.range.setText(
                f"{address(model.start)} – {address(min(model.total, model.start + model.PAGE) - 1)}"
            )
            self.host.cursor_at(pos, length=1 if extend else model.length)
            self.details()
        finally:
            self.updating = False

    def details(self):
        data = self.model.read(self.model.selected, 8)
        order = "<" if self.byte_order.currentIndex() == 0 else ">"
        parts = []
        for size, code in ((1, "B"), (2, "H"), (4, "I"), (8, "Q")):
            if len(data) >= size:
                parts.append(f"u{size * 8}  {struct.unpack_from(order + code, data)[0]}")
        if self.model.length > 1:
            parts.insert(0, human(self.model.length))
        self.inspect.setText("   ·   ".join(parts))
        self.inspect.setToolTip(self.inspect.text())

    def copy(self):
        if self.model.length > MIB:
            self.host.alert("Для буфера обмена выделите до 1 МиБ.")
            return
        data = self.model.read(self.model.selected, self.model.length)
        if data:
            QApplication.clipboard().setText(data.hex(" ").upper())
            self.host.status(f"Скопировано {human(len(data))}")

    def context(self, point):
        menu = QMenu(self)
        menu.addAction("Копировать HEX\tCtrl+C", self.copy)
        menu.addAction(
            "Копировать смещение", lambda: QApplication.clipboard().setText(address(self.host.position))
        )
        menu.addAction("Закладка\tCtrl+B", self.host.bookmark)
        menu.addAction("Открыть в дизассемблере", lambda: self.host.navigate(self.model.selected, "code"))
        menu.exec(self.grid.viewport().mapToGlobal(point))
