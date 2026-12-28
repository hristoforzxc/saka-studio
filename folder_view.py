"""Compare two directory trees without replacing the current project."""

import json
from collections import Counter
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFileDialog, QWidget

from analysis import human
from folder_diff import PARTIAL_WARNING
from project_core import checked_path, local_path
from project_io import csv_bytes
from project_view import STATUS, squeezed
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
    label,
    number,
    row,
)

TYPES = {
    "changed": "Изменённые",
    "added": "Добавленные",
    "removed": "Удалённые",
    "renamed": "Переименованные",
}
COLUMNS = ("status", "path", "old_path", "size", "old_size", "sha256", "old_sha256")


def file_size(value):
    return "—" if value < 0 else human(value)


class FolderView(QWidget):
    save_state_changed = Signal()

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.result = self.roots = None
        layout = column(self, 7, 8)
        top = row(gap=6)
        self.summary = squeezed("", "sub")
        top.addWidget(self.summary, 1)
        top.addWidget(button("Поменять местами", self.swap, tip="Поменять исходную и новую папки местами"))
        self.run_btn = button(
            "Сравнить", self.compare, "diff", "primary", "Сравнить содержимое · F5", "folderRun"
        )
        top.addWidget(self.run_btn)
        layout.addLayout(top)
        self.left = self.path_field(layout, "Было", "Исходная папка", "folderLeft")
        self.right = self.path_field(layout, "Стало", "Новая папка", "folderRight")
        self.message = label("", "muted", True, True)
        layout.addWidget(self.message)
        self.issues = button("Пропуски", self.show_errors, "file", tip="Показать ошибки чтения")
        self.kind = combo(["Все изменения", *TYPES.values()], "folderKind", "Тип изменения")
        self.kind.setFixedWidth(175)
        self.kind.currentIndexChanged.connect(self.filter_status)
        self.export_btn = button("Экспорт…", self.export, "save", tip="Сохранить видимые строки · Ctrl+S")
        self.table = Table(
            "folderChanges",
            ["Изменение", "Относительный путь", "Было", "Стало", "Прежний путь"],
            [145, 0, 108, 108, 0],
            {2: file_size, 3: file_size},
            {0: ACCENT, 1: BLUE, 4: DIM},
        )
        self.table.grid.extra_search_text = lambda r: (r[1] + " " + r[4]).replace(chr(92), "/")
        self.table.picked.connect(self.open_row)
        self.table.extra_actions = [("Открыть файлы", self.open_row)]
        self.listing = FilterTable(
            self.table,
            "Фильтр по текущему или прежнему пути",
            [self.kind, self.issues, self.export_btn],
        )
        layout.addWidget(self.listing, 1)
        layout.addStretch(0)
        self.reset()

    def path_field(self, layout, title, hint, name):
        line = row(gap=6)
        caption = label(title, "muted")
        caption.setFixedWidth(max(caption.fontMetrics().horizontalAdvance(s) for s in ("Было", "Стало")) + 8)
        line.addWidget(caption)
        editor = field(hint, name)
        caption.setBuddy(editor)
        editor.returnPressed.connect(self.compare)
        editor.textChanged.connect(self.reset)
        line.addWidget(editor, 1)

        def browse():
            path = QFileDialog.getExistingDirectory(self, hint, editor.text())
            if path:
                editor.setText(path)

        chooser = button("Обзор…", browse, "open", tip=hint, name=name + "Browse")
        chooser.setAccessibleName(f"Обзор. {hint}")
        line.addWidget(chooser)
        layout.addLayout(line)
        return editor

    def reset(self):
        self.roots = self.result = None
        self.summary.setText("Сравнение папок")
        self.summary.setToolTip("")
        if not self.left.text() and not self.right.text():
            self.message.setText("Перетащите сюда две папки или выберите их кнопками «Обзор…».")
        elif not self.left.text():
            self.message.setText("Укажите исходную папку в поле «Было».")
        elif not self.right.text():
            self.message.setText("Укажите новую папку в поле «Стало».")
        else:
            self.message.setText("Сравниваются относительные пути и содержимое файлов.")
        self.export_btn.setEnabled(False)
        self.listing.hide()
        self.save_state_changed.emit()
        self.issues.hide()
        self.kind.setCurrentIndex(0)
        self.listing.set_rows([])

    def set_paths(self, left, right):
        self.left.setText(str(left))
        self.right.setText(str(right))

    def swap(self):
        self.set_paths(self.right.text(), self.left.text())

    def focus_filter(self):
        if self.result is None:
            editor = self.right if self.left.text() else self.left
        else:
            editor = self.listing.search
        editor.setFocus()
        editor.selectAll()

    def compare(self):
        inputs = self.left.text(), self.right.text()
        if not all(inputs):
            self.host.alert(self.message.text())
            (self.left if not inputs[0] else self.right).setFocus()
            return
        try:
            roots = tuple(local_path(value) for value in inputs)
        except (ValueError, OSError) as exc:
            self.host.alert(str(exc))
            return

        def ready(result):
            if inputs != (self.left.text(), self.right.text()):
                return
            self.roots, self.result = roots, result
            before = f"{number(result['left_count'])} ({human(result['left_bytes'])})"
            after = f"{number(result['right_count'])} ({human(result['right_bytes'])})"
            self.summary.setText(f"Файлов   {before}   →   {after}")
            self.summary.setToolTip(self.summary.text())
            counts = Counter(item["status"] for item in result["changes"])
            if result["partial"]:
                text = PARTIAL_WARNING
            elif not counts:
                text = "Изменений нет." if result["unchanged"] else "В обеих папках нет файлов."
            else:
                parts = [f"{title}  {number(counts[key])}" for key, title in TYPES.items() if counts[key]]
                if result["unchanged"]:
                    parts.append(f"Без изменений  {number(result['unchanged'])}")
                text = "    ·    ".join(parts)
            self.message.setText(text)
            self.issues.setVisible(bool(result["errors"]))
            self.export_btn.setEnabled(True)
            self.listing.show()
            self.save_state_changed.emit()
            self.filter_status()

        self.host.job.start(
            "Сравнение папок", {"mode": "project_folders", "left": roots[0], "right": roots[1]}, ready, 1800
        )

    def show_errors(self):
        if self.result and self.result["errors"]:
            self.host.alert("\n".join(self.result["errors"]))

    def filter_status(self):
        if self.result is None:
            return
        target = (None, *TYPES)[self.kind.currentIndex()]
        rows = []
        for item in self.result["changes"]:
            status = item["status"]
            if target and status != target:
                continue
            rows.append(
                (
                    STATUS[status],
                    item["path"],
                    -1 if item["old_size"] is None else item["old_size"],
                    -1 if item["size"] is None else item["size"],
                    item["old_path"] if status == "renamed" else "",
                    item,
                )
            )
        self.table.set_rows(rows)

    def open_row(self, row_data):
        if not self.roots or not row_data:
            return
        item = row_data[-1]
        try:
            old = checked_path(self.roots[0] / item["old_path"]) if item["old_path"] else None
            new = checked_path(self.roots[1] / item["path"]) if item["size"] is not None else None
        except (ValueError, OSError) as exc:
            self.host.alert(str(exc))
            return
        self.host.open_path(
            old or new,
            compare_with=new if old else None,
            expected_hash=item["old_sha256"] if old else item["sha256"],
            expected_other_hash=item["sha256"] if old and new else None,
        )

    def save(self, filename):
        if not self.result or not self.roots:
            raise ValueError("Сначала сравните папки.")
        target = local_path(filename)
        if any(target.resolve().is_relative_to(root.resolve()) for root in self.roots):
            raise ValueError("Сохраните отчёт за пределами сравниваемых папок.")
        if self.listing.timer.isActive():
            self.listing.apply_filter()
        grid = self.table.grid
        items = [grid.rows[i][-1] for i in grid.order]
        if target.suffix.lower() == ".csv" and not self.result["partial"]:
            data = csv_bytes(items, [(key, key) for key in COLUMNS])
        elif target.suffix.lower() == ".json":
            doc = dict(self.result, changes=items, total_changes=len(self.result["changes"]))
            doc["error_count"] = len(doc.pop("errors"))
            if doc["partial"]:
                doc["warning"] = PARTIAL_WARNING
            data = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
        elif self.result["partial"]:
            raise ValueError("Неполный отчёт можно сохранить только в JSON.")
        else:
            raise ValueError("Укажите расширение .json или .csv.")
        self.host.project.write(target, data)

    def export(self):
        if not self.result:
            self.host.status("Сначала сравните папки")
            return
        formats = "JSON (*.json)" if self.result["partial"] else "JSON (*.json);;CSV (*.csv)"
        filename, selected = QFileDialog.getSaveFileName(
            self, "Сохранить видимые изменения", "folders", formats
        )
        if filename:
            if not Path(filename).suffix:
                filename += ".csv" if selected.startswith("CSV") else ".json"
            try:
                self.save(filename)
            except (ValueError, OSError) as exc:
                self.host.alert(str(exc))
