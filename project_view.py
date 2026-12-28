"""Read-only folder projects, saved inventories, file selection and search."""

import os
from collections import Counter
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QSizePolicy,
    QTabWidget,
    QWidget,
)

from analysis import address, human
from project_core import MAX_SOURCES, MODES, checked_path, local_path, search_bytes
from project_io import bind_project, changes, csv_bytes, dump_project, read_project
from reports import write_file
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
    identify,
    label,
    number,
    row,
)

PROJECT_FILTER = "Снимок saka studio (*.saka)"
LOCAL_FILTER = "Локальный снимок с полными путями (*.saka)"
PORTABLE_FILTER = "Переносимый снимок одной папки (*.saka)"
STATUS = {"added": "Добавлен", "removed": "Удалён", "renamed": "Переименован", "changed": "Изменён"}


def modified(ns):
    try:
        return datetime.fromtimestamp(ns // 10**9).strftime("%d.%m.%Y %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return "—"


def squeezed(text, kind="muted"):
    w = label(text, kind, True)
    w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return w


class ProjectView(QWidget):
    save_state_changed = Signal()

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.base: Path | None = None
        self.paths, self.files = [], []
        self.index = {}
        self.issues = []
        self.partial = False
        self.source_file = None
        layout = column(self, 6, 7)
        top = row(gap=5)
        top.addWidget(
            button(
                "Папка…",
                self.folder,
                "open",
                "primary",
                "Добавить папку с подпапками · Ctrl+Shift+O",
                "projectFolder",
            )
        )
        top.addWidget(
            button("Файлы…", self.choose, "add", tip="Добавить файлы в проект", name="projectFiles")
        )
        self.update_btn = button(
            "Обновить",
            self.refresh,
            "reload",
            tip="Перечитать источники и показать изменения · F5",
            name="projectRefresh",
        )
        top.addWidget(self.update_btn)
        self.summary = squeezed("", "sub")
        top.addWidget(self.summary, 1)
        top.addWidget(button("Открыть снимок…", self.load_dialog, "file", name="projectLoad"))
        self.save_btn = button(
            "Сохранить снимок…",
            self.save_dialog,
            "save",
            tip="Сохранить список файлов без их содержимого · Ctrl+S",
            name="projectSave",
        )
        top.addWidget(self.save_btn)
        self.reset_btn = button(
            "", self.clear, "close", "flat", "Закрыть проект. Файлы останутся на диске.", "projectClose"
        )
        top.addWidget(self.reset_btn)
        layout.addLayout(top)
        find = row(gap=5)
        self.mode = combo(MODES, "projectEncoding", "Кодировка или HEX")
        self.mode.setFixedWidth(115)
        self.query = field("Поиск по содержимому файлов", "projectQuery")
        self.query.returnPressed.connect(self.search_project)
        self.scope = combo(
            ["Весь проект", "По фильтру", "Выделенные"], "projectScope", "Область поиска на вкладке «Файлы»"
        )
        self.scope.setFixedWidth(135)
        self.find_btn = button(
            "Найти", self.search_project, "search", "tinted", "Поиск с учётом регистра · Enter", "projectFind"
        )
        find.addWidget(self.mode)
        find.addWidget(self.query, 1)
        find.addWidget(self.scope)
        find.addWidget(self.find_btn)
        layout.addLayout(find)
        self.tabs = identify(QTabWidget(), "projectTabs", "Результаты проекта")
        self.tabs.setDocumentMode(True)
        self.export_btn = button(
            "CSV…", self.export, "save", "flat", "Сохранить видимые строки текущей таблицы", "projectExport"
        )
        self.tabs.setCornerWidget(self.export_btn, Qt.Corner.TopRightCorner)
        layout.addWidget(self.tabs, 1)
        self.by_kind = combo(["Все форматы"], "projectKind", "Формат файла")
        self.by_kind.setFixedWidth(148)
        self.by_kind.currentIndexChanged.connect(self.filter_files)
        self.by_copy = combo(
            ["Все файлы", "Дубликаты", "Уникальные"], "projectCopies", "Совпадения по SHA-256"
        )
        self.by_copy.setFixedWidth(136)
        self.by_copy.currentIndexChanged.connect(self.filter_files)
        self.pair_btn = button(
            "Сравнить", self.compare_pair, "diff", tip="Выделите два файла с Ctrl", name="projectCompare"
        )
        self.inventory = self.page(
            "Файлы",
            Table(
                "projectInventory",
                ["Имя", "Формат", "Размер", "Копий", "Изменён", "SHA-256", "Папка"],
                [210, 122, 104, 66, 143, 154, 0],
                {2: human, 4: modified},
                {0: BLUE, 1: ACCENT, 4: DIM, 5: DIM},
                (5,),
            ),
            "Фильтр по пути, формату или SHA-256",
            [self.by_kind, self.by_copy, self.pair_btn],
        )
        self.inventory.table.grid.extra_search_text = lambda r: r[-1] + " " + r[-1].replace("\\", "/")
        self.inventory.table.picked.connect(lambda r: self.open_file(r[-1]))
        self.inventory.table.extra_actions = [
            ("Открыть файл", lambda r: self.open_file(r[-1])),
            ("Копировать полный путь", lambda r: QApplication.clipboard().setText(r[-1])),
            ("Копировать SHA-256", lambda r: QApplication.clipboard().setText(r[5])),
            ("Показать файлы с тем же SHA-256", self.same_files),
        ]
        self.inventory.table.selectionModel().selectionChanged.connect(self.selection)
        self.inventory.table.grid.modelReset.connect(self.selection)
        self.hit_label = squeezed("")
        self.hit_label.setWordWrap(True)
        self.hits = self.page(
            "Совпадения",
            Table(
                "projectMatches",
                ["Имя", "Смещение", "Байт", "Фрагмент", "Путь"],
                [195, 130, 68, 0, 0],
                {1: address},
                {0: BLUE, 1: ACCENT, 4: DIM},
                (1, 3),
            ),
            "Фильтр совпадений",
        )
        self.hits.layout().insertWidget(0, self.hit_label)
        self.hits.table.picked.connect(self.open_hit)
        self.hits.table.extra_actions = [("Показать байты", self.open_hit)]
        self.diff_btn = button("Сравнить со снимком…", self.diff_dialog, "diff", name="projectDiff")
        self.delta = self.page(
            "Изменения",
            Table(
                "projectChanges",
                ["Состояние", "Путь", "Было", "Стало", "Прежний путь"],
                [136, 0, 107, 107, 0],
                {i: lambda v: human(v) if v >= 0 else "—" for i in (2, 3)},
                {0: ACCENT, 1: BLUE, 4: DIM},
            ),
            "Фильтр по состоянию или пути",
            [self.diff_btn],
        )
        self.delta.table.picked.connect(self.open_change)
        self.delta_label = squeezed("")
        self.delta_label.setWordWrap(True)
        self.delta.layout().insertWidget(0, self.delta_label)
        self.remove_btn = button(
            "Убрать из проекта",
            self.remove_sources,
            "close",
            tip="Исключить выбранные источники. Файлы останутся на диске.",
            name="projectRemove",
        )
        self.sources = self.page(
            "Источники",
            Table("projectPaths", ["Папки и отдельные файлы"], [0], colors={0: BLUE}),
            "Фильтр источников",
            [self.remove_btn],
        )
        self.log = self.page(
            "Журнал", Table("projectIssues", ["Пропуски и ограничения"], [0]), "Фильтр сообщений"
        )
        self.tabs.currentChanged.connect(self.counts)
        for page in self.pages():
            page.table.grid.modelReset.connect(self.counts)
        self.footer = label("", "muted", True, True)
        layout.addWidget(self.footer)
        self.reset()

    def page(self, title, table, hint, actions=()):
        page = FilterTable(table, hint, actions)
        table.saveRequested.connect(lambda _: self.export())
        self.tabs.addTab(page, title)
        return page

    def pages(self):
        return (self.inventory, self.hits, self.delta, self.sources, self.log)

    def counts(self):
        for i, (page, title) in enumerate(
            zip(self.pages(), ("Файлы", "Совпадения", "Изменения", "Источники", "Журнал"))
        ):
            n = len(self.files) if page is self.inventory else len(page.table.grid.rows)
            self.tabs.setTabText(i, f"{title}  {number(n)}" if n else title)
            shown = len(page.table.grid.order)
            page.count.setVisible(shown != n)
            if shown != n:
                page.count.setText(f"{number(shown)} из {number(n)}")
        self.export_btn.setEnabled(bool(self.tabs.currentWidget().table.grid.order))

    def selection(self):
        self.pair_btn.setEnabled(len(self.inventory.table.selectionModel().selectedRows()) == 2)

    def focus_filter(self):
        editor = self.tabs.currentWidget().search
        editor.setFocus()
        editor.selectAll()

    def focus_query(self):
        self.host.go("project")
        self.query.setFocus()
        self.query.selectAll()

    def folder(self):
        path = QFileDialog.getExistingDirectory(self, "Добавить папку с подпапками")
        if path:
            self.scan([*self.paths, path])

    def choose(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Добавить файлы в проект")
        if paths:
            self.scan([*self.paths, *paths])

    def refresh(self):
        if self.paths:
            self.scan(self.paths, compare=True)

    def scan(self, paths, compare=False):
        try:
            paths = [str(p) for p in dict.fromkeys(local_path(p) for p in paths)]
            if len(paths) > MAX_SOURCES:
                raise ValueError(f"Можно выбрать до {number(MAX_SOURCES)} источников.")
        except (OSError, ValueError) as exc:
            self.host.alert(str(exc))
            return
        if not paths:
            return
        self.host.go("project")

        def ready(result):
            if self.paths and not result["files"] and (result["errors"] or result["truncated"]):
                errors = result["errors"] or ["Достигнут лимит чтения проекта."]
                self.log.set_rows([(s,) for s in self.issues + errors])
                self.tabs.setCurrentWidget(self.log)
                self.notice("Не удалось обновить проект. Предыдущий список сохранён.")
                return
            before = self.files if compare else None
            baseline = self.partial
            self.set_data(
                paths,
                result["files"],
                result["errors"],
                result["truncated"],
                self.source_file if compare else None,
                portable=self.portable if compare else False,
            )
            if before is not None:
                self.show_changes(before, "До обновления", baseline)
                if self.delta.table.grid.rows:
                    self.tabs.setCurrentWidget(self.delta)

        self.host.job.start(
            "Чтение файлов и расчёт SHA-256", {"mode": "project_scan", "paths": paths}, ready, 1800
        )

    def clear(self):
        if self.host.job.process is not None:
            self.host.job.stop()
        self.reset()

    def reset(self):
        self.query.clear()
        self.mode.setCurrentIndex(0)
        self.scope.setCurrentIndex(0)
        self.set_data([], [], [], False, None)

    def set_data(self, paths, files, errors, truncated, source_file, *, portable=False):
        self.paths, self.files, self.issues = paths, files, list(errors)
        self.source_file = source_file
        self.portable = portable
        self.partial = bool(errors or truncated)
        self.index = {f["path"]: f for f in files}
        self.copies = Counter(f["sha256"] for f in files)
        try:
            self.base = Path(os.path.commonpath([str(Path(p).parent) for p in self.index]))
        except ValueError:
            self.base = None
        size = sum(f["size"] for f in files)
        duplicates = sum(count - 1 for count in self.copies.values())
        caption = human(size) if files else ""
        if paths and not files:
            caption = "Нет файлов"
        if duplicates:
            caption += f"   ·   Дубликатов {number(duplicates)}"
        self.summary.setText(caption)
        self.summary.setToolTip(caption + (" (без первой копии каждой группы)" if duplicates else ""))
        self.update_btn.setEnabled(bool(paths))
        self.reset_btn.setEnabled(bool(paths))
        self.remove_btn.setEnabled(bool(paths))
        self.save_btn.setEnabled(bool(paths))
        self.save_state_changed.emit()
        self.find_btn.setEnabled(bool(files))
        self.diff_btn.setEnabled(bool(paths))
        with QSignalBlocker(self.by_kind), QSignalBlocker(self.by_copy):
            self.by_kind.clear()
            self.by_kind.addItems(["Все форматы", *sorted({f["kind"] for f in files})])
            self.by_copy.setCurrentIndex(0)
        self.inventory.search.clear()
        self.inventory.timer.stop()
        self.inventory.table.grid.query = ""
        self.filter_files()
        self.sources.set_rows([(p,) for p in paths])
        self.hits.set_rows([])
        self.hit_label.setText("Введите текст или байты и нажмите Enter." if files else "")
        self.delta.set_rows([])
        self.delta_label.setText(
            "Нажмите F5, чтобы сверить список с диском, или выберите снимок." if paths else ""
        )
        self.log.set_rows([(s,) for s in self.issues])
        self.tabs.setCurrentWidget(self.log if self.issues and not files else self.inventory)
        self.notice()

    def notice(self, extra=""):
        if not self.paths:
            text = "Добавьте файлы или откройте снимок. Папку можно перетащить в окно."
        elif self.partial:
            text = "Список неполный. Перед сохранением или сравнением проверьте вкладку «Журнал»."
        elif self.source_file:
            text = f"Снимок «{Path(self.source_file).name}». Нажмите F5, чтобы обновить список с диска."
        else:
            text = ""
        self.footer.setText(extra or text)
        self.footer.setVisible(bool(extra or text))

    def filter_files(self):
        copy_mode, kind = self.by_copy.currentIndex(), self.by_kind.currentText()
        rows = []
        for f in self.files:
            count = self.copies[f["sha256"]]
            if (copy_mode == 1 and count < 2) or (copy_mode == 2 and count != 1):
                continue
            if self.by_kind.currentIndex() > 0 and kind != f["kind"]:
                continue
            p = Path(f["path"])
            folder = p.parent.relative_to(self.base.parent) if self.base else p.parent
            rows.append(
                (p.name, f["kind"], f["size"], count, f["mtime_ns"], f["sha256"], str(folder), f["path"])
            )
        if copy_mode == 1:
            rows.sort(key=lambda r: r[5])
        self.inventory.table.set_rows(rows)

    def same_files(self, item):
        self.by_kind.setCurrentIndex(0)
        self.by_copy.setCurrentIndex(0)
        self.inventory.search.setText(item[5])
        self.inventory.apply_filter()

    @staticmethod
    def selected(table):
        return [table.grid.raw(i) for i in sorted(x.row() for x in table.selectionModel().selectedRows())]

    def remove_sources(self):
        chosen = {r[0] for r in self.selected(self.sources.table)}
        if not chosen:
            self.host.status("Выберите папки или файлы, которые хотите убрать из проекта")
            return
        paths = [p for p in self.paths if p not in chosen]
        if paths:
            self.scan(paths)
        else:
            self.clear()

    def search_project(self):
        if not self.files:
            self.host.alert("В проекте нет файлов. Добавьте папку или выберите файлы.")
            return
        mode, query = self.mode.currentText(), self.query.text()
        try:
            search_bytes(query, mode)
        except ValueError as exc:
            self.host.alert(str(exc))
            return
        scope = self.scope.currentIndex()
        files = self.files
        if scope:
            table = self.inventory.table
            if self.inventory.timer.isActive():
                self.inventory.apply_filter()
            rows = self.selected(table) if scope == 2 else [table.grid.rows[i] for i in table.grid.order]
            files = [self.index[r[-1]] for r in rows]
        if not files:
            self.host.alert(
                "На вкладке «Файлы» выделите строки для поиска."
                if scope == 2
                else "Фильтр исключил все файлы. Измените его или выберите «Весь проект»."
            )
            return

        def ready(result):
            hits = result["hits"]
            self.hits.set_rows(
                [(Path(h["path"]).name, h["offset"], h["length"], h["preview"], h["path"]) for h in hits]
            )
            excerpt = query[:80] + ("…" if len(query) > 80 else "")
            details = f"«{excerpt}» ({mode})   ·   Файлов в выборке {number(len(files))}"
            if not hits and not (result["errors"] or result["truncated"] or self.partial):
                details += "   ·   Совпадений нет"
            self.hit_label.setText(details)
            self.log.set_rows([(s,) for s in self.issues + result["errors"]])
            self.tabs.setCurrentWidget(self.hits)
            self.notice(
                "Поиск выполнен частично. Проверьте вкладку «Журнал»."
                if result["errors"] or result["truncated"]
                else ""
            )

        self.host.job.start(
            "Поиск по содержимому",
            {"mode": "project_search", "files": files, "query": query, "encoding": mode},
            ready,
            1800,
        )

    def open_file(self, path, **options):
        try:
            filename = checked_path(path)
        except (OSError, ValueError) as exc:
            self.host.alert(str(exc))
            return
        self.host.open_path(filename, expected_hash=self.index[path]["sha256"], **options)

    def open_hit(self, item):
        self.open_file(
            item[-1],
            page="hex",
            position=item[1],
            length=item[2],
        )

    def open_change(self, item):
        if item[1] in self.index:
            self.open_file(item[1])
        else:
            self.host.status("Этого файла нет в текущем списке")

    def compare_pair(self):
        rows = self.selected(self.inventory.table)
        if len(rows) == 2:
            try:
                other = checked_path(rows[1][-1])
                if not other.is_file():
                    raise ValueError("Второй файл недоступен.")
            except (OSError, ValueError) as exc:
                self.host.alert(str(exc))
                return
            self.open_file(
                rows[0][-1], compare_with=other, expected_other_hash=self.index[rows[1][-1]]["sha256"]
            )

    def show_changes(self, old, caption, incomplete=False):
        partial = self.partial or incomplete
        diff = changes(old, self.files, infer_renames=not partial)
        rows = []
        for item in diff:
            status = item["status"]
            if status == "unchanged":
                continue
            title = STATUS[status]
            if status == "removed" and self.partial:
                title = "Не прочитан"
            if status == "added" and incomplete:
                title = "Не было в списке"
            rows.append(
                (
                    title,
                    item["path"],
                    -1 if item["old_size"] is None else item["old_size"],
                    -1 if item["size"] is None else item["size"],
                    item["old_path"] if status == "renamed" else "",
                )
            )
        self.delta.set_rows(rows)
        if partial:
            caption = f"Неполное сравнение   ·   {caption}"
        result = f"Без изменений {number(len(diff) - len(rows))}" if rows or partial else "Изменений нет"
        self.delta_label.setText(f"{caption}   →   текущий список   ·   {result}")

    def diff_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите более ранний снимок", "", PROJECT_FILTER)
        if path:
            try:
                old = self.read_snapshot(path)
                if old is None:
                    return
                self.show_changes(old["files"], Path(path).name, old.get("partial", False))
                self.host.notice.hide()
            except (ValueError, OSError) as exc:
                self.host.alert(str(exc))

    def load_dialog(self):
        path, _ = QFileDialog.getOpenFileName(self, "Открыть снимок проекта", "", PROJECT_FILTER)
        if path:
            self.load_snapshot(path)

    def read_snapshot(self, path):
        snapshot = read_project(path)
        if not snapshot.get("portable"):
            return snapshot
        root = QFileDialog.getExistingDirectory(self, "Выберите папку с файлами переносимого снимка")
        if not root:
            return None
        return {**bind_project(snapshot, root), "portable": True}

    def load_snapshot(self, path):
        try:
            snapshot = self.read_snapshot(path)
            if snapshot is None:
                return
        except (ValueError, OSError) as exc:
            self.host.alert(str(exc))
            return
        self.host.job.stop(quiet=True)
        self.host.go("project")
        self.query.clear()
        self.scope.setCurrentIndex(0)
        self.set_data(
            snapshot["paths"],
            snapshot["files"],
            ["Сохранён неполный список файлов."] if snapshot.get("partial") else [],
            bool(snapshot.get("partial")),
            path,
            portable=snapshot.get("portable", False),
        )

    def save_dialog(self):
        if not self.paths:
            self.host.status("Сначала добавьте файлы в проект")
            return
        filters = [LOCAL_FILTER, PORTABLE_FILTER]
        if self.portable:
            filters.reverse()
        filename, choice = QFileDialog.getSaveFileName(
            self, "Сохранить снимок проекта", "project.saka", ";;".join(filters)
        )
        if filename:
            if choice not in filters:
                self.host.alert("Выберите тип снимка при сохранении.")
                return
            self.save_snapshot(filename, portable=choice == PORTABLE_FILTER)

    def save_snapshot(self, filename, *, portable=False):
        try:
            data = dump_project(self.paths, self.files, partial=self.partial, portable=portable)
            self.write(filename, data)
            self.portable = portable
        except (OSError, ValueError) as exc:
            self.host.alert(str(exc))

    def protect(self, path):
        if not self.index:
            return
        target = Path(path).absolute()
        if str(target) in self.index or target in (Path(f) for f in self.index):
            raise ValueError("Для экспорта выберите файл вне списка проекта.")

    def write(self, path, data):
        target = local_path(path)
        checked_path(target.parent)
        self.protect(target)
        write_file(target, data, [self.host.path, self.host.diff.other, *(p[0] for p in self.host.parents)])
        self.host.notice.hide()
        self.host.status(f"Сохранено   {target}")

    def export(self):
        page = self.tabs.currentWidget()
        table = page.table
        if page.timer.isActive():
            page.apply_filter()
        if not table.grid.order:
            self.host.status("В таблице нет строк для экспорта")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить видимые строки", table.objectName() + ".csv", "CSV (*.csv)"
        )
        if not path:
            return
        headers = list(table.grid.headers)
        if page == self.inventory:
            headers[2] = "Размер, байт"
            headers[4] = "Изменён, нс Unix"
            headers.append("Полный путь")

        def records():
            for i in table.grid.order:
                values = dict(enumerate(table.grid.rows[i]))
                if page == self.delta:
                    for column in (2, 3):
                        if values[column] == -1:
                            values[column] = None
                yield values

        try:
            self.write(path, csv_bytes(records(), enumerate(headers)))
        except (OSError, ValueError) as exc:
            self.host.alert(str(exc))
