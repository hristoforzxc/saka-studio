"""Instruction view, annotations, per-document block cache and navigation."""

from bisect import bisect_left, bisect_right
from collections import OrderedDict

from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QSizePolicy,
    QStackedWidget,
    QWidget,
)

from analysis import ARCHITECTURES, address, to_va
from flow import Flow
from inspector import parse_number
from listing import ListingTable
from widgets import button, column, combo, field, icon, label, mono, number, row


class CodePage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.indices = {}
        self.positions = []
        self.refs = []
        self.cache = OrderedDict()
        self.raw_rows = []
        self.active_config = None
        self.graph_mode = False
        self.updating = False
        self.offset = self.end = 0
        self.arch = combo(ARCHITECTURES, "codeArch", "Архитектура")
        self.arch.setFixedWidth(105)
        self.order = combo(["LE", "BE"], "codeOrder", "Порядок байтов процессора")
        self.order.setFixedWidth(57)
        self.base = field("0x0", "codeBase")
        self.base.setToolTip("База для данных вне отображённых секций")
        self.base.setFont(mono())
        self.base.setMinimumWidth(48)
        self.base.setMaximumWidth(149)
        self.base.returnPressed.connect(self.decode)
        self.base_label = label("База", "muted")
        self.run_button = button(
            "", self.decode, "reload", "flat", "Разобрать заново с текущей позиции", "runCode"
        )
        self.entry = button("", self.to_entry, "flag", "flat", "Перейти к точке входа", "entryCode")
        self.next = button("", self.next_page, "next", "flat", "Следующий фрагмент листинга", "nextCode")
        self.prev = button("", self.previous_page, "back", "flat", "Предыдущий фрагмент листинга", "prevCode")
        self.toggle = button(
            "Граф", self.toggle_graph, "graph", "flat", "Листинг или граф · Пробел", "showGraph"
        )
        self.toggle.setCheckable(True)
        self.graph = Flow()
        self.fit = button("Вписать", self.graph.fit, style="flat", tip="Весь граф · 0", name="fitGraph")
        self.fit.hide()
        self.link = button(
            "Ссылки", self.references, "go", "flat", "Входящие и исходящие ссылки · X", "showRefs"
        )
        self.info = label("", "muted", selectable=True)
        self.info.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.table = ListingTable(self)
        self.table.picked.connect(self.follow)
        self.table.selected.connect(self.row_selected)
        self.table.extra_actions = [
            ("Перейти по ссылке или к байтам\tEnter", self.follow),
            ("Показать байты\tH", lambda r: self.host.navigate(r[0], "hex", len(bytes.fromhex(r[2])))),
            ("Ссылки в этом фрагменте\tX", lambda r: self.references(r)),
            ("Граф переходов\tПробел", lambda r: self.toggle_graph()),
            ("Задать имя\tN", lambda r: self.host.navigator.rename(r[0])),
            ("Комментарий или закладка\t;", lambda r: self.host.bookmark_at(r[0])),
            ("Копировать адрес", lambda r: QApplication.clipboard().setText(address(r[1]))),
            (
                "Копировать инструкцию",
                lambda r: QApplication.clipboard().setText((r[3] + " " + r[4]).strip()),
            ),
        ]
        self.graph.chosen.connect(self.graph_pick)
        self.graph.opened.connect(self.open_linear)
        self.graph.linear.connect(self.toggle_graph)
        self.graph.refs.connect(self.references)
        self.graph.follow.connect(self.follow)
        self.deck = QStackedWidget()
        self.deck.addWidget(self.table)
        self.deck.addWidget(self.graph)
        self.controls = QWidget()
        tools = row(self.controls, 1)
        tools.setContentsMargins(3, 2, 3, 2)
        for w in (self.arch, self.order, self.base_label, self.base, self.run_button):
            tools.addWidget(w)
        tools.addStretch()
        for w in (self.entry, self.link, self.fit, self.toggle):
            tools.addWidget(w)
        footer = row(gap=2)
        footer.setContentsMargins(5, 0, 2, 0)
        footer.addWidget(self.info, 1)
        footer.addWidget(self.prev)
        footer.addWidget(self.next)
        layout = column(self, 0)
        layout.addWidget(self.controls)
        self.find_bar = QWidget()
        controls = row(self.find_bar, 3, 3)
        self.find_query = field(
            "Поиск во фрагменте по инструкции, операнду, адресу или комментарию", "findInstruction"
        )
        self.find_query.setMaxLength(512)
        self.find_query.setMinimumWidth(50)
        self.find_count = label("", "muted")
        self.matches = []
        self.find_query.textChanged.connect(self.refresh_matches)
        self.find_query.returnPressed.connect(self.find_instruction)
        controls.addWidget(self.find_query, 1)
        controls.addWidget(self.find_count)
        controls.addWidget(
            button("", lambda: self.find_instruction(True), "back", "flat", "Ранее · Shift+F3")
        )
        controls.addWidget(button("", lambda: self.find_instruction(False), "next", "flat", "Далее · F3"))
        controls.addWidget(button("", self.close_search, "close", "flat", "Закрыть · Esc"))
        self.find_bar.hide()
        layout.addWidget(self.find_bar)
        layout.addWidget(self.deck, 1)
        layout.addLayout(footer)
        self.arch.activated.connect(lambda: self.decode())
        self.order.activated.connect(lambda: self.decode())

    def open_search(self):
        self.find_bar.show()
        self.find_query.setFocus()
        self.find_query.selectAll()
        self.refresh_matches()

    def focus_current(self) -> None:
        current = self.deck.currentWidget()
        if current is not None:
            current.setFocus()

    def close_search(self):
        self.find_bar.hide()
        self.table.hits.clear()
        self.table.viewport().update()
        self.focus_current()

    def refresh_matches(self):
        self.matches = []
        self.table.hits.clear()
        parts = self.find_query.text().casefold().split()
        if parts and not self.find_bar.isHidden():
            for i, r in enumerate(self.table.grid.rows):
                text = f"0x{r[0]:x} 0x{r[1]:x} {r[2]} {r[3]} {r[4]} {r[5]}".casefold()
                if all(term in text for term in parts):
                    self.matches.append(i)
                    self.table.hits.add(i)
        self.find_count.setText(f"Найдено {number(len(self.matches))}" if parts else "")
        self.table.viewport().update()

    def find_instruction(self, reverse=False):
        if self.find_bar.isHidden() or not self.find_query.text().strip():
            self.open_search()
        if not self.matches:
            return
        current = self.table.currentIndex().row()
        n = len(self.matches)
        k = (bisect_left(self.matches, current) - 1 if reverse else bisect_right(self.matches, current)) % n
        dest = self.table.grid.rows[self.matches[k]][0]
        if self.host.position != dest:
            self.host.remember()
            self.host.back.setEnabled(True)
            self.host.forward.setEnabled(False)
        self.select_at(dest)
        if self.graph_mode:
            self.graph.select(dest, True)
        self.find_count.setText(f"{number(k + 1)} из {number(n)}")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        w = self.width()
        self.link.setText("Ссылки" if w >= 575 else "")
        self.toggle.setText(("Листинг" if self.graph_mode else "Граф") if w >= 515 else "")
        self.base_label.setVisible(w >= 455)
        self.entry.setVisible(w >= 430)
        self.base.setVisible(w >= 395)
        self.fit.setVisible(self.graph_mode and w >= 560)

    def load(self, report):
        self.find_bar.hide()
        self.find_query.clear()
        self.table.hits.clear()
        self.matches = []
        self.arch.setCurrentText(report["arch"] if report.get("arch") in ARCHITECTURES else "x86-64")
        self.order.setCurrentIndex(int(report.get("endian") == "BIG"))
        self.base.clear()
        self.offset = max(0, report.get("start", -1))
        self.end = 0
        self.entry.setEnabled(report.get("start", -1) >= 0)
        self.next.setEnabled(False)
        self.prev.setEnabled(False)
        self.table.set_rows([])
        self.table.arcs = []
        self.table.labels = {}
        self.active_config = None
        self.cache.clear()
        self.indices = {}
        self.raw_rows = []
        self.positions = []
        self.refs = []
        self.symbols = {
            v: (g + "!" if g else "") + n for k, g, n, v, _ in report.get("symbols", []) if v >= 0
        }
        self.strings = {p: s[:110] for p, _, _, s in report.get("strings", [])}
        self.info.clear()
        self.graph.reset()
        self.set_graph(False)
        self.link.setEnabled(False)
        self.toggle.setEnabled(False)

    def decode(self):
        self.open_at(self.host.position, force=True)

    def to_entry(self):
        pos = self.host.report.get("start", -1)
        if pos >= 0:
            self.host.navigate(pos, "code")

    def next_page(self):
        if 0 < self.end < self.host.report.get("size", 0):
            self.host.navigate(self.end, "code")

    def previous_page(self):
        if not self.offset:
            return
        # Prefer an already decoded boundary to guessing an instruction length.
        candidates = [key[1] for key in self.cache if key[0] == self.active_config and key[1] < self.offset]
        known = self.host.navigator.starts
        index = bisect_right(known, self.offset - 1) - 1
        if index >= 0:
            candidates.append(known[index])
        pos = max(candidates) if candidates else max(0, self.offset - 1024)
        self.host.navigate(pos, "code")

    def open_at(self, pos, force=False):
        if not 0 <= pos < self.host.report.get("size", 0):
            return
        try:
            base = parse_number(self.base.text() or "0")
            if not 0 <= base < 2**64:
                raise ValueError
        except ValueError:
            self.host.alert("База должна быть целым числом от 0 до 0xFFFFFFFFFFFFFFFF.")
            return
        cfg = self.arch.currentText(), bool(self.order.currentIndex()), base
        if self.host.activity.text() == "Дизассемблирование":
            self.host.job.stop(quiet=True)
            self.show_info()
        if not force and cfg == self.active_config and pos in self.indices:
            self.select_at(pos, focus=True)
            return
        if not force:
            for key, rows in reversed(self.cache.items()):
                if (
                    key[0] == cfg
                    and rows
                    and rows[0][0] <= pos <= rows[-1][0]
                    and any(r[0] == pos for r in rows)
                ):
                    self.loaded(rows, pos, cfg, key[1])
                    return
        self.info.setText("Чтение инструкций…")
        self.host.run(
            "disassemble",
            "Дизассемблирование",
            lambda rows: self.loaded(rows, pos, cfg, pos),
            offset=pos,
            arch=cfg[0],
            big_endian=cfg[1],
            raw_base=base,
            maps=self.host.report["maps"],
        )

    def loaded(self, rows, pos, cfg, start):
        self.active_config = cfg
        self.offset = start
        self.prev.setEnabled(start > 0)
        self.raw_rows = rows
        self.positions = [r[0] for r in rows]
        self.indices = {p: i for i, p in enumerate(self.positions)}
        if rows:
            self.cache[cfg, start] = rows
            self.cache.move_to_end((cfg, start))
            if len(self.cache) > 6:
                self.cache.popitem(last=False)
            self.end = rows[-1][0] + len(bytes.fromhex(rows[-1][2]))
        else:
            self.end = 0
            self.set_graph(False)
        self.next.setEnabled(0 < self.end < self.host.report["size"])
        self.toggle.setEnabled(bool(rows))
        self.link.setEnabled(bool(rows))
        self.refresh_annotations(pos)
        if self.host.current == "code":
            self.select_at(pos, focus=True)
        if not rows:
            self.host.status("Недостаточно байтов для инструкции. Выберите другое смещение или режим.")

    def refresh_annotations(self, pos=None):
        if pos is None:
            pos = self.host.position
        names = self.host.navigator.names
        aliases = self.host.navigator.aliases
        table = self.table
        table.notes = dict(self.host.notes_data)
        table.labels = {}
        incoming = {r[8] for r in self.raw_rows if r[9] == "code" and r[8] in self.indices}
        self.refs = []
        arcs = []
        visible = []
        for i, source in enumerate(self.raw_rows):
            r = list(source)
            here, va, _raw, mn, op, _, kind, target, dest, ref = r
            hints = []
            if here in names:
                table.labels[i] = names[here]
                hints.append(names[here] + ":")
            elif here in incoming:
                table.labels[i] = f"loc_{va:X}"
                hints.append(f"loc_{va:X}:")
            name = aliases.get(str(dest)) or self.symbols.get(target) or names.get(dest)
            if name:
                hints.append(name)
            elif ref == "data" and dest in self.strings:
                hints.append("“" + self.strings[dest] + "”")
            elif ref == "code" and dest >= 0:
                hints.append(("sub_" if kind == "call" else "loc_") + f"{target:X}")
            elif ref == "data" and target >= 0:
                hints.append(address(target))
            if kind in ("branch", "jump") and ref == "code" and dest in self.indices:
                arcs.append((i, self.indices[dest]))
            if here in table.notes:
                hints.insert(0, table.notes[here].replace("\n", "  "))
            r[5] = "  ·  ".join(hints)
            if ref and target >= 0:
                typ = {"call": "Вызов", "jump": "Переход", "branch": "Условие"}.get(kind, "Данные")
                self.refs.append(
                    (
                        va,
                        target,
                        typ,
                        (mn + " " + op).strip(),
                        r[5],
                        here,
                        dest,
                        "code" if ref == "code" else "hex",
                    )
                )
            visible.append(r)
        lanes = [-1] * 6
        table.arcs = []
        for a, b in sorted(arcs, key=lambda x: min(x)):
            lane = next(
                (j for j, x in enumerate(lanes) if x < min(a, b)),
                min(range(len(lanes)), key=lanes.__getitem__),
            )
            lanes[lane] = max(a, b)
            table.arcs.append((a, b, lane))
        table.digits = max(8, max((len(f"{r[1]:X}") for r in visible), default=8))
        table.grid.headers[1] = (
            "Адрес VA"
            if self.host.report.get("maps") and to_va(self.host.report, self.offset) >= 0
            else "Адрес"
        )
        self.updating = True
        try:
            table.set_rows(visible)
        finally:
            self.updating = False
        table.tune(force=True)
        self.refresh_matches()
        self.graph.reset()
        self.show_info()
        if visible and not self.select_at(pos, notify=False) and self.graph_mode:
            self.set_graph(False)
        if hasattr(self.host, "outputs"):
            self.host.outputs.refs.set_rows(self.refs)
            self.host.outputs.setTabText(1, "Ссылки · " + number(len(self.refs)))
            self.host.outputs.setTabToolTip(1, "Прямые ссылки в загруженном фрагменте листинга")

    def row_at(self, pos):
        i = bisect_right(self.positions, pos) - 1
        if i >= 0:
            r = self.table.grid.rows[i]
            if pos < r[0] + len(bytes.fromhex(r[2])):
                return r
        return None

    def show_info(self):
        if self.positions:
            text = f"{address(self.offset)} – {address(self.end - 1)}   ·   {number(len(self.positions))} инстр.   ·   {number(len(self.refs))} ссылок"
        else:
            text = "В этом месте нет целой инструкции. Выберите другой адрес или режим."
        self.info.setText(text)
        self.info.setToolTip(text)

    def select_at(self, pos, focus=False, notify=True):
        r = self.row_at(pos)
        if r is None:
            self.table.clearSelection()
            return False
        idx = self.indices[r[0]]
        self.updating = True
        try:
            self.table.selectRow(idx)
            self.table.scrollTo(self.table.grid.index(idx, 1), QAbstractItemView.ScrollHint.EnsureVisible)
            self.table.viewport().update()
            if self.graph_mode and not self.graph.select(r[0], focus):
                self.rebuild_graph(idx)
        finally:
            self.updating = False
        if notify:
            self.host.cursor_at(pos, length=len(bytes.fromhex(r[2])) if pos == r[0] else 1)
        if focus:
            self.focus_current()
        return True

    def row_selected(self, row):
        if self.updating or not row or self.host.current != "code":
            return
        self.host.cursor_at(row[0], length=len(bytes.fromhex(row[2])))
        self.table.viewport().update()

    def graph_pick(self, pos):
        self.select_at(pos)

    def open_linear(self, pos):
        self.set_graph(False)
        self.select_at(pos, focus=True)

    def set_graph(self, on):
        self.graph_mode = bool(on)
        self.toggle.setChecked(on)
        self.deck.setCurrentIndex(int(on))
        self.toggle.setText(("Листинг" if on else "Граф") if self.width() >= 515 else "")
        self.toggle.setProperty("glyph", "code" if on else "graph")
        self.toggle.setIcon(icon("code" if on else "graph"))
        self.fit.setVisible(on and self.width() >= 560)
        if not on:
            self.show_info()

    def toggle_graph(self):
        if not self.raw_rows:
            self.toggle.setChecked(False)
            return
        self.set_graph(not self.graph_mode)
        if self.graph_mode:
            self.rebuild_graph(max(0, self.table.currentIndex().row()))
        self.focus_current()

    def rebuild_graph(self, idx):
        rows = self.table.grid.rows
        if not 0 <= idx < len(rows):
            return
        fn = self.host.navigator.current_function(rows[idx][0])
        limits = (fn[2], fn[2] + fn[3]) if fn and fn[3] else None
        caption = self.graph.build(rows, idx, limits, self.host.navigator.names)
        self.info.setText(caption + "   ·   Ctrl + колесо · масштаб")
        self.info.setToolTip(
            caption
            + "\nПрямые переходы в пределах 120 инструкций. Зелёный — переход по условию, красный — продолжение, синий — безусловный переход."
        )

    def follow(self, row=None):
        r = row or self.table.current()
        if not r:
            return
        if r[8] >= 0:
            self.host.navigate(r[8], "code" if r[9] == "code" else "hex")
        elif r[9]:
            self.host.status("У цели нет отображения в файле. " + address(r[7]))
        else:
            self.host.navigate(r[0], "hex", len(bytes.fromhex(r[2])))

    def references(self, row=None):
        r = row if isinstance(row, (tuple, list)) else self.table.current()
        if not r:
            return
        selected = [v for v in self.refs if v[5] == r[0] or v[6] == r[0]]
        caption = (
            f"Входящие и исходящие ссылки для {address(r[1])} в этом фрагменте · {number(len(selected))}"
        )
        if self.host.outputs.currentIndex() == 1 and self.host.outputs.tabToolTip(1) == caption:
            self.host.outputs.show_refs(self.refs, "Прямые ссылки в загруженном фрагменте листинга")
        else:
            self.host.outputs.show_refs(selected, caption)

    def rename(self):
        if self.host.path:
            self.host.navigator.rename(self.host.position)

    def show_hex(self):
        r = self.table.current()
        if r:
            self.host.navigate(r[0], "hex", len(bytes.fromhex(r[2])))
