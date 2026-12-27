"""A bounded basic-block view over decoded bytes, with direct edges only."""

import itertools
from collections import defaultdict
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QFontMetrics, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QGraphicsView, QMenu

from colors import paint
from widgets import identify, mono


def block_map(rows, selected, bounds=None, limit=120):
    """Return basic blocks for the selected subrange and local, explicit links.
    A call falls through to the following instruction. An unresolved jump has no
    fall-through edge. A row is always assigned to exactly one displayed block.
    """
    if not rows:
        return [], [], False
    selected = max(0, min(len(rows) - 1, selected))
    first, last = 0, len(rows)
    if bounds:
        low, high = bounds
        first = next((i for i, r in enumerate(rows) if r[0] >= low), selected)
        last = next((i for i, r in enumerate(rows) if r[0] >= high), len(rows))
    else:
        # Raw inputs have no authoritative function extent. Stop at nearby returns.
        first = next(
            (i + 1 for i in range(selected - 1, max(-1, selected - 64), -1) if rows[i][6] == "return"),
            max(0, selected - 16),
        )
        last = next(
            (i + 1 for i in range(selected, min(len(rows), selected + limit)) if rows[i][6] == "return"),
            len(rows),
        )
    cut = (
        last - first > limit
        or not bounds
        or rows[0][0] > bounds[0]
        or (rows[-1][0] + len(bytes.fromhex(rows[-1][2])) < bounds[1])
    )
    first = max(first, selected - limit // 3) if selected - first >= limit else first
    last = min(last, first + limit)
    rows = rows[first:last]
    if not rows:
        return [], [], True
    offsets = {r[0]: i for i, r in enumerate(rows)}
    leaders = {0}
    for i, r in enumerate(rows):
        if r[6] in ("branch", "jump", "return") and i + 1 < len(rows):
            leaders.add(i + 1)
        if r[6] in ("branch", "jump") and r[9] == "code" and r[8] in offsets:
            leaders.add(offsets[r[8]])
    breaks = sorted(leaders) + [len(rows)]
    blocks = [rows[a:b] for a, b in itertools.pairwise(breaks)]
    nodes = {block[0][0]: i for i, block in enumerate(blocks)}
    edges = []
    for i, block in enumerate(blocks):
        last_row = block[-1]
        if last_row[6] in ("branch", "jump") and last_row[9] == "code" and last_row[8] in nodes:
            edges.append((i, nodes[last_row[8]], "accent" if last_row[6] == "branch" else "blue"))
        if last_row[6] not in ("jump", "return") and i + 1 < len(blocks):
            edges.append((i, i + 1, "branch" if last_row[6] == "branch" else "guide"))
    return blocks, edges, cut


class Block(QGraphicsItem):
    def __init__(self, owner, lines, width):
        super().__init__()
        self.owner, self.lines, self.w = owner, lines, width
        self.h = 31 + owner.line * len(lines)
        self.setToolTip(
            "\n".join(f"{r[1]:X}  {r[3]} {r[4]}  {r[5]}".rstrip() for r in lines)[:4000].replace("<", "‹")
        )
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(2)

    def boundingRect(self):
        return QRectF(-2, -2, self.w + 4, self.h + 4)

    def at(self, y):
        idx = min(len(self.lines) - 1, max(0, int((y - 26) // self.owner.line)))
        return self.lines[idx]

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.owner.chosen.emit(self.at(e.pos().y())[0])
            e.accept()
        else:
            super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.owner.opened.emit(self.at(e.pos().y())[0])
        e.accept()

    def paint(self, p, option, widget=None):
        selected = any(self.owner.selected_offset == r[0] for r in self.lines)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(paint("codeBg"))
        p.drawRect(0, 0, self.w, self.h)
        p.fillRect(0, 0, self.w, 23, paint("selected" if selected else "header"))
        p.setPen(QPen(paint("hot" if selected else "border"), 1.5 if selected else 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(0, 0, self.w, self.h)
        p.setFont(self.owner.bold)
        p.setPen(paint("active"))
        start = self.lines[0]
        name = self.owner.names.get(start[0], f"loc_{start[1]:X}")
        p.drawText(8, 16, p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, self.w - 18))
        p.setFont(self.owner.font_code)
        fm = p.fontMetrics()
        for i, r in enumerate(self.lines):
            y = 26 + self.owner.line * i
            if r[0] == self.owner.selected_offset:
                p.fillRect(1, y, self.w - 2, self.owner.line, paint("selectedCode"))
                p.fillRect(1, y, 3, self.owner.line, paint("hot"))
            baseline = y + (self.owner.line - fm.height()) // 2 + fm.ascent()
            p.setPen(paint("dim"))
            p.drawText(8, baseline, f"{r[1] & 0xFFFF:04X}")
            p.setPen(
                paint(
                    {"jump": "branch", "return": "branch", "branch": "branch", "call": "symbol"}.get(
                        r[6], "mnemonic"
                    )
                )
            )
            p.drawText(53, baseline, r[3])
            x = 53 + max(63, fm.horizontalAdvance(r[3]) + 9)
            p.setPen(paint("register"))
            p.drawText(x, baseline, fm.elidedText(r[4], Qt.TextElideMode.ElideRight, self.w - x - 8))


class Flow(QGraphicsView):
    chosen = Signal(object)
    opened = Signal(object)
    linear = Signal()
    refs = Signal()
    follow = Signal()

    def __init__(self):
        super().__init__()
        identify(self, "flowGraph", "Граф прямых переходов, двойной щелчок открывает листинг")
        self.canvas = QGraphicsScene(self)
        self.setScene(self.canvas)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.font_code = mono(10)
        self.bold = mono(10)
        self.bold.setBold(True)
        self.line = max(18, QFontMetrics(self.font_code).height() + 2)
        self.nodes = {}
        self.selected_offset = -1
        self.names = {}
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def reset(self):
        self.nodes.clear()
        self.canvas.clear()
        self.resetTransform()
        self.selected_offset = -1

    def build(self, rows, index, bounds, names):
        self.reset()
        self.names = names
        self.setBackgroundBrush(paint("mutedBg"))
        blocks, edges, cut = block_map(rows, index, bounds)
        if not blocks:
            return "Нет инструкций"
        # Assign a rank in file order, ignoring backward edges for the layout.
        depth = [0] * len(blocks)
        incoming = defaultdict(list)
        for i, j, t in edges:
            if i < j:
                incoming[j].append(i)
        levels: defaultdict[int, list[int]] = defaultdict(list)
        for i in range(len(blocks)):
            if incoming[i]:
                depth[i] = max(depth[src] for src in incoming[i]) + 1
            elif i:
                depth[i] = max(depth[:i]) + 1
            if len(levels[depth[i]]) >= 3:
                depth[i] = max(levels) + 1
            levels[depth[i]].append(i)
        items = {}
        y = 0
        width = max(298, min(440, (max(620, self.viewport().width()) - 94) // 2))
        for rank, ids in sorted(levels.items()):
            h = 0
            for j, k in enumerate(ids):
                node = Block(self, blocks[k], width)
                x = (j - (len(ids) - 1) / 2) * (width + 52)
                self.canvas.addItem(node)
                node.setPos(x, y)
                items[k] = node
                for line, r in enumerate(blocks[k]):
                    self.nodes[r[0]] = (node, line)
                h = max(h, node.h)
            y += h + 54
        left = min(n.x() for n in items.values())
        right = max(n.x() + width for n in items.values())
        for a, b, role in edges:
            src, dst = items[a], items[b]
            x = src.x() + width * (0.36 if role == "branch" else 0.64 if role == "accent" else 0.50)
            y = src.y() + src.h
            end = dst.x() + width * (0.42 if role == "branch" else 0.58 if role == "accent" else 0.50)
            ty = dst.y()
            path = QPainterPath(QPointF(x, y))
            if depth[b] == depth[a] + 1:
                mid = ty - (32 if role == "branch" else 20)
                path.lineTo(x, mid)
                path.lineTo(end, mid)
            else:
                side = left - 14 - 7 * (a % 4) if b <= a else right + 14 + 7 * (a % 4)
                path.lineTo(x, y + 14)
                path.lineTo(side, y + 14)
                path.lineTo(side, ty - 13)
                path.lineTo(end, ty - 13)
            path.lineTo(end, ty - 5)
            pen = QPen(paint(role), 1.65)
            self.canvas.addPath(path, pen)
            arrow = QPolygonF([QPointF(end, ty - 1), QPointF(end - 4, ty - 8), QPointF(end + 4, ty - 8)])
            self.canvas.addPolygon(arrow, pen, QBrush(paint(role)))
        self.canvas.setSceneRect(self.canvas.itemsBoundingRect().adjusted(-45, -30, 45, 30))
        self.select(rows[index][0], center=True)
        return ("Фрагмент" if cut else "Функция") + f"   ·   Блоков {len(blocks)}   ·   Связей {len(edges)}"

    def select(self, pos, center=False):
        if pos not in self.nodes:
            return False
        old = self.nodes.get(self.selected_offset)
        self.selected_offset = pos
        node, i = self.nodes[pos]
        node.update()
        if old:
            old[0].update()
        if center:
            self.centerOn(node.x() + node.w / 2, node.y() + 26 + i * self.line)
        return True

    def zoom(self, delta):
        current = self.transform().m11()
        factor = max(0.12, min(3.0, current * delta)) / current
        self.scale(factor, factor)

    def fit(self):
        self.fitInView(self.canvas.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        if self.transform().m11() > 1.4:
            self.resetTransform()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.14 if event.angleDelta().y() > 0 else 1 / 1.14)
            event.accept()
        else:
            super().wheelEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self.nodes:
            positions = list(self.nodes)
            positions.sort()
            index = positions.index(self.selected_offset) if self.selected_offset in self.nodes else 0
            index = min(len(positions) - 1, max(0, index + (1 if key == Qt.Key.Key_Down else -1)))
            self.chosen.emit(positions[index])
            self.select(positions[index], True)
            return
        actions: dict[Qt.Key, Callable[[], object]] = {
            Qt.Key.Key_Space: self.linear.emit,
            Qt.Key.Key_X: self.refs.emit,
            Qt.Key.Key_0: self.fit,
            Qt.Key.Key_Equal: lambda: self.zoom(1.15),
            Qt.Key.Key_Plus: lambda: self.zoom(1.15),
            Qt.Key.Key_Minus: lambda: self.zoom(0.87),
            Qt.Key.Key_Return: self.follow.emit,
            Qt.Key.Key_Enter: self.follow.emit,
        }
        if key in actions:
            actions[key]()
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.addAction("Вписать весь граф\t0", self.fit)
        menu.addAction("Масштаб 100%", self.resetTransform)
        menu.addSeparator()
        menu.addAction("Показать в листинге\tПробел", self.linear.emit)
        menu.addAction("Перейти по ссылке\tEnter", self.follow.emit)
        menu.addAction("Связи выбранной инструкции\tX", self.refs.emit)
        menu.exec(event.globalPos())
