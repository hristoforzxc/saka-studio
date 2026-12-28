"""Bounded, read-only text and structured data preview with file byte locations."""

from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHeaderView,
    QPlainTextEdit,
    QStyledItemDelegate,
    QWidget,
)

from analysis import address, stamp
from data_rows import (
    DELIMITERS,
    FORMATS,
    MAX_BYTES,
    TEXT_COLUMNS,
    TREE_COLUMNS,
    guess_format,
    read_rows,
)
from text_codec import ENCODINGS, decode, detect
from widgets import (
    ACCENT,
    BLUE,
    DIM,
    FilterTable,
    Table,
    button,
    column,
    combo,
    identify,
    label,
    mono,
    row,
)


class CompactCell(QStyledItemDelegate):
    def displayText(self, value, locale):
        # Bound the cost of font shaping. Filtering, copying and export use the full model value.
        text = str(value)
        return text[:2048] + "…" if len(text) > 2048 else text


class DataView(QWidget):
    table_options_changed = Signal()

    def __init__(self, studio):
        super().__init__()
        self.host = studio
        self.available = self.truncated = False
        self.raw = b""
        self.mode = combo(FORMATS, "dataFormat", "Формат данных")
        self.mode.setFixedWidth(88)
        self.encoding = combo(list(ENCODINGS), "dataEncoding", "Кодировка текста")
        self.encoding.setFixedWidth(144)
        self.jump_button = button(
            "HEX", self.jump_current, "hex", "tinted", "Показать байты · Enter", "dataJump"
        )
        self.copy_button = button(
            "Копировать", self.copy_current, "copy", tip="Копировать значение", name="dataCopy"
        )
        top = row()
        top.addWidget(label("Формат", "muted"))
        top.addWidget(self.mode)
        top.addSpacing(6)
        top.addWidget(label("Кодировка", "muted"))
        top.addWidget(self.encoding)
        top.addStretch()
        top.addWidget(self.copy_button)
        top.addWidget(self.jump_button)
        self.table_options = QWidget()
        options = row(self.table_options)
        self.delimiter = combo(list(DELIMITERS), "dataDelimiter", "Разделитель полей CSV")
        self.delimiter.setFixedWidth(174)
        self.first_row_header = identify(
            QCheckBox("Заголовки из первой строки"), "dataFirstRowHeader", "Заголовки из первой строки"
        )
        self.first_row_header.setToolTip("Использовать первую непустую запись как имена столбцов")
        self.delimiter_label = label("Разделитель", "muted")
        options.addWidget(self.delimiter_label)
        options.addWidget(self.delimiter)
        options.addSpacing(6)
        options.addWidget(self.first_row_header)
        options.addStretch()
        self.table_options.hide()
        self.warning = label("", "warn", True, True)
        self.warning.hide()
        self.table = Table("dataRows", TEXT_COLUMNS, [112, 74, 77, 0], {0: address})
        self.table.setItemDelegate(CompactCell(self.table))
        self.listing = FilterTable(self.table, "Фильтр по тексту или смещению")
        self.search = self.listing.search
        self.search.setMaxLength(512)
        self.preview = identify(QPlainTextEdit(), "dataPreview", "Значение выбранной записи")
        self.preview.setReadOnly(True)
        self.preview.setFont(mono())
        self.preview.setFixedHeight(68)
        layout = column(self)
        layout.addLayout(top)
        layout.addWidget(self.table_options)
        layout.addWidget(self.warning)
        layout.addWidget(self.listing, 1)
        layout.addWidget(self.preview)
        self.table.picked.connect(self.jump)
        self.table.selected.connect(self.select)
        self.table.grid.modelReset.connect(self.reset_selection)
        self.mode.currentIndexChanged.connect(self.rebuild)
        self.encoding.currentIndexChanged.connect(self.rebuild)
        self.delimiter.currentIndexChanged.connect(self.update_table_options)
        self.first_row_header.toggled.connect(self.update_table_options)
        self.reset_selection()

    def update_table_options(self):
        self.rebuild()
        self.table_options_changed.emit()

    def focus_filter(self):
        self.search.setFocus()
        self.search.selectAll()

    def load_path(self, path):
        self.available = self.truncated = False
        self.raw = b""
        self.warning.hide()
        self.warning.clear()
        self.table_options.hide()
        with QSignalBlocker(self.delimiter), QSignalBlocker(self.first_row_header):
            self.delimiter.setCurrentIndex(0)
            self.first_row_header.setChecked(False)
        self.listing.set_rows([])
        if not path:
            return False
        try:
            with Path(path).open("rb") as stream:
                before = stamp(stream)
                expected = getattr(self.host, "report", {}).get("stamp")
                if expected and before != expected:
                    return False
                data = stream.read(MAX_BYTES + 1)
                if stamp(stream) != before:
                    return False
        except (OSError, ValueError):
            return False
        self.truncated = len(data) > MAX_BYTES
        data = data[:MAX_BYTES]
        found = detect(data, self.truncated)
        if not found:
            return False
        encoding, text = found
        self.available, self.raw = True, data
        with QSignalBlocker(self.mode), QSignalBlocker(self.encoding):
            self.mode.setCurrentText(guess_format(Path(path).suffix, text))
            self.encoding.setCurrentText(encoding)
        self.rebuild()
        return True

    def rebuild(self):
        if not self.available:
            return
        mode = self.mode.currentText()
        self.table_options.setVisible(mode in ("CSV", "TSV"))
        self.delimiter_label.setVisible(mode == "CSV")
        self.delimiter.setVisible(mode == "CSV")
        encoding = self.encoding.currentText()
        try:
            text, base = decode(self.raw, encoding, self.truncated)
            if "\0" in text:
                raise ValueError("NUL")
        except ValueError:
            self.listing.set_rows([])
            self.warning.setText(f"Не удалось прочитать текст в {encoding}. Выберите другую кодировку.")
            self.warning.show()
            return
        headers, records, warning = read_rows(
            text,
            encoding,
            base,
            mode,
            self.truncated,
            delimiter=DELIMITERS[self.delimiter.currentText()] if mode == "CSV" else None,
            first_row_header=self.first_row_header.isChecked(),
        )
        self.warning.setText(warning)
        self.warning.setVisible(bool(warning))
        self.set_columns(headers)
        self.listing.set_rows(records)
        if records:
            self.table.selectRow(0)

    def set_columns(self, headers):
        header = self.table.horizontalHeader()
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        model = self.table.grid
        if headers == model.headers and model.colors:
            return
        if headers == TREE_COLUMNS:
            hint = "Фильтр по пути, значению или смещению"
        elif headers == TEXT_COLUMNS:
            hint = "Фильтр по тексту, номеру строки или смещению"
        else:
            hint = "Фильтр по значению, номеру строки или смещению"
        self.search.setPlaceholderText(hint)
        self.search.setAccessibleName(hint)
        copy = "Копировать значение" if headers == TREE_COLUMNS else "Копировать строку"
        self.copy_button.setToolTip(copy)
        self.copy_button.setAccessibleName(copy)
        self.table.extra_actions = [("Показать байты в HEX", self.jump), (copy, self.copy_value)]
        model.beginResetModel()
        model.headers = headers
        model.rows, model.order = [], []
        model.colors = {0: BLUE, 1: ACCENT, 2: DIM} if headers == TREE_COLUMNS else {0: BLUE, 1: DIM}
        model.monospaced = (
            {0, 1, 3} if headers == TREE_COLUMNS else {0, 3} if headers == TEXT_COLUMNS else {0}
        )
        model.endResetModel()
        self.table.setAccessibleName(" · ".join(headers))
        if headers == TREE_COLUMNS:
            sizes = [112, min(230, max(110, self.width() // 3)), 95, 0]
        elif headers == TEXT_COLUMNS:
            sizes = [112, 74, 77, 0]
        else:
            sizes = [112, 74] + [148] * (len(headers) - 2)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for i, width in enumerate(sizes):
            header.moveSection(header.visualIndex(i), i)
            self.table.setColumnWidth(i, width or 120)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.preview.setFixedHeight(40 if self.height() < 350 else 68)
        if self.table.grid.headers == TREE_COLUMNS:
            self.table.setColumnWidth(1, min(230, max(110, self.width() // 3)))

    def reset_selection(self):
        self.preview.clear()
        if self.table.grid.order:
            hint = "Выберите запись в таблице."
        elif self.table.grid.rows:
            hint = "Нет совпадений. Измените или очистите фильтр."
        else:
            hint = "Нет записей."
        self.preview.setPlaceholderText(hint)
        self.jump_button.setEnabled(False)
        self.copy_button.setEnabled(False)

    def value(self, item):
        if self.table.grid.headers in (TEXT_COLUMNS, TREE_COLUMNS):
            return item[-2]
        return "\t".join(item[2:-1])

    def select(self, item):
        if not item:
            return
        self.jump_button.setEnabled(True)
        self.copy_button.setEnabled(True)
        value = self.value(item)
        self.preview.setPlaceholderText(
            "Пустое значение" if self.table.grid.headers == TREE_COLUMNS else "Пустая строка"
        )
        preview = value[:8192]
        if len(value) > len(preview):
            preview += "\n… В буфер обмена попадёт вся запись."
        self.preview.setPlainText(preview)
        if self.isVisible():
            self.host.cursor_at(item[0], length=item[-1])

    def copy_value(self, item):
        if item:
            QApplication.clipboard().setText(self.value(item))
            self.host.status("Скопировано в буфер обмена")

    def copy_current(self):
        self.copy_value(self.table.current())

    def jump(self, item):
        if item:
            self.host.navigate(item[0], "hex", item[-1])

    def jump_current(self):
        self.jump(self.table.current())
