"""Keyboard-first, local navigation over the indices of the open file."""

import re

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QDialog

from analysis import ARCHITECTURES, address
from inspector import resolve_position
from widgets import Table, button, column, field, label, number, row


def matches(host, text, limit=300):
    """Return bounded display rows with checked offsets. No file data is executed."""
    report = host.report
    text = text.strip()
    native = report.get("arch") in ARCHITECTURES
    found = []
    numeric = re.fullmatch(r"(?i)(?:(va|rva|file)\s*:\s*)?(0x[0-9a-f]+|[0-9a-f]+h|[0-9]+)", text)
    if numeric:
        mode = (numeric[1] or "file").upper()
        try:
            pos = resolve_position(numeric[2], mode, report)
            found.append(("Адрес", text, pos, "hex" if mode == "FILE" or not native else "code", 1))
        except ValueError:
            pass
    tokens = text.casefold().split()

    def items():
        for pos, note in host.notes_data:
            yield "Закладка", note, pos, "hex", 1
        for name, pos, size, *_ in report.get("sections", ()):
            yield "Секция", name, pos, "hex", size
        for name, va, pos, size, kind in host.navigator.bounds:
            category = (
                "Имя" if str(pos) in host.navigator.aliases else "Метод .NET" if kind == "CIL" else "Функция"
            )
            yield category, name, pos, ("clr" if kind == "CIL" else "code" if native else "hex"), 1
        for name, pos, size, _ in report.get("resources", ()):
            yield "Ресурс", name, pos, "hex", size
        for name, pos, *_ in report.get("members", ()):
            yield "В архиве", name, pos, "member", 1
        for kind, group, name, va, pos in report.get("symbols", ()):
            yield (
                kind,
                (group + "!" if group else "") + name,
                pos,
                ("code" if native and kind == "Экспорт" else "hex"),
                1,
            )
        for name, pos, size, value, detail in report.get("fields", ()):
            yield "Заголовок", f"{name}  {value}  {detail}", pos, "hex", size
        for pos, encoding, size, value in report.get("strings", ()):
            yield encoding, value, pos, "hex", size

    for kind, value, pos, page, size in items():
        if not 0 <= pos < report["size"]:
            continue
        if tokens:
            content = (kind + " " + value + " " + format(pos, "X")).casefold()
            if not all(t in content for t in tokens):
                continue
        found.append((kind, value, pos, page, size))
        if len(found) >= limit:
            break
    return found


class QuickJump(QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.document = host.report
        self.setWindowTitle("Быстрый переход")
        self.resize(min(host.width() - 40, 760), min(host.height() - 65, 450))
        self.query = field("Имя, строка, секция, закладка, 0x400, VA:0x… или RVA:0x…", "quickQuery")
        self.query.installEventFilter(self)
        self.table = Table(
            "quickMatches",
            ["Тип", "Результат", "Смещение"],
            [112, 0, 124],
            {2: address},
            {0: "symbol", 2: "blue"},
            (2,),
            False,
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.count = label("", "muted")
        self.timer = QTimer(self, singleShot=True, interval=115)
        self.timer.timeout.connect(self.refresh)
        self.query.textChanged.connect(lambda: self.timer.start())
        self.query.returnPressed.connect(self.open_selected)
        self.table.picked.connect(self.open_selected)
        body = column(self, 6, 8)
        body.addWidget(self.query)
        body.addWidget(self.table, 1)
        bottom = row()
        bottom.addWidget(self.count, 1)
        self.go = button("Перейти", self.open_selected, "go", "primary")
        bottom.addWidget(self.go)
        bottom.addWidget(button("Закрыть", self.reject))
        body.addLayout(bottom)
        self.refresh()
        self.query.setFocus()

    def refresh(self):
        self.timer.stop()
        if self.host.report is not self.document:
            self.reject()
            return
        rows = matches(self.host, self.query.text())
        self.table.set_rows(rows)
        if rows:
            self.table.selectRow(0)
        self.go.setEnabled(bool(rows))
        self.count.setText(
            ("Показаны первые 300" if len(rows) == 300 else "Совпадений " + number(len(rows)))
            + "    ·    ↑ ↓  выбор    ·    Enter  перейти"
        )

    def eventFilter(self, watched, event):
        if (
            watched is self.query
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
        ):
            if self.timer.isActive():
                self.refresh()
            step = 1 if event.key() == Qt.Key.Key_Down else -1
            self.table.selectRow(
                max(0, min(len(self.table.grid.rows) - 1, self.table.currentIndex().row() + step))
            )
            return True
        return super().eventFilter(watched, event)

    def open_selected(self, *_):
        if self.timer.isActive():
            self.refresh()
        if self.host.report is not self.document:
            self.reject()
            return
        value = self.table.current()
        if value:
            _, _, pos, page, size = value
            self.accept()
            if page == "member":
                self.host.open_member(next(item for item in self.document["members"] if item[1] == pos))
            elif page == "clr":
                self.host.navigator.show_managed(pos)
            else:
                self.host.navigate(pos, page, size)
