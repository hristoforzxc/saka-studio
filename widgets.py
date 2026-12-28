"""Shared native Qt controls, table model and interactive entropy graph."""

from functools import lru_cache
from html import escape

from PySide6.QtCore import (
    QAbstractTableModel,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QTableView,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from analysis import address
from colors import ACCENT, BLUE, DIM, GOLD, paint, set_theme, tint
from project_io import csv_bytes

# Keep the public control and theme imports available to existing views.
__all__ = [
    "ACCENT", "ALIGN", "BLUE", "CENTER", "DIM", "DISPLAY", "FONT", "FOREGROUND", "GOLD",
    "HORIZONTAL", "LEFT", "RIGHT", "STROKES", "TOOLTIP", "DropDown", "EntropyGraph",
    "FilterTable", "Rows", "Table", "button", "column", "combo", "field", "icon", "identify",
    "label", "mono", "number", "paint", "panel", "row", "set_theme", "tint",
]

DISPLAY = Qt.ItemDataRole.DisplayRole
FOREGROUND = Qt.ItemDataRole.ForegroundRole
TOOLTIP = Qt.ItemDataRole.ToolTipRole
ALIGN = Qt.ItemDataRole.TextAlignmentRole
FONT = Qt.ItemDataRole.FontRole
RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
CENTER = Qt.AlignmentFlag.AlignCenter
HORIZONTAL = Qt.Orientation.Horizontal


def number(n):
    return f"{n:,}".replace(",", "\u202f")


def mono(size=10):
    return QFont("Consolas", size)


def identify(widget, name, title=""):
    widget.setObjectName(name)
    if hasattr(widget, "setAccessibleIdentifier"):
        widget.setAccessibleIdentifier(name)
    if title:
        widget.setAccessibleName(title)
    return widget


def row(parent=None, gap=4, margin=0):
    box = QHBoxLayout(parent)
    box.setSpacing(gap)
    box.setContentsMargins(margin, margin, margin, margin)
    return box


def column(parent=None, gap=4, margin=0):
    box = QVBoxLayout(parent)
    box.setSpacing(gap)
    box.setContentsMargins(margin, margin, margin, margin)
    return box


def panel(role="panel"):
    frame = QFrame()
    frame.setProperty("surface", role)
    return frame


def label(text="", kind="", selectable=False, wrap=False):
    view = QLabel()
    view.setTextFormat(Qt.TextFormat.PlainText)
    view.setText(str(text))
    view.setProperty("kind", kind)
    if selectable:
        view.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
    view.setWordWrap(wrap)
    return view


def field(hint, name=""):
    editor = QLineEdit()
    editor.setClearButtonEnabled(True)
    editor.setPlaceholderText(hint)
    return identify(editor, name, hint) if name else editor


class DropDown(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        icon("down").paint(painter, self.width() - 23, (self.height() - 16) // 2, 16, 16)
        painter.end()


def combo(items, name, title):
    editor = identify(DropDown(), name, title)
    editor.addItems(items)
    editor.setMaxVisibleItems(20)
    editor.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    return editor


# A shared 24-unit stroke grid keeps the sidebar legible at fractional display scales.
STROKES = {
    "graph": [
        [(8, 2), (16, 2), (16, 8), (8, 8), (8, 2)],
        [(12, 8), (12, 12)],
        [(5, 16), (5, 12), (19, 12), (19, 16)],
        [(2, 16), (8, 16), (8, 22), (2, 22), (2, 16)],
        [(16, 16), (22, 16), (22, 22), (16, 22), (16, 16)],
    ],
    "reload": [
        [(20, 11), (18, 6), (13, 3), (8, 4), (4, 8), (3, 13), (5, 18), (11, 21), (17, 20), (20, 16)],
        [(15, 10), (21, 11), (21, 5)],
    ],
    "search": [
        [(10, 3), (14, 4), (17, 8), (17, 12), (14, 16), (10, 17), (6, 16), (3, 12), (3, 8), (6, 4), (10, 3)],
        [(15, 15), (22, 22)],
    ],
    "go": [[(3, 5), (10, 5), (10, 15), (21, 15)], [(16, 10), (21, 15), (16, 20)]],
    "target": [
        [(12, 2), (12, 8)],
        [(12, 16), (12, 22)],
        [(2, 12), (8, 12)],
        [(16, 12), (22, 12)],
        [(12, 4), (18, 6), (20, 12), (18, 18), (12, 20), (6, 18), (4, 12), (6, 6), (12, 4)],
    ],
    "layout": [
        [(2, 3), (22, 3), (22, 21), (2, 21), (2, 3)],
        [(8, 3), (8, 21)],
        [(8, 15), (22, 15)],
        [(17, 3), (17, 15)],
    ],
    "theme": [
        [(12, 2), (17, 4), (21, 8), (22, 12), (20, 18), (14, 22), (8, 21), (3, 16), (2, 11), (5, 5), (12, 2)],
        [(12, 2), (12, 22)],
        [(15, 5), (15, 19)],
        [(18, 7), (18, 17)],
    ],
    "log": [[(4, 6), (9, 11), (4, 16)], [(11, 17), (20, 17)]],
    "flag": [[(5, 22), (5, 3), (19, 3), (16, 8), (19, 13), (5, 13)]],
    "open": [
        [(3, 16), (3, 5), (9, 5), (12, 8), (20, 8), (20, 10)],
        [(3, 19), (6, 11), (22, 11), (19, 19), (3, 19)],
    ],
    "home": [
        [(3, 10), (12, 3), (21, 10)],
        [(5, 9), (5, 21), (10, 21), (10, 14), (14, 14), (14, 21), (19, 21), (19, 9)],
    ],
    "overview": [
        [(3, 3), (10, 3), (10, 12), (3, 12), (3, 3)],
        [(14, 3), (21, 3), (21, 8), (14, 8), (14, 3)],
        [(3, 16), (10, 16), (10, 21), (3, 21), (3, 16)],
        [(14, 12), (21, 12), (21, 21), (14, 21), (14, 12)],
    ],
    "hex": [[(9, 3), (6, 21)], [(18, 3), (15, 21)], [(3, 9), (21, 9)], [(2, 15), (20, 15)]],
    "code": [[(7, 6), (2, 12), (7, 18)], [(17, 6), (22, 12), (17, 18)], [(14, 3), (10, 21)]],
    "strings": [[(4, 6), (4, 4), (20, 4), (20, 6)], [(12, 4), (12, 20)], [(8, 20), (16, 20)]],
    "symbols": [
        [(9, 4), (6, 4), (6, 10), (3, 12), (6, 14), (6, 20), (9, 20)],
        [(15, 4), (18, 4), (18, 10), (21, 12), (18, 14), (18, 20), (15, 20)],
    ],
    "diff": [[(3, 7), (20, 7), (16, 3)], [(21, 17), (4, 17), (8, 21)]],
    "notes": [[(6, 3), (18, 3), (18, 21), (12, 17), (6, 21), (6, 3)]],
    "catalog": [
        [(3, 5), (8, 4), (12, 6), (16, 4), (21, 5), (21, 20), (16, 19), (12, 21), (8, 19), (3, 20), (3, 5)],
        [(12, 6), (12, 21)],
    ],
    "modules": [
        [(3, 7), (12, 2), (21, 7), (12, 12), (3, 7)],
        [(3, 12), (12, 17), (21, 12)],
        [(3, 17), (12, 22), (21, 17)],
    ],
    "settings": [
        [(3, 6), (8, 6)],
        [(12, 6), (21, 6)],
        [(8, 4), (12, 4), (12, 8), (8, 8), (8, 4)],
        [(3, 17), (13, 17)],
        [(17, 17), (21, 17)],
        [(13, 15), (17, 15), (17, 19), (13, 19), (13, 15)],
    ],
    "archive": [
        [(3, 4), (21, 4), (21, 9), (3, 9), (3, 4)],
        [(5, 9), (5, 20), (19, 20), (19, 9)],
        [(10, 13), (14, 13)],
    ],
    "save": [[(12, 3), (12, 15)], [(7, 10), (12, 15), (17, 10)], [(4, 15), (4, 20), (20, 20), (20, 15)]],
    "copy": [[(8, 8), (21, 8), (21, 21), (8, 21), (8, 8)], [(4, 16), (3, 16), (3, 3), (16, 3), (16, 4)]],
    "play": [[(7, 4), (20, 12), (7, 20), (7, 4)]],
    "close": [[(6, 6), (18, 18)], [(6, 18), (18, 6)]],
    "back": [[(19, 12), (5, 12)], [(11, 6), (5, 12), (11, 18)]],
    "next": [[(5, 12), (19, 12)], [(13, 6), (19, 12), (13, 18)]],
    "external": [
        [(12, 4), (20, 4), (20, 12)],
        [(20, 4), (10, 14)],
        [(7, 5), (4, 5), (4, 20), (19, 20), (19, 17)],
    ],
    "file": [
        [(5, 3), (14, 3), (19, 8), (19, 21), (5, 21), (5, 3)],
        [(13, 3), (13, 9), (19, 9)],
        [(9, 13), (15, 13)],
        [(9, 17), (13, 17)],
    ],
    "add": [[(4, 12), (20, 12)], [(12, 4), (12, 20)]],
    "down": [[(6, 9), (12, 15), (18, 9)]],
    "star": [
        [(12, 2), (15, 9), (22, 9), (17, 14), (18, 21), (12, 17), (6, 21), (7, 14), (2, 9), (9, 9), (12, 2)]
    ],
}


@lru_cache(maxsize=128)
def _pix_icon(name, color):
    image = QPixmap(72, 72)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(3, 3)
    pen = QPen(QColor(color), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    for points in STROKES[name]:
        path = QPainterPath(QPointF(*points[0]))
        for point in points[1:]:
            path.lineTo(QPointF(*point))
        painter.drawPath(path)
    painter.end()
    return QIcon(image)


def icon(name, color=DIM):
    return _pix_icon(name, tint(color))


def button(text, callback=None, glyph="", style="", tip="", name=""):
    control = QPushButton(text)
    if glyph:
        control.setProperty("glyph", glyph)
        control.setIcon(icon(glyph, BLUE if style in ("primary", "tinted") else DIM))
        control.setIconSize(QSize(16, 16))
    control.setProperty("look", style)
    control.setCursor(Qt.CursorShape.PointingHandCursor)
    control.setAutoDefault(False)
    if name:
        identify(control, name)
    if tip:
        control.setToolTip(tip)
    if not text:
        control.setAccessibleName(tip)
        control.setFixedWidth(26)
    if callback is not None:
        control.clicked.connect(callback)
    return control


class Rows(QAbstractTableModel):
    """Keep raw values for numeric sorting and format only the cells Qt requests."""

    def __init__(self, parent, headers, formats, colors, monospaced):
        super().__init__(parent)
        self.headers = headers
        self.formats = formats or {}
        self.colors = colors or {}
        self.monospaced = set(monospaced)
        self.fixed_font = mono()
        self.rows = []
        self.order = []
        self.query = ""
        self.extra_search_text = None
        self.sort_col = -1
        self.reverse = False

    def set_rows(self, rows):
        self.rows = rows
        self.refresh()

    def refresh(self):
        self.beginResetModel()
        tokens = self.query.casefold().split()
        if tokens:
            self.order = []
            for index, values in enumerate(self.rows):
                line = " ".join(self.text(values, col) for col in range(len(self.headers))).casefold()
                if self.extra_search_text is not None:
                    line += " " + self.extra_search_text(values).casefold()
                if all(t in line for t in tokens):
                    self.order.append(index)
        else:
            self.order = list(range(len(self.rows)))
        self.sort_rows(self.order)
        self.endResetModel()

    def sort_rows(self, indices):
        if self.sort_col >= 0:

            def key(idx):
                value = self.rows[idx][self.sort_col]
                return value.casefold() if isinstance(value, str) else value

            indices.sort(key=key, reverse=self.reverse)

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self.sort_col = column
        self.reverse = order == Qt.SortOrder.DescendingOrder
        # Start in source order so ties and clearing the sort restore the original order.
        reordered = sorted(self.order)
        self.sort_rows(reordered)
        if reordered == self.order:
            return
        self.layoutAboutToBeChanged.emit()
        before = self.persistentIndexList()
        original = self.order
        self.order = reordered
        if before:
            positions = {source: row for row, source in enumerate(reordered)}
            after = [self.index(positions[original[idx.row()]], idx.column()) for idx in before]
            self.changePersistentIndexList(before, after)
        self.layoutChanged.emit()

    def rowCount(self, parent=None):
        return 0 if parent and parent.isValid() else len(self.order)

    def columnCount(self, parent=None):
        return 0 if parent and parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=DISPLAY):
        if orientation == HORIZONTAL and role == DISPLAY and section < len(self.headers):
            return self.headers[section]
        return None

    def raw(self, row):
        if 0 <= row < len(self.order):
            return self.rows[self.order[row]]
        return None

    def text(self, values, col):
        return self.formats.get(col, str)(values[col])

    def data(self, index, role=DISPLAY):
        if not index.isValid():
            return None
        col = index.column()
        if role in (DISPLAY, TOOLTIP):
            values = self.raw(index.row())
            if values is not None:
                text = self.text(values, col)
                return text if role == DISPLAY else "<span>" + escape(text[:1024]) + "</span>"
        if role == FOREGROUND:
            return paint(self.colors[col]) if col in self.colors else None
        if role == FONT and col in self.monospaced:
            return self.fixed_font
        return None


class Table(QTableView):
    picked = Signal(object)
    selected = Signal(object)
    saveRequested = Signal(object)

    def __init__(self, name, headers, widths, formats=None, colors=None, monospaced=(), sortable=True):
        super().__init__()
        identify(self, name, " · ".join(headers))
        self.grid = Rows(self, headers, formats, colors, monospaced)
        self.setModel(self.grid)
        self.setShowGrid(False)
        self.verticalHeader().hide()
        self.verticalHeader().setMinimumSectionSize(17)
        self.verticalHeader().setDefaultSectionSize(20)
        self.setWordWrap(False)
        self.setAlternatingRowColors(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.horizontalHeader()
        header.setDefaultAlignment(LEFT)
        header.setMinimumSectionSize(36)
        header.setSectionsMovable(True)
        if sortable:
            header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
            header.setSortIndicatorClearable(True)
            self.setSortingEnabled(True)
        for i, width in enumerate(widths):
            if width:
                self.setColumnWidth(i, width)
            else:
                header.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
        self.activated.connect(lambda index: self.picked.emit(self.grid.raw(index.row())))
        self.selectionModel().currentRowChanged.connect(self.current_changed)
        self.extra_actions = []

    def current_changed(self, index, prior):
        if index.isValid():
            self.selected.emit(self.grid.raw(index.row()))

    def current(self):
        return self.grid.raw(self.currentIndex().row())

    def set_rows(self, rows):
        self.grid.set_rows(rows)
        self.scrollToTop()

    def filter(self, value):
        self.grid.query = value.strip()
        self.grid.refresh()

    def copy(self):
        indices = sorted(index.row() for index in self.selectionModel().selectedRows())
        lines = [
            "\t".join(self.grid.text(self.grid.raw(idx), col) for col in range(self.grid.columnCount()))
            for idx in indices
        ]
        if lines:
            QApplication.clipboard().setText("\n".join(lines))

    def csv_bytes(self):
        # Export the typed filter even when the user saves before the debounce fires.
        listing = self.parentWidget()
        if isinstance(listing, FilterTable) and listing.timer.isActive():
            listing.apply_filter()
        records = (dict(enumerate(self.grid.rows[idx])) for idx in self.grid.order)
        return csv_bytes(records, enumerate(self.grid.headers))

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy()
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        index = self.indexAt(event.pos())
        if not index.isValid():
            index = self.currentIndex()
        if not index.isValid():
            return
        value = self.grid.raw(index.row())
        menu = QMenu(self)
        for title, action in self.extra_actions:
            def invoke(checked=False, fn=action):
                fn(value)

            menu.addAction(title, invoke)
        if self.extra_actions:
            menu.addSeparator()
        menu.addAction("Копировать ячейку", lambda: QApplication.clipboard().setText(index.data()))
        menu.addAction("Копировать строки\tCtrl+C", self.copy)
        if self.receivers("2saveRequested(PyObject)"):
            menu.addAction("Сохранить таблицу в CSV…", lambda: self.saveRequested.emit(self))
        menu.exec(event.globalPos())


class FilterTable(QWidget):
    def __init__(self, table, hint, actions=()):
        super().__init__()
        self.table = table
        self.search = field(hint, table.objectName() + "Search")
        self.count = label("", "muted")
        self.top = row()
        self.top.addWidget(self.search, 1)
        self.top.addWidget(self.count)
        for action in actions:
            self.top.addWidget(action)
        layout = column(self)
        layout.addLayout(self.top)
        layout.addWidget(table, 1)
        self.timer = QTimer(self, singleShot=True, interval=150)
        self.search.textChanged.connect(lambda: self.timer.start())
        self.timer.timeout.connect(self.apply_filter)
        self.search.returnPressed.connect(self.first)
        self.table.grid.modelReset.connect(self.refresh_count)

    def first(self):
        self.apply_filter()
        if self.table.grid.order:
            self.table.setFocus()
            self.table.selectRow(0)

    def apply_filter(self):
        self.timer.stop()
        self.table.filter(self.search.text())

    def refresh_count(self):
        shown, total = len(self.table.grid.order), len(self.table.grid.rows)
        if not shown and total and self.table.grid.query:
            self.count.setText("Нет совпадений")
            return
        self.count.setText(number(shown) if shown == total else f"{number(shown)} из {number(total)}")

    def set_rows(self, rows):
        self.search.clear()
        self.timer.stop()
        self.table.grid.query = ""
        self.table.set_rows(rows)


class EntropyGraph(QWidget):
    jumped = Signal(object)

    def __init__(self):
        super().__init__()
        self.heat = []
        self.step = self.total = 0
        self.hover = -1
        self.setMinimumHeight(64)
        self.setMaximumHeight(130)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        identify(self, "entropyGraph", "Энтропия по смещениям файла")

    def set_report(self, report):
        self.heat = report["heat"]
        self.step = report["step"]
        self.total = report["size"]
        self.hover = -1
        self.update()

    def position(self, event):
        return min(
            len(self.heat) - 1, max(0, int(event.position().x() * len(self.heat) / max(self.width(), 1)))
        )

    def mouseMoveEvent(self, event):
        if not self.heat:
            return
        self.hover = self.position(event)
        start = self.hover * self.step
        end = min(self.total, start + self.step) - 1
        text = f"{address(start)} – {address(end)}\n{self.heat[self.hover]:.3f} бит/байт · Нажмите для перехода к байтам"
        QToolTip.showText(event.globalPosition().toPoint(), text, self)
        self.update()

    def leaveEvent(self, event):
        self.hover = -1
        self.update()

    def mousePressEvent(self, event):
        if self.heat and event.button() == Qt.MouseButton.LeftButton:
            self.jumped.emit(self.position(event) * self.step)

    def paintEvent(self, event):
        painter = QPainter(self)
        w, h = self.width(), self.height() - 4
        painter.setPen(paint("line"))
        for i in range(5):
            y = round(2 + h * i / 4)
            painter.drawLine(0, y, w, y)
        if not self.heat:
            painter.end()
            return
        gradient = QLinearGradient(0, 0, 0, h)
        gradient.setColorAt(0.0, paint("blue"))
        gradient.setColorAt(0.6, paint("sectionCode"))
        gradient.setColorAt(1.0, paint("sectionRead"))
        painter.setPen(Qt.PenStyle.NoPen)
        width = w / len(self.heat)
        for idx, value in enumerate(self.heat):
            height = max(1, h * value / 8)
            rect = QRectF(idx * width, 2 + h - height, max(1.0, width - 1), height)
            painter.fillRect(rect, paint("marker") if idx == self.hover else gradient)
        painter.end()
