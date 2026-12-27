"""Dense, address-linked code listing for the saka studio workbench."""

import re
from functools import lru_cache

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFontMetrics, QPainter, QPen, QPolygon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QStyle,
    QStyledItemDelegate,
)

from analysis import address
from colors import paint
from widgets import Table, mono

TOKENS = re.compile(
    r"(?i)(?P<reg>\b(?:[re]?(?:[abcd]x|[sd]i|[sb]p|ip)|[abcd][hl]|[bs]pl|[sd]il|r\d{1,2}[dwb]?|[xyz]?mm\d+|[sdcefg]s|[xwrvqsdtfa]\d+|lr|pc|sp|fp|zero|ra|gp|[wx]zr|wsp|cr\d+|dr\d+|st\d*)\b)|(?P<num>\b(?:0x[0-9a-f]+|\d+)\b)|(?P<kw>\b(?:byte|[dq]?word|ptr|xmmword|ymmword|zmmword|short|near|far)\b)"
)


@lru_cache(maxsize=6500)
def operands(text):
    last = 0
    pieces = []
    for m in TOKENS.finditer(text):
        if m.start() > last:
            pieces.append(("text", text[last : m.start()]))
        assert m.lastgroup is not None
        pieces.append(({"reg": "register", "num": "number", "kw": "dim"}[m.lastgroup], m[0]))
        last = m.end()
    if last < len(text):
        pieces.append(("text", text[last:]))
    return pieces


class ListingDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        table = self.parent()
        if not isinstance(table, ListingTable):
            return
        data = table.grid.raw(index.row())
        if data is None:
            return
        col = index.column()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        current = index.row() == table.currentIndex().row()
        rect = option.rect
        painter.save()
        painter.setClipRect(rect)
        bg = "selectedCode" if selected else "mutedBg" if col == 0 else "codeBg"
        if not selected and index.row() in table.labels and col != 0:
            bg = "labelBg"
        painter.fillRect(rect, paint(bg))
        if col in (0, 1, 2, 4):
            painter.fillRect(rect.right(), rect.top(), 1, rect.height(), paint("line"))
        if table.show_grid and col and index.row() in table.labels:
            painter.fillRect(rect.left(), rect.top(), rect.width(), 1, paint("line"))
        if col == 0:
            if current:
                x, y = rect.right() - 3, rect.center().y()
                painter.setBrush(paint("branch"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawPolygon(QPolygon([QPoint(x, y), QPoint(x - 7, y - 5), QPoint(x - 7, y + 5)]))
            if data[0] in table.notes:
                painter.fillRect(rect.x() + 1, rect.y() + 3, 4, rect.height() - 6, paint("marker"))
            if index.row() in table.hits:
                painter.fillRect(rect.x() + 6, rect.y() + 3, 4, rect.height() - 6, paint("hot"))
            painter.restore()
            return
        font = table.fixed
        kind = data[6]
        if col == 1 and current or col == 3 and kind in ("jump", "branch", "call", "return"):
            font = table.bold
        painter.setFont(font)
        fmt = painter.fontMetrics()
        x = rect.x() + 5
        y = rect.y() + (rect.height() - fmt.height()) // 2 + fmt.ascent()
        if col == 4:
            for tone, text in operands(data[4]):
                if x > rect.right():
                    break
                if tone == "number" and data[9] == "code":
                    tone = "symbol"
                painter.setPen(paint(tone))
                painter.drawText(x, y, text)
                x += fmt.horizontalAdvance(text)
        else:
            tone = {1: "active" if current else "blue", 2: "dim", 3: "mnemonic", 5: "comment"}[col]
            if col == 3:
                tone = {
                    "call": "symbol",
                    "return": "branch",
                    "branch": "branch",
                    "jump": "branch",
                    "data": "dim",
                }.get(kind, tone)
            if col == 5 and data[0] in table.notes:
                tone = "number"
            painter.setPen(paint(tone))
            text = table.grid.text(data, col)
            if col == 2 and fmt.horizontalAdvance(text) > rect.width() - 8:
                text = data[2].replace(" ", "")
            painter.drawText(
                x, y, fmt.elidedText(text, Qt.TextElideMode.ElideRight, max(5, rect.width() - 8))
            )
        painter.restore()


class ListingTable(Table):
    def __init__(self, owner):
        self.owner = owner
        self.fixed = mono(10)
        self.bold = mono(10)
        self.bold.setBold(True)
        self.labels, self.notes, self.arcs = {}, {}, []
        self.hits = set()
        self.show_grid = True
        self.digits = 8
        super().__init__(
            "instructions",
            ["↳", "Адрес", "Байты", "Код", "Операнды", "Комментарий"],
            [40, 114, 152, 76, 0, 180],
            {0: address, 1: lambda v: f"{v:0{self.digits}X}"},
            {},
            range(6),
            False,
        )
        self.setFont(self.fixed)
        self.setAlternatingRowColors(False)
        self.setItemDelegate(ListingDelegate(self))
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        self.verticalHeader().setDefaultSectionSize(19)
        head = self.horizontalHeader()
        head.setSectionsMovable(False)
        head.setMinimumSectionSize(35)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        head.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        head.setStretchLastSection(True)
        self.compact = None
        self._adapting = False
        self.setColumnWidth(4, 215)

    def tune(self, force=False):
        if self._adapting:
            return
        width = self.viewport().width()
        mode = 0 if width < 585 else 1 if width < 750 else 2 if width < 970 else 3
        if self.compact == mode and not force:
            return
        self._adapting = True
        self.compact = mode
        char = QFontMetrics(self.fixed).horizontalAdvance("0")
        addr = (self.digits * char) + 16
        self.setColumnHidden(2, mode == 0)
        self.setColumnHidden(5, mode == 0)
        self.horizontalHeader().setStretchLastSection(False)
        for i, w in enumerate(
            [
                40,
                addr,
                (14 if mode == 1 else 20 if mode == 2 else 25) * char + 10,
                char * 8 + 8,
                (21 if mode == 1 else 26 if mode == 2 else 32) * char + 10,
                135,
            ]
        ):
            self.setColumnWidth(i, w)
        self.horizontalHeader().setStretchLastSection(True)
        self._adapting = False

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.tune()
        idx = self.currentIndex()
        if idx.isValid() and self.hasFocus():
            self.scrollTo(idx, QAbstractItemView.ScrollHint.EnsureVisible)

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.arcs or self.isColumnHidden(0):
            return
        painter = QPainter(self.viewport())
        left = self.columnViewportPosition(0)
        right = left + self.columnWidth(0) - 11
        painter.setClipRect(QRect(left, 0, self.columnWidth(0), self.viewport().height()))
        current = self.currentIndex().row()
        height = self.verticalHeader().defaultSectionSize()
        start = max(0, self.rowAt(0))
        last = start + self.viewport().height() // max(1, height) + 2
        focus = []
        for a, b, lane in self.arcs:
            if max(a, b) < start or min(a, b) > last:
                continue
            if a == current or b == current:
                focus.append((a, b, lane))
                continue
            self.draw_arc(painter, a, b, lane, right, height, False)
        for a, b, lane in focus:
            self.draw_arc(painter, a, b, lane, right, height, True)
        painter.end()

    def draw_arc(self, p, a, b, lane, right, h, active):
        y1 = self.rowViewportPosition(a) + h // 2
        y2 = self.rowViewportPosition(b) + h // 2
        y1 = max(-30, min(self.viewport().height() + 30, y1))
        y2 = max(-30, min(self.viewport().height() + 30, y2))
        x = right - 7 - lane * 4
        p.setPen(QPen(paint("arrow" if active else "guide"), 2 if active else 1))
        p.drawLine(right, y1, x, y1)
        p.drawLine(x, y1, x, y2)
        p.drawLine(x, y2, right, y2)
        p.drawLine(right - 3, y2 - 3, right, y2)
        p.drawLine(right - 3, y2 + 3, right, y2)

    def keyPressEvent(self, event):
        if event.modifiers() == Qt.KeyboardModifier.NoModifier:
            keys = {
                Qt.Key.Key_Space: self.owner.toggle_graph,
                Qt.Key.Key_X: self.owner.references,
                Qt.Key.Key_N: self.owner.rename,
                Qt.Key.Key_G: self.owner.host.goto,
                Qt.Key.Key_Semicolon: self.owner.host.bookmark,
                Qt.Key.Key_H: self.owner.show_hex,
            }
            if event.key() in keys:
                keys[event.key()]()
                return
        super().keyPressEvent(event)
